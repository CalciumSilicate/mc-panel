"""Minecraft Java save version metadata from Misode's generated version catalog."""

from __future__ import annotations

import asyncio
import json
import logging
import tempfile
from pathlib import Path

import httpx

from . import net
from .config import DATA_DIR

CATALOG_URL = "https://api.github.com/repos/misode/mcmeta/contents/versions/data.json?ref=summary"
CACHE_PATH = DATA_DIR / "minecraft-data-versions.json"
REFRESH_INTERVAL = 6 * 60 * 60
RETRY_INTERVAL = 15 * 60
log = logging.getLogger(__name__)

# Exact offline baseline for first startup and for 1.13.x, which predates mcmeta.
_BASELINE: dict[str, int] = {
    "1.13": 1519, "1.13.1": 1628, "1.13.2": 1631,
    "1.14": 1952, "1.14.1": 1957, "1.14.2": 1963, "1.14.3": 1968, "1.14.4": 1976,
    "1.15": 2225, "1.15.1": 2227, "1.15.2": 2230,
    "1.16": 2566, "1.16.1": 2567, "1.16.2": 2578, "1.16.3": 2580, "1.16.4": 2584, "1.16.5": 2586,
    "1.17": 2724, "1.17.1": 2730,
    "1.18": 2860, "1.18.1": 2865, "1.18.2": 2975,
    "1.19": 3105, "1.19.1": 3117, "1.19.2": 3120, "1.19.3": 3218, "1.19.4": 3337,
    "1.20": 3463, "1.20.1": 3465, "1.20.2": 3578, "1.20.3": 3698, "1.20.4": 3700,
    "1.20.5": 3837, "1.20.6": 3839,
    "1.21": 3953, "1.21.1": 3955, "1.21.2": 4080, "1.21.3": 4082, "1.21.4": 4189,
    "1.21.5": 4325, "1.21.6": 4435, "1.21.7": 4438, "1.21.8": 4440,
}


def _indexes(rows: object) -> tuple[dict[str, int], dict[int, str]]:
    if not isinstance(rows, list):
        raise ValueError("expected a version list")
    by_name: dict[str, int] = {}
    by_number: dict[int, str] = {}
    # mcmeta orders versions newest first. Prefer official releases if IDs are ever shared.
    for row in sorted(rows, key=lambda item: not isinstance(item, dict) or item.get("type") != "release"):
        if not isinstance(row, dict):
            raise ValueError("invalid version entry")
        name, number = row.get("id"), row.get("data_version")
        if isinstance(name, str) and 0 < len(name) <= 64 and type(number) is int and number > 0:
            by_name.setdefault(name, number)
            by_number.setdefault(number, name)
    if by_name.get("1.21.8") != _BASELINE["1.21.8"]:
        raise ValueError("version catalog is missing its expected release metadata")
    for name, number in _BASELINE.items():
        by_name.setdefault(name, number)
        by_number.setdefault(number, name)
    return by_name, by_number


_catalog = (_BASELINE, {number: name for name, number in _BASELINE.items()})


def data_version_for(version: str) -> int | None:
    return _catalog[0].get(version)


def version_for_data_version(number: int) -> str | None:
    return _catalog[1].get(number)


def load_cached() -> None:
    global _catalog
    try:
        _catalog = _indexes(json.loads(CACHE_PATH.read_bytes()))
    except FileNotFoundError:
        pass
    except (OSError, ValueError) as exc:
        log.warning("Could not read the Minecraft version cache: %s", exc)


def _save_cache(payload: bytes, path: Path) -> None:
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=f".{path.name}.", delete=False) as temp:
            temporary = Path(temp.name)
            temp.write(payload)
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


async def refresh() -> None:
    global _catalog
    async with net.client(timeout=20) as client:
        response = await client.get(CATALOG_URL, headers={"Accept": "application/vnd.github.raw+json"})
        response.raise_for_status()
    new_catalog = _indexes(response.json())
    _catalog = new_catalog
    try:
        await asyncio.to_thread(_save_cache, response.content, CACHE_PATH)
    except OSError as exc:
        log.warning("Could not persist the Minecraft version cache: %s", exc)


async def worker() -> None:
    while True:
        try:
            await refresh()
        except (httpx.HTTPError, ValueError) as exc:
            log.warning("Could not refresh the Minecraft version catalog: %s", exc)
            await asyncio.sleep(RETRY_INTERVAL)
        else:
            await asyncio.sleep(REFRESH_INTERVAL)
