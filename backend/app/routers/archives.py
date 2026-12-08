"""世界存档管理接口。"""
from __future__ import annotations

import asyncio
from typing import Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from .. import archive_manager as am
from .. import jobs as jobstore
from .. import minecraft_data_versions
from .. import versions as versions_mod
from ..database import SessionLocal, get_db
from ..deps import ensure_not_protected, require_auth, require_helper, require_operate, role_at_least
from ..mcdr import manager as mcdr_manager
from ..models import Archive, Server, User
from ..schemas import ArchiveOut, VersionList

router = APIRouter(prefix="/archives", tags=["archives"])


class ArchiveUpdate(BaseModel):
    name: str | None = None
    mc_version: str | None = Field(default=None, max_length=64)
    notes: str | None = Field(default=None, max_length=2000)


class ArchiveOperation(BaseModel):
    force: bool = False


async def _prepare_server(server: Server, force: bool, user: User, message: str) -> None:
    status = mcdr_manager.get_status(server)
    # 不取消自动启动队列:排队实例可能随时启动,不能安全操作世界文件。
    if status in ("installing", "queued"):
        raise HTTPException(status_code=400, detail="安装中或启动队列中的实例不可操作存档")
    if status not in ("running", "starting"):
        return
    if not force:
        raise HTTPException(status_code=400, detail=message)
    if server.protected and not role_at_least(user, "admin"):
        raise HTTPException(status_code=403, detail="实例受保护,仅管理员可停止")

    # force_stop 会移除 _procs,但不等待退出;提前保留句柄并确认子进程退出。
    import psutil

    proc = mcdr_manager._procs.get(server.id)
    if proc is None:
        raise HTTPException(status_code=409, detail="无法确认实例进程,请稍后重试")
    try:
        parent = psutil.Process(proc.pid)
        processes = [parent, *parent.children(recursive=True)]
    except psutil.Error as exc:
        raise HTTPException(status_code=409, detail="无法确认实例子进程,请手动停止后重试") from exc
    try:
        await mcdr_manager.force_stop(server)
        await asyncio.wait_for(proc.wait(), timeout=10)
        _, alive = await asyncio.to_thread(psutil.wait_procs, processes, timeout=10)
        if alive:
            raise RuntimeError("实例子进程尚未退出")
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=409, detail="强制停止失败或超时,未执行存档操作,请确认实例已完全停止") from exc
    if mcdr_manager.get_status(server) in ("running", "starting", "installing", "queued"):
        raise HTTPException(status_code=409, detail="实例状态已变化,未执行存档操作")


def _get_server(db: Session, server_id: int) -> Server:
    server = db.get(Server, server_id)
    if server is None:
        raise HTTPException(status_code=404, detail="服务器不存在")
    return server


def _get_archive(db: Session, archive_id: int) -> Archive:
    arc = db.get(Archive, archive_id)
    if arc is None:
        raise HTTPException(status_code=404, detail="存档不存在")
    return arc


def _ensure_own_or_helper(user: User, arc: Archive) -> None:
    """user 角色只能操作自己上传的存档;helper 及以上不限。"""
    if not role_at_least(user, "helper") and arc.owner_user_id != user.id:
        raise HTTPException(status_code=403, detail="只能操作自己上传的存档")


def _archive_out(arc: Archive) -> ArchiveOut:
    result = ArchiveOut.model_validate(arc)
    if result.data_version and result.data_version > 0:
        result.mc_version = minecraft_data_versions.version_for_data_version(result.data_version) or ""
    else:
        result.data_version = None
    return result


def backfill_data_versions() -> None:
    """Read older archives once without holding a database transaction during disk reads."""
    with SessionLocal() as db:
        pending = db.execute(select(Archive.id, Archive.filename).where(Archive.data_version.is_(None))).all()
    for archive_id, filename in pending:
        number = am.data_version_from_archive(am.archive_path(filename))
        with SessionLocal.begin() as db:
            db.execute(update(Archive).where(Archive.id == archive_id, Archive.filename == filename,
                                             Archive.data_version.is_(None)).values(data_version=max(number or 0, 0)))


@router.get("", response_model=list[ArchiveOut])
def list_archives(_: str = Depends(require_auth), db: Session = Depends(get_db)) -> list[ArchiveOut]:
    return [_archive_out(arc) for arc in db.scalars(select(Archive).order_by(Archive.id.desc()))]


@router.get("/versions", response_model=VersionList)
async def archive_versions(
    channel: Literal['release', 'snapshot', 'experimental'] = 'release',
    refresh: bool = False,
    _: User = Depends(require_auth),
) -> VersionList:
    """Archive owners can read the same Minecraft catalog used by server creation."""
    try:
        return VersionList(versions=await versions_mod.list_mc_versions(channel, force=refresh))
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"获取版本列表失败: {exc}") from exc


async def _do_create(server_id: int, filename: str, job_id: str, owner_user_id: int, operator_name: str = "") -> None:
    db = SessionLocal()
    try:
        server = db.get(Server, server_id)
        if server is None:
            jobstore.fail(job_id, "服务器不存在")
            return
        inst = mcdr_manager.instance_dir(server)
        try:
            size = await asyncio.to_thread(
                am.create_zip, inst, am.archive_path(filename),
                lambda d, t: jobstore.update(job_id, d, t),
            )
        except Exception as exc:  # noqa: BLE001
            am.archive_path(filename).unlink(missing_ok=True)
            jobstore.fail(job_id, str(exc))
            return
        # Capture the packed world's data version, even if the running instance changes later.
        dv = await asyncio.to_thread(am.data_version_from_archive, am.archive_path(filename))
        db.add(Archive(
            name=am.default_archive_name(server, inst),
            filename=filename,
            size=size,
            source="server",
            source_server_id=server_id,
            mc_version=server.mc_version if not dv else "",
            data_version=max(dv or 0, 0),
            owner_user_id=owner_user_id,
            operator_name=operator_name,
        ))
        db.commit()
        jobstore.finish(job_id, filename)
    finally:
        db.close()


@router.post("/from-server/{server_id}")
async def create_from_server(
    server_id: int, user: User = Depends(require_helper), db: Session = Depends(get_db),
    body: ArchiveOperation | None = None,
) -> dict:
    server = _get_server(db, server_id)
    await _prepare_server(server, bool(body and body.force), user, "请先停止实例再创建存档")
    job_id = jobstore.create()
    asyncio.create_task(_do_create(server_id, am.new_archive_filename(), job_id, user.id, user.username))
    return {"job_id": job_id}


@router.post("/upload", response_model=ArchiveOut)
async def upload_archive(
    file: UploadFile = File(...),
    mc_version: str = Form(default=""),
    user: User = Depends(require_operate),
    db: Session = Depends(get_db),
) -> ArchiveOut:
    name = file.filename or "archive.zip"
    ext = am.archive_ext(name)
    filename = am.new_archive_filename(name)
    dest = am.archive_path(filename)
    dest.parent.mkdir(parents=True, exist_ok=True)
    content = await file.read()
    dest.write_bytes(content)
    # 按内容校验确实是支持的压缩格式(不只看扩展名)
    if am.archive_kind(dest) is None:
        dest.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail="不支持的格式(支持 zip / tar / tar.gz / tar.bz2 / tar.xz)")
    dv = await asyncio.to_thread(am.data_version_from_archive, dest)
    base = name[: -len(ext)] if name.lower().endswith(ext) else name
    rec = Archive(
        name=base or name, filename=filename, size=len(content),
        source="uploaded", mc_version=mc_version.strip(), data_version=max(dv or 0, 0),
        owner_user_id=user.id,
        operator_name=user.username,
    )
    db.add(rec)
    db.commit()
    db.refresh(rec)
    return _archive_out(rec)


@router.patch("/{archive_id}", response_model=ArchiveOut)
def update_archive(
    archive_id: int,
    body: ArchiveUpdate,
    user: User = Depends(require_operate),
    db: Session = Depends(get_db),
) -> ArchiveOut:
    arc = _get_archive(db, archive_id)
    _ensure_own_or_helper(user, arc)
    if body.name is not None and body.name.strip():
        arc.name = body.name.strip()
    if body.mc_version is not None:
        arc.mc_version = body.mc_version.strip()
    if body.notes is not None:
        arc.notes = body.notes.strip()
    db.commit()
    db.refresh(arc)
    return _archive_out(arc)


@router.get("/{archive_id}/download")
def download_archive(
    archive_id: int, user: User = Depends(require_auth), db: Session = Depends(get_db)
) -> FileResponse:
    arc = _get_archive(db, archive_id)
    _ensure_own_or_helper(user, arc)
    path = am.archive_path(arc.filename)
    if not path.exists():
        raise HTTPException(status_code=404, detail="存档文件丢失")
    ext = am.archive_ext(arc.filename)
    media = "application/zip" if ext == ".zip" else "application/octet-stream"
    return FileResponse(path, media_type=media, filename=f"{arc.name}{ext}")


@router.delete("/{archive_id}")
def delete_archive(
    archive_id: int, user: User = Depends(require_operate), db: Session = Depends(get_db)
) -> dict:
    arc = _get_archive(db, archive_id)
    _ensure_own_or_helper(user, arc)
    am.archive_path(arc.filename).unlink(missing_ok=True)
    db.delete(arc)
    db.commit()
    return {"ok": True}


async def _do_restore(archive_id: int, server_id: int, job_id: str) -> None:
    db = SessionLocal()
    try:
        arc = db.get(Archive, archive_id)
        server = db.get(Server, server_id)
        if arc is None or server is None:
            jobstore.fail(job_id, "存档或服务器不存在")
            return
        inst = mcdr_manager.instance_dir(server)
        try:
            await asyncio.to_thread(
                am.restore_archive, am.archive_path(arc.filename), inst,
                lambda d, t: jobstore.update(job_id, d, t),
            )
        except Exception as exc:  # noqa: BLE001
            jobstore.fail(job_id, str(exc))
            return
        jobstore.finish(job_id)
    finally:
        db.close()


@router.post("/{archive_id}/restore/{server_id}")
async def restore_archive(
    archive_id: int, server_id: int, user: User = Depends(require_operate), db: Session = Depends(get_db),
    body: ArchiveOperation | None = None,
) -> dict:
    arc = _get_archive(db, archive_id)
    _ensure_own_or_helper(user, arc)
    server = _get_server(db, server_id)
    ensure_not_protected(server)
    await _prepare_server(server, bool(body and body.force), user, "请先停止目标实例再恢复存档")
    job_id = jobstore.create()
    asyncio.create_task(_do_restore(archive_id, server_id, job_id))
    return {"job_id": job_id}
