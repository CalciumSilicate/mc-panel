"""Mod management routes: local files and Modrinth installs."""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import jar_cache, jobs as jobstore
from .. import mod_presets
from .. import mod_reinstall
from ..config import MOD_LIBRARY
from ..database import SessionLocal, get_db
from ..deps import ensure_not_protected, require_helper
from ..mcdr import manager as mcdr_manager
from ..mod_manager import manager as mods
from ..models import Server

router = APIRouter(prefix="/mods", tags=["mods"])


class InstallFromLibraryBody(BaseModel):
    file_name: str


class InstallModBody(BaseModel):
    version_id: str


class CopyToBody(BaseModel):
    targets: list[int]


class ReinstallCheckBody(BaseModel):
    mc_version: str


class ReinstallBody(BaseModel):
    plan_id: str
    selected: list[str] = Field(default_factory=list)
    retry: bool = False


class ChangeModVersionBody(BaseModel):
    version_id: str = Field(min_length=1, max_length=128)
    source: str = Field(pattern=r"^(Modrinth|CurseForge)$")
    sha1: str = Field(pattern=r"^[0-9a-f]{40}$")
    mc_version: str = Field(min_length=1, max_length=64)


@dataclass
class ReinstallPlan:
    server_id: int
    target: tuple[str, str, str, str]
    files: dict[str, tuple[int, ...]]
    rows: list[mod_reinstall.Row]
    expires: float
    job_id: str | None = None
    finished: bool = False


_reinstall_plans: dict[str, ReinstallPlan] = {}


def _get_server(db: Session, server_id: int) -> Server:
    server = db.get(Server, server_id)
    if server is None:
        raise HTTPException(status_code=404, detail="server not found")
    return server


def _refresh_preset_status(server: Server) -> None:
    mod_presets.scan_status(server)


def _ensure_modifiable(server: Server) -> None:
    ensure_not_protected(server)
    if server.server_type == "vanilla":
        raise HTTPException(status_code=409, detail="原版服务器不支持模组")
    if mcdr_manager.get_status(server) not in ("stopped", "error"):
        raise HTTPException(status_code=409, detail="请先停止服务器再修改模组")


def _reinstall_target(server: Server) -> tuple[str, str, str, str]:
    ensure_not_protected(server)
    if server.server_type not in mod_reinstall.LOADERS:
        raise HTTPException(status_code=409, detail="仅 Fabric 和 Forge 实例支持按版本重装模组")
    return server.mc_version, server.server_type, server.loader_version, server.dir_name


def _verify_reinstall_target(server: Server, plan: ReinstallPlan, *, may_wait: bool = False) -> str:
    if _reinstall_target(server) != plan.target:
        raise HTTPException(status_code=409, detail="实例版本已变化，请重新检查兼容性")
    status = mcdr_manager.get_status(server)
    if status != "stopped" and not (may_wait and status == "installing"):
        raise HTTPException(status_code=409, detail="请在核心安装成功且实例停止后重装模组")
    return status


@router.post("/server/{server_id}/reinstall/check")
async def check_reinstall(
    server_id: int, body: ReinstallCheckBody, _: str = Depends(require_helper), db: Session = Depends(get_db),
) -> dict:
    server = _get_server(db, server_id)
    target = _reinstall_target(server)
    if target[0] != body.mc_version:
        raise HTTPException(status_code=409, detail="实例版本已变化，请重新打开实例编辑")
    directory = mods.mods_dir(mcdr_manager.instance_dir(server))
    files = mod_reinstall.snapshot(directory)
    db.rollback()  # Release the read transaction while querying external catalogs.
    try:
        rows = await mod_reinstall.inspect(directory, target[0], target[1])
    except OSError as exc:
        raise HTTPException(status_code=409, detail="读取模组文件失败，请重新检查兼容性") from exc
    if _reinstall_target(_get_server(db, server_id)) != target or mod_reinstall.snapshot(directory) != files:
        raise HTTPException(status_code=409, detail="实例或模组文件已变化，请重新检查兼容性")
    now = time.monotonic()
    for key, old in list(_reinstall_plans.items()):
        if old.job_id is None and old.expires <= now:
            del _reinstall_plans[key]
    if len(_reinstall_plans) >= 200:
        removable = next((key for key, old in _reinstall_plans.items() if old.job_id is None), None)
        if removable is None:
            raise HTTPException(status_code=503, detail="重装任务较多，请稍后检查")
        del _reinstall_plans[removable]
    plan_id = uuid4().hex
    _reinstall_plans[plan_id] = ReinstallPlan(server_id, target, files, rows, now + 1800)
    return {"plan_id": plan_id, "rows": [row.public() for row in rows]}


async def _run_reinstall(plan: ReinstallPlan, job_id: str, selected: set[str], retry: bool, directory: Path) -> None:
    try:
        # The version-save route starts core installation separately. Wait for it before writing mods.
        deadline = time.monotonic() + 900
        while True:
            with SessionLocal() as db:
                status = _verify_reinstall_target(_get_server(db, plan.server_id), plan, may_wait=True)
            if status == "stopped":
                break
            if time.monotonic() >= deadline:
                raise HTTPException(status_code=409, detail="等待核心安装超时，请确认核心状态后重试")
            await asyncio.sleep(1)

        if mod_reinstall.snapshot(directory) != plan.files:
            raise HTTPException(status_code=409, detail="模组文件已变化，请重新检查兼容性")
        rows = [row for row in plan.rows if not retry or row.status in ("lookup_failed", "install_failed")]
        if retry:
            lookup = [row for row in rows if row.status == "lookup_failed"]
            checked = {row.original: row for row in await mod_reinstall.resolve(directory, lookup, plan.target[0], plan.target[1])}
            rows = [checked.get(row.original, row) for row in rows]
            selected = {row.original for row in rows if row.candidate is not None}

        jobstore.update(job_id, 0, len(rows))
        with TemporaryDirectory(prefix=".mod-reinstall-", dir=directory.parent) as temp:
            staged: dict[str, Path] = {}
            for index, row in enumerate(rows):
                if row.original in selected and row.candidate is not None:
                    try:
                        if not await asyncio.to_thread(mod_reinstall.installed_target, directory, row):
                            staged[row.original] = await mod_reinstall.download(row, Path(temp) / str(index))
                    except (OSError, RuntimeError, *mod_reinstall.LOOKUP_ERRORS):
                        pass  # Keep and disable the original; report this row in the result.
                jobstore.update(job_id, index + 1, len(rows))

            async with mcdr_manager.lifecycle_lock(plan.server_id):
                with SessionLocal() as db:
                    server = _get_server(db, plan.server_id)
                    _verify_reinstall_target(server, plan)
                    if mod_reinstall.snapshot(directory) != plan.files:
                        raise HTTPException(status_code=409, detail="模组文件已变化，请重新检查兼容性")
                    applied = {row.original: mod_reinstall.apply(directory, row, staged.get(row.original), row.original in selected) for row in rows}
                    plan.rows = [applied.get(row.original, row) for row in plan.rows]
                    plan.files = mod_reinstall.snapshot(directory)
                    plan.finished = True
                    _refresh_preset_status(server)
        jobstore.finish(job_id, result=[row.public() for row in plan.rows])
    except HTTPException as exc:
        jobstore.fail(job_id, str(exc.detail))
    except asyncio.CancelledError:
        jobstore.fail(job_id, "重装任务已中断，请重新检查兼容性")
        raise
    except Exception:  # noqa: BLE001 - Upstream and filesystem details can contain private data.
        jobstore.fail(job_id, "模组重装任务失败，请重新检查兼容性")
    finally:
        plan.job_id = None
        plan.expires = time.monotonic() + 1800


@router.post("/server/{server_id}/reinstall")
async def reinstall_mods(
    server_id: int, body: ReinstallBody, _: str = Depends(require_helper), db: Session = Depends(get_db),
) -> dict:
    server = _get_server(db, server_id)
    plan = _reinstall_plans.get(body.plan_id)
    if plan is None or plan.server_id != server_id or plan.expires <= time.monotonic():
        raise HTTPException(status_code=409, detail="兼容清单已失效，请重新检查")
    _verify_reinstall_target(server, plan, may_wait=True)
    if any(old.server_id == server_id and old.job_id is not None for old in _reinstall_plans.values()):
        raise HTTPException(status_code=409, detail="此实例已有模组重装任务")
    selected = set(body.selected)
    if body.retry:
        valid = plan.finished and not selected and any(row.status in ("lookup_failed", "install_failed") for row in plan.rows)
    else:
        valid = not plan.finished and selected <= {row.original for row in plan.rows if row.status == "available"}
    if not valid or not plan.rows:
        raise HTTPException(status_code=409, detail="重装项目与兼容清单不一致，请重新检查")
    directory = mods.mods_dir(mcdr_manager.instance_dir(server))
    job_id = plan.job_id = jobstore.create()
    asyncio.create_task(_run_reinstall(plan, job_id, selected, body.retry, directory))
    return {"job_id": job_id}


def _copy_all(src_dir, dst_dir) -> int:
    import shutil

    if not src_dir.exists():
        return 0
    dst_dir.mkdir(parents=True, exist_ok=True)
    n = 0
    for entry in src_dir.iterdir():
        target = dst_dir / entry.name
        if entry.is_dir():
            shutil.copytree(entry, target, dirs_exist_ok=True)
        else:
            shutil.copy2(entry, target)
        n += 1
    return n


@router.get("/server/{server_id}")
def list_installed(
    server_id: int, _: str = Depends(require_helper), db: Session = Depends(get_db)
) -> list[dict]:
    server = _get_server(db, server_id)
    return mods.list_mods(mcdr_manager.instance_dir(server), server.server_type)


def _installed_version_target(server: Server, file_name: str) -> tuple[tuple[str, str, str, str], Path, tuple[int, ...]]:
    target = _reinstall_target(server)
    _ensure_modifiable(server)
    if not file_name.removesuffix(".disabled").endswith(".jar") or any(char in file_name for char in "/\\:"):
        raise HTTPException(status_code=404, detail="模组文件不存在")
    directory = mods.mods_dir(mcdr_manager.instance_dir(server))
    path = directory / file_name
    try:
        signature = mod_reinstall.snapshot(directory).get(file_name)
    except OSError as exc:
        raise HTTPException(status_code=409, detail="无法读取模组文件") from exc
    if signature is None or path.is_symlink():
        raise HTTPException(status_code=404, detail="模组文件不存在或无法替换")
    return target, path, signature


async def _installed_choices(path: Path, target: tuple[str, str, str, str], expected_sha1: str | None = None):
    try:
        sha1 = await asyncio.to_thread(jar_cache.compute, path)
        if expected_sha1 is not None and sha1 != expected_sha1:
            raise HTTPException(status_code=409, detail="原模组文件已变化，请重新选择版本")
        source, choices = await mod_reinstall.compatible_choices(path, sha1, target[0], target[1])
        return sha1, source, choices
    except OSError as exc:
        raise HTTPException(status_code=409, detail="原模组文件已变化，请重新选择版本") from exc
    except mod_reinstall.LOOKUP_ERRORS as exc:
        raise HTTPException(status_code=502, detail="暂时无法查询模组版本，请重试") from exc


@router.get("/server/{server_id}/installed/{file_name}/versions")
async def installed_mod_versions(
    server_id: int, file_name: str, _: str = Depends(require_helper), db: Session = Depends(get_db),
) -> dict:
    target, path, signature = _installed_version_target(_get_server(db, server_id), file_name)
    db.rollback()
    sha1, source, choices = await _installed_choices(path, target)
    if _installed_version_target(_get_server(db, server_id), file_name) != (target, path, signature):
        raise HTTPException(status_code=409, detail="实例或模组文件已变化，请重新查询")
    return {"mc_version": target[0], "sha1": sha1, "source": source, "versions": [
        {"id": choice.id, "version": choice.candidate.version, "file_name": choice.candidate.filename}
        for choice in choices
    ]}


@router.post("/server/{server_id}/installed/{file_name}/versions")
async def change_installed_mod_version(
    server_id: int, file_name: str, body: ChangeModVersionBody, _: str = Depends(require_helper), db: Session = Depends(get_db),
) -> dict:
    target, path, signature = _installed_version_target(_get_server(db, server_id), file_name)
    if target[0] != body.mc_version:
        raise HTTPException(status_code=409, detail="实例游戏版本已变化，请重新选择模组版本")
    db.rollback()
    _, source, choices = await _installed_choices(path, target, body.sha1)
    choice = next((item for item in choices if item.id == body.version_id and item.source == body.source), None)
    if source != body.source or choice is None:
        raise HTTPException(status_code=409, detail="该版本当前不可用，请重新查询")

    job_id = jobstore.create()

    async def task() -> None:
        try:
            with TemporaryDirectory(prefix=".mod-version-", dir=path.parent.parent) as directory:
                staged = await mod_reinstall.download_candidate(
                    choice.candidate, Path(directory) / "staged", lambda done, total: jobstore.update(job_id, done, total),
                )
                async with mcdr_manager.lifecycle_lock(server_id):
                    with SessionLocal() as session:
                        server = _get_server(session, server_id)
                        if _installed_version_target(server, file_name) != (target, path, signature):
                            raise HTTPException(status_code=409, detail="实例或模组文件已变化，请重新查询")
                        name = mod_reinstall.replace_installed_version(path, staged)
                        _refresh_preset_status(server)
            jobstore.finish(job_id, name)
        except HTTPException as exc:
            jobstore.fail(job_id, str(exc.detail))
        except FileExistsError:
            jobstore.fail(job_id, "目标文件名已被占用，请先检查已安装模组")
        except (OSError, RuntimeError, *mod_reinstall.LOOKUP_ERRORS):
            jobstore.fail(job_id, "无法下载、校验或替换模组文件")
        except asyncio.CancelledError:
            jobstore.fail(job_id, "版本变更已中断，请刷新模组列表")
            raise

    asyncio.create_task(task())
    return {"job_id": job_id}


@router.post("/server/{server_id}/copy-to")
def copy_to(server_id: int, body: CopyToBody, _: str = Depends(require_helper), db: Session = Depends(get_db)) -> dict:
    """Copy all managed jars from this server to selected servers."""
    src = _get_server(db, server_id)
    src_dir = mods.managed_dir(mcdr_manager.instance_dir(src), src.server_type)
    results = []
    for tid in body.targets:
        t = db.get(Server, tid)
        if t is None or tid == server_id:
            continue
        if t.protected:
            results.append({"name": t.name, "status": "error", "detail": "server protected"})
            continue
        try:
            _ensure_modifiable(t)
            n = _copy_all(src_dir, mods.managed_dir(mcdr_manager.instance_dir(t), t.server_type))
            _refresh_preset_status(t)
            mcdr_manager.mark_needs_restart(t.id)
            results.append({"name": t.name, "status": "ok", "detail": f"copied {n} files"})
        except Exception as exc:  # noqa: BLE001
            results.append({"name": t.name, "status": "error", "detail": str(exc)})
    return {"results": results}


@router.post("/server/{server_id}/switch/{file_name}")
def switch_mod(
    server_id: int,
    file_name: str,
    enable: bool = Query(...),
    _: str = Depends(require_helper),
    db: Session = Depends(get_db),
) -> dict:
    server = _get_server(db, server_id)
    _ensure_modifiable(server)
    try:
        new_name = mods.switch_mod(mcdr_manager.instance_dir(server), file_name, enable, server.server_type)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    _refresh_preset_status(server)
    mcdr_manager.mark_needs_restart(server.id)
    return {"file_name": new_name, "enabled": enable}


@router.delete("/server/{server_id}/{file_name}")
def delete_mod(
    server_id: int, file_name: str, _: str = Depends(require_helper), db: Session = Depends(get_db)
) -> dict:
    server = _get_server(db, server_id)
    _ensure_modifiable(server)
    mods.delete_mod(mcdr_manager.instance_dir(server), file_name, server.server_type)
    _refresh_preset_status(server)
    mcdr_manager.mark_needs_restart(server.id)
    return {"ok": True}


@router.post("/server/{server_id}/upload")
async def upload_mod(
    server_id: int,
    file: UploadFile = File(...),
    _: str = Depends(require_helper),
    db: Session = Depends(get_db),
) -> dict:
    server = _get_server(db, server_id)
    _ensure_modifiable(server)
    content = await file.read()
    _ensure_modifiable(server)
    try:
        name = mods.save_upload(mcdr_manager.instance_dir(server), file.filename or "mod.jar", content, server.server_type)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    _refresh_preset_status(server)
    mcdr_manager.mark_needs_restart(server.id)
    return {"file_name": name}


@router.get("/library")
def list_library(_: str = Depends(require_helper)) -> list[dict]:
    return mods.scan_dir(MOD_LIBRARY)


@router.post("/library/upload")
async def upload_library(file: UploadFile = File(...), _: str = Depends(require_helper)) -> dict:
    content = await file.read()
    try:
        name = mods.save_file(MOD_LIBRARY, file.filename or "mod.jar", content)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"file_name": name}


@router.delete("/library/{file_name}")
def delete_library(file_name: str, _: str = Depends(require_helper)) -> dict:
    mods.delete_file(MOD_LIBRARY, file_name)
    return {"ok": True}


@router.post("/server/{server_id}/install-from-library")
def install_from_library(
    server_id: int,
    body: InstallFromLibraryBody,
    _: str = Depends(require_helper),
    db: Session = Depends(get_db),
) -> dict:
    server = _get_server(db, server_id)
    _ensure_modifiable(server)
    try:
        name = mods.install_from_library(MOD_LIBRARY, mcdr_manager.instance_dir(server), body.file_name, server.server_type)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    _refresh_preset_status(server)
    mcdr_manager.mark_needs_restart(server.id)
    return {"file_name": name}


def _strip_disabled(n: str) -> str:
    return n[: -len(".disabled")] if n.endswith(".disabled") else n


@router.post("/library/{file_name}/replace")
async def replace_library(
    file_name: str,
    file: UploadFile = File(...),
    _: str = Depends(require_helper),
    db: Session = Depends(get_db),
) -> dict:
    """Replace a library jar and replace installed copies across servers."""
    old = next((i for i in mods.scan_dir(MOD_LIBRARY) if i["file_name"] == file_name), None)
    if old is None:
        raise HTTPException(status_code=404, detail="library file not found")
    content = await file.read()
    try:
        new_name = mods.save_file(MOD_LIBRARY, file.filename or "mod.jar", content)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if new_name != file_name:
        mods.delete_file(MOD_LIBRARY, file_name)

    old_id = old["id"]
    old_stripped = _strip_disabled(file_name)
    for server in db.scalars(select(Server)).all():
        if server.protected or server.server_type == "vanilla" or mcdr_manager.get_status(server) not in ("stopped", "error"):
            continue
        inst = mcdr_manager.instance_dir(server)
        replaced = False
        for item in mods.list_mods(inst, server.server_type):
            if (old_id and item["id"] == old_id) or _strip_disabled(item["file_name"]) == old_stripped:
                mods.delete_mod(inst, item["file_name"], server.server_type)
                replaced = True
        if replaced:
            mods.install_from_library(MOD_LIBRARY, inst, new_name, server.server_type)
            _refresh_preset_status(server)
    return {"file_name": new_name}


@router.get("/search")
async def search_mods(
    q: str = Query(default=""),
    mc_version: str | None = Query(default=None),
    loader: str | None = Query(default=None),
    limit: int = Query(default=20),
    offset: int = Query(default=0),
    _: str = Depends(require_helper),
) -> list[dict]:
    try:
        return await mods.search_modrinth(q, mc_version, loader, limit, offset)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"search failed: {exc}") from exc


@router.get("/versions")
async def mod_versions(
    project_id: str = Query(...),
    mc_version: str | None = Query(default=None),
    loader: str | None = Query(default=None),
    _: str = Depends(require_helper),
) -> list[dict]:
    try:
        return await mods.list_versions(project_id, mc_version, loader)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"fetch versions failed: {exc}") from exc


@router.post("/server/{server_id}/install")
async def install_mod(
    server_id: int,
    body: InstallModBody,
    _: str = Depends(require_helper),
    db: Session = Depends(get_db),
) -> dict:
    server = _get_server(db, server_id)
    _ensure_modifiable(server)
    inst = mcdr_manager.instance_dir(server)
    job_id = jobstore.create()

    async def task() -> None:
        try:
            # Downloads may take minutes. Stage them away from the live server
            # and recheck state before copying any jars into its mod directory.
            with TemporaryDirectory(prefix="mc-panel-mods-") as temp:
                staging = Path(temp)
                name = await mods.install_from_modrinth(
                    staging,
                    body.version_id,
                    progress=lambda d, t: jobstore.update(job_id, d, t),
                    mc_version=server.mc_version,
                    server_type=server.server_type,
                )
                _ensure_modifiable(server)
                _copy_all(mods.managed_dir(staging, server.server_type), mods.managed_dir(inst, server.server_type))
            jobstore.finish(job_id, name)
            _refresh_preset_status(server)
            mcdr_manager.mark_needs_restart(server.id)
        except Exception as exc:  # noqa: BLE001
            jobstore.fail(job_id, str(exc))

    asyncio.create_task(task())
    return {"job_id": job_id}
