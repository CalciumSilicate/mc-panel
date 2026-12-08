"""Check installed mod files by their published fingerprints and stage replacements."""

from __future__ import annotations

import asyncio
import json
import os
import re
import stat as file_stat
import struct
import zipfile
from dataclasses import dataclass, replace
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from . import jar_cache, net
from .mod_manager import MODRINTH_API, _read_jar_meta

CURSEFORGE_API = "https://api.curseforge.com/v1"
LOADERS = {"fabric": 4, "forge": 1}
LOOKUP_ERRORS = (httpx.HTTPError, ValueError, KeyError, TypeError)


@dataclass(frozen=True)
class Candidate:
    version: str
    filename: str
    url: str
    sha1: str
    size: int


@dataclass(frozen=True)
class VersionChoice:
    id: str
    source: str
    candidate: Candidate


@dataclass(frozen=True)
class Row:
    name: str
    original: str
    current: str
    enabled: bool
    sha1: str
    status: str = "unknown"
    source: str = ""
    detail: str = ""
    candidate: Candidate | None = None
    duplicates: tuple[str, ...] = ()

    def public(self) -> dict:
        return {
            "name": self.name,
            "file_name": self.original,
            "current_file_name": self.current,
            "status": self.status,
            "source": self.source,
            "version": self.candidate.version if self.candidate else None,
            "detail": self.detail,
            "duplicate_count": len(self.duplicates),
        }


def snapshot(directory: Path) -> dict[str, tuple[int, ...]]:
    if not directory.exists():
        return {}
    files = {}
    for path in directory.iterdir():
        if path.name.removesuffix(".disabled").endswith(".jar"):
            stat = path.lstat()
            if file_stat.S_ISREG(stat.st_mode) or file_stat.S_ISLNK(stat.st_mode):
                files[path.name] = (stat.st_mode, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
    return files


def _read_rows(directory: Path) -> list[Row]:
    rows = []
    for name in sorted(snapshot(directory), key=str.lower):
        path = directory / name
        enabled = not name.endswith(".disabled")
        if path.is_symlink():
            rows.append(Row(name, name, name, enabled, "", "manual", detail="符号链接需手动处理"))
        else:
            rows.append(Row(_read_jar_meta(path)["name"], name, name, enabled, jar_cache.compute(path)))
    return rows


def _curseforge_fingerprint(path: Path) -> int:
    # CurseForge uses MurmurHash2 with seed 1, ignoring four ASCII whitespace bytes.
    data = path.read_bytes().translate(None, b" \t\r\n")
    end = len(data) & ~3
    m, mask = 0x5BD1E995, 0xFFFFFFFF
    h = 1 ^ len(data)
    for (word,) in struct.iter_unpack("<I", memoryview(data)[:end]):
        word = (word * m) & mask
        h = ((h * m) & mask) ^ ((((word >> 24) ^ word) * m) & mask)
    if end != len(data):
        h = ((h ^ int.from_bytes(data[end:], "little")) * m) & mask
    h = ((h ^ (h >> 13)) * m) & mask
    return h ^ (h >> 15)


async def _json(client: httpx.AsyncClient, method: str, url: str, **kwargs):
    response = await client.request(method, url, **kwargs)
    response.raise_for_status()
    return response.json()


def _candidate(version: str, name: str, url: str | None, sha1: str, size: int, source: str) -> Candidate | None:
    host = urlsplit(url or "").hostname or ""
    trusted = host == "cdn.modrinth.com" if source == "Modrinth" else host.endswith(".forgecdn.net")
    if (not url or not url.startswith("https://") or not trusted
            or not re.fullmatch(r"[^/\\:\x00-\x1f]+\.jar", name) or not re.fullmatch(r"[0-9a-fA-F]{40}", sha1)):
        return None
    return Candidate(version, name, url, sha1.lower(), size)


def _known(row: Row, source: str, candidate: Candidate | None, compatible: bool) -> Row:
    if candidate is not None:
        return replace(row, status="available", source=source, detail="", candidate=candidate)
    if compatible:
        return replace(row, status="manual", source=source, detail="此版本需手动下载", candidate=None)
    return replace(row, status="missing", source=source, detail="", candidate=None)


async def _modrinth_lookup(client: httpx.AsyncClient, hashes: list[str], version: str, loader: str):
    identity = {"hashes": hashes, "algorithm": "sha1"}
    return await asyncio.gather(
        _json(client, "POST", f"{MODRINTH_API}/version_files", json=identity),
        _json(client, "POST", f"{MODRINTH_API}/version_files/update",
              json={**identity, "game_versions": [version], "loaders": [loader]}),
        return_exceptions=True,
    )


def _modrinth_candidate(target: dict) -> Candidate | None:
    files = target["files"]
    primary = next((file for file in files if file.get("primary")), files[0] if files else {})
    return _candidate(
        target["version_number"], primary.get("filename", ""), primary.get("url"),
        primary.get("hashes", {}).get("sha1", ""), primary.get("size", 0), "Modrinth",
    )


def _modrinth_row(row: Row, target: dict | None, version: str, loader: str) -> Row:
    compatible = bool(target and version in target["game_versions"] and loader in target["loaders"])
    candidate = _modrinth_candidate(target) if compatible else None
    return _known(row, "Modrinth", candidate, compatible)


async def _curseforge_matches(client: httpx.AsyncClient, fingerprints: list[int]) -> dict[int, dict]:
    response = await _json(client, "POST", f"{CURSEFORGE_API}/fingerprints/432", json={"fingerprints": list(set(fingerprints))})
    return {match["file"]["fileFingerprint"]: match["file"] for match in response["data"]["exactMatches"]}


def _curseforge_match(exact: dict[int, dict], fingerprint: int, sha1: str) -> dict | None:
    match = exact.get(fingerprint)
    if match and not any(digest["algo"] == 1 and digest["value"].lower() != sha1 for digest in match.get("hashes", [])):
        return match
    return None


def _curseforge_candidate(file: dict) -> Candidate | None:
    sha1 = next((item["value"] for item in file["hashes"] if item["algo"] == 1), "")
    return _candidate(file["displayName"], file["fileName"], file["downloadUrl"], sha1, file["fileLength"], "CurseForge")


async def _curseforge_rows(client: httpx.AsyncClient, directory: Path, rows: list[Row], version: str, loader: str) -> list[Row]:
    fingerprints = await asyncio.to_thread(lambda: [_curseforge_fingerprint(directory / row.current) for row in rows])
    exact = await _curseforge_matches(client, fingerprints)
    projects: dict[int, list[dict] | None] = {}
    results = []
    for row, fingerprint in zip(rows, fingerprints, strict=True):
        match = _curseforge_match(exact, fingerprint, row.sha1)
        if not match:
            results.append(replace(row, detail="Modrinth 和 CurseForge 均未识别") if row.status == "unknown" else row)
            continue
        mod_id = match["modId"]
        if mod_id not in projects:
            try:
                response = await _json(client, "GET", f"{CURSEFORGE_API}/mods/{mod_id}/files",
                                       params={"gameVersion": version, "modLoaderType": LOADERS[loader], "pageSize": 50})
                projects[mod_id] = response["data"]
            except LOOKUP_ERRORS:
                projects[mod_id] = None
        files = projects[mod_id]
        if files is None:
            results.append(replace(row, status="lookup_failed", source="CurseForge", detail="暂时无法查询兼容版本"))
            continue
        compatible = sorted(
            (file for file in files if version in file["gameVersions"] and file.get("isAvailable", True)),
            key=lambda file: file["fileDate"], reverse=True,
        )
        candidate = None
        for file in compatible:
            candidate = _curseforge_candidate(file)
            if candidate:
                break
        results.append(_known(row, "CurseForge", candidate, bool(compatible)))
    return results


async def compatible_choices(path: Path, sha1: str, version: str, loader: str) -> tuple[str, list[VersionChoice]]:
    """Identify the installed JAR by its published fingerprint, then show alternate compatible releases."""
    async with net.client(timeout=25, headers={"User-Agent": "CalciumSilicate/mc-panel (github.com/CalciumSilicate/mc-panel)"}) as client:
        versions = await _json(client, "POST", f"{MODRINTH_API}/version_files", json={"hashes": [sha1], "algorithm": "sha1"})
        if sha1 in versions:
            project_id = versions[sha1]["project_id"]
            files = await _json(client, "GET", f"{MODRINTH_API}/project/{project_id}/version",
                                params={"game_versions": json.dumps([version]), "loaders": json.dumps([loader])})
            choices = [VersionChoice(file["id"], "Modrinth", candidate) for file in files
                       if version in file["game_versions"] and loader in file["loaders"]
                       and (candidate := _modrinth_candidate(file)) and candidate.sha1 != sha1]
            return "Modrinth", choices

    key = os.getenv("MCPANEL_CURSEFORGE_API_KEY", "").strip()
    if not key:
        return "", []
    fingerprint = await asyncio.to_thread(_curseforge_fingerprint, path)
    async with net.client(timeout=25, headers={"x-api-key": key}) as client:
        exact = await _curseforge_matches(client, [fingerprint])
        match = _curseforge_match(exact, fingerprint, sha1)
        if not match:
            return "", []
        project_id = match["modId"]
        params = {"gameVersion": version, "modLoaderType": LOADERS[loader], "pageSize": 50, "index": 0}
        choices = []
        while True:
            response = await _json(client, "GET", f"{CURSEFORGE_API}/mods/{project_id}/files", params=params)
            files = response["data"]
            choices.extend(VersionChoice(str(file["id"]), "CurseForge", candidate) for file in files
                           if version in file["gameVersions"] and file.get("isAvailable", True)
                           and (candidate := _curseforge_candidate(file)) and candidate.sha1 != sha1)
            params["index"] += len(files)
            if not files or params["index"] >= response.get("pagination", {}).get("totalCount", 0):
                break
        return "CurseForge", choices


async def resolve(directory: Path, rows: list[Row], version: str, loader: str) -> list[Row]:
    if not rows:
        return []
    hashes = list(dict.fromkeys(row.sha1 for row in rows))
    resolved: dict[str, Row] = {}
    unknown = []
    async with net.client(timeout=25, headers={"User-Agent": "CalciumSilicate/mc-panel (github.com/CalciumSilicate/mc-panel)"}) as client:
        for start in range(0, len(hashes), 100):
            group = hashes[start:start + 100]
            identities, targets = await _modrinth_lookup(client, group, version, loader)
            for row in (row for row in rows if row.sha1 in group):
                if not isinstance(identities, dict) and (not isinstance(targets, dict) or row.sha1 not in targets):
                    unknown.append(replace(row, status="lookup_failed", detail="Modrinth 查询失败"))
                elif not isinstance(targets, dict) and row.sha1 in identities:
                    resolved[row.original] = replace(row, status="lookup_failed", source="Modrinth", detail="暂时无法查询兼容版本")
                elif isinstance(targets, dict) and row.sha1 in targets:
                    try:
                        resolved[row.original] = _modrinth_row(row, targets[row.sha1], version, loader)
                    except LOOKUP_ERRORS:
                        resolved[row.original] = replace(row, status="lookup_failed", source="Modrinth", detail="兼容版本数据异常")
                elif isinstance(identities, dict) and row.sha1 in identities:
                    resolved[row.original] = _known(row, "Modrinth", None, False)
                else:
                    unknown.append(replace(row, status="unknown", source="", detail="", candidate=None))

    key = os.getenv("MCPANEL_CURSEFORGE_API_KEY", "").strip()
    if unknown and key:
        try:
            async with net.client(timeout=25, headers={"x-api-key": key}) as client:
                unknown = await _curseforge_rows(client, directory, unknown, version, loader)
        except LOOKUP_ERRORS:
            unknown = [replace(row, status="lookup_failed", source="CurseForge",
                               detail="CurseForge 查询失败" + ("，" + row.detail if row.detail else "")) for row in unknown]
    elif unknown:
        unknown = [
            replace(row, status="unchecked" if row.status == "unknown" else row.status,
                    detail="CurseForge API 未配置" + ("，" + row.detail if row.detail else "，Modrinth 未匹配"))
            for row in unknown
        ]
    resolved.update((row.original, row) for row in unknown)
    return [resolved[row.original] for row in rows]


async def inspect(directory: Path, version: str, loader: str) -> list[Row]:
    rows = await asyncio.to_thread(_read_rows, directory)
    matches = {row.original: row for row in await resolve(directory, [row for row in rows if row.sha1], version, loader)}
    groups: dict[tuple[str, str], list[Row]] = {}
    for row in matches.values():
        if row.candidate:
            key = row.candidate.filename.casefold(), row.candidate.sha1
            groups.setdefault(key, []).append(row)
    merged = {}
    folded: set[str] = set()
    for group in groups.values():
        if len(group) < 2:
            continue
        primary = group[0]
        enabled = any(row.enabled for row in group)
        target = _target_name(primary.candidate.filename, enabled)
        primary = next((row for row in group if row.current == target),
                       next((row for row in group if row.enabled), primary))
        duplicates = tuple(row.current for row in group if row.original != primary.original)
        merged[primary.original] = replace(primary, enabled=enabled, duplicates=duplicates)
        folded.update(duplicates)
    return [merged.get(row.original, matches.get(row.original, row)) for row in rows if row.original not in folded]


def _target_name(filename: str, enabled: bool) -> str:
    return filename if enabled else filename + ".disabled"


def installed_target(directory: Path, row: Row) -> Path | None:
    candidate = row.candidate
    if candidate is None:
        return None
    target = directory / _target_name(candidate.filename, row.enabled)
    if not target.is_symlink() and target.is_file() and jar_cache.compute(target) == candidate.sha1:
        return target
    return None


async def download(row: Row, directory: Path) -> Path:
    assert row.candidate is not None
    return await download_candidate(row.candidate, directory)


async def download_candidate(candidate: Candidate, directory: Path, progress=None) -> Path:
    directory.mkdir()
    dest = directory / candidate.filename
    await jar_cache.cached_download(candidate.url, dest, algo="sha1", hexhash=candidate.sha1, size=candidate.size, progress=progress)
    if jar_cache.compute(dest) != candidate.sha1 or not zipfile.is_zipfile(dest):
        raise ValueError("下载校验失败")
    return dest


def replace_installed_version(original: Path, staged: Path) -> str:
    """Replace exactly one installed file, keeping its enabled state and refusing unrelated collisions."""
    target = original.with_name(_target_name(staged.name, not original.name.endswith(".disabled")))
    if target == original:
        staged.replace(target)
    else:
        os.link(staged, target)
        try:
            original.unlink()
        except OSError:
            target.unlink()
            raise
    return target.name


def _disable(directory: Path, row: Row) -> Row:
    path = directory / row.current
    if path.name.endswith(".disabled"):
        return row
    target = path.with_name(path.name + ".disabled")
    counter = 1
    while os.path.lexists(target):
        target = path.with_name(f"{path.stem}.old-{counter}.jar.disabled")
        counter += 1
    path.rename(target)
    return replace(row, current=target.name)


def apply(directory: Path, row: Row, staged: Path | None, selected: bool) -> Row:
    try:
        existing = installed_target(directory, row) if selected else None
    except OSError:
        existing = None
    if existing is not None or staged is not None:
        original = directory / row.current
        target = existing or directory / _target_name(staged.name, row.enabled)
        try:
            if existing is None and target != original and os.path.lexists(target):
                raise FileExistsError("目标文件名已被占用")
            # Leave the replacement intact and disable competing copies before publishing it.
            row = _disable_group(directory, row, keep=target.name)
            if row.status == "disable_failed":
                return row
            if existing is None:
                if target == original:
                    staged.replace(target)
                else:
                    os.link(staged, target)
            leftovers = []
            for name in (row.current, *row.duplicates):
                path = directory / name
                if path == target:
                    continue
                try:
                    path.unlink()
                except OSError:
                    leftovers.append(name)
            detail = f"已合并 {len(row.duplicates) + 1} 份同一模组" if row.duplicates else ""
            if leftovers:
                detail = "旧 JAR 仍保留为 " + "、".join(leftovers)
            return replace(row, status="installed", detail=detail, current=target.name, duplicates=tuple(leftovers))
        except FileExistsError:
            row = replace(row, status="install_failed", detail="目标文件名已被占用")
        except OSError:
            row = replace(row, status="install_failed", detail="无法替换原文件")
    elif row.status == "available":
        row = replace(row, status="install_failed" if selected else "skipped",
                      detail="下载或校验失败" if selected else "")
    return _disable_group(directory, row)


def _disable_group(directory: Path, row: Row, *, keep: str = "") -> Row:
    paths = []
    failed = []
    for name in (row.current, *row.duplicates):
        try:
            paths.append(name if name == keep else _disable(directory, replace(row, current=name)).current)
        except OSError:
            paths.append(name)
            failed.append(name)
    row = replace(row, current=paths[0], duplicates=tuple(paths[1:]))
    if failed:
        return replace(row, status="disable_failed", detail="无法禁用旧文件 " + "、".join(failed))
    return row
