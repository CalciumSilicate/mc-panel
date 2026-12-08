"""超平坦 level.dat 生成器。

MC 各版本 level.dat 中世界生成配置的格式不同:
  - 1.16+(DataVersion>=2504):Data.WorldGenSettings 下的 dimensions/generator(type=minecraft:flat)
  - 1.13–1.15:Data.generatorName=flat + generatorOptions(JSON 字符串)
据服务器版本选择格式并写入对应 DataVersion。返回 gzip 压缩的 level.dat 字节。
"""
from __future__ import annotations

import io
import json
import os
import secrets
import tempfile
from pathlib import Path

import nbtlib
from nbtlib import Byte, Compound, Int, List, Long, String

from . import minecraft_data_versions

_NEW_FORMAT_MIN = 2504  # 1.16 起用 WorldGenSettings
# Newer servers upgrade the generated 1.21.8-format template on first load.
_TEMPLATE_MAX_DATA_VERSION = 4440


def data_version_for(mc_version: str) -> int:
    declared = minecraft_data_versions.data_version_for(mc_version.strip())
    return min(declared or _TEMPLATE_MAX_DATA_VERSION, _TEMPLATE_MAX_DATA_VERSION)


def _layers_nbt(layers: list[dict]) -> "List":
    return List[Compound]([
        Compound({"block": String(ly["block"]), "height": Int(int(ly["height"]))})
        for ly in layers
    ])


def _flat_settings(layers: list[dict], biome: str, structures: list[str]) -> Compound:
    settings = Compound({
        "biome": String(biome),
        "layers": _layers_nbt(layers),
        "features": Byte(0),
        "lakes": Byte(0),
    })
    if structures:
        settings["structure_overrides"] = List[String]([String(s) for s in structures])
    return settings


def _world_gen_settings(layers, biome, structures, seed: int, generate_structures: bool) -> Compound:
    # 只在「生成结构」开启时给 overrides;关闭时下面 generate_features=0 全局禁用
    overworld = Compound({
        "type": String("minecraft:overworld"),
        "generator": Compound({
            "type": String("minecraft:flat"),
            "settings": _flat_settings(layers, biome, structures if generate_structures else []),
        }),
    })
    nether = Compound({
        "type": String("minecraft:the_nether"),
        "generator": Compound({
            "type": String("minecraft:noise"),
            "settings": String("minecraft:nether"),
            "biome_source": Compound({
                "type": String("minecraft:multi_noise"),
                "preset": String("minecraft:nether"),
            }),
        }),
    })
    the_end = Compound({
        "type": String("minecraft:the_end"),
        "generator": Compound({
            "type": String("minecraft:noise"),
            "settings": String("minecraft:end"),
            "biome_source": Compound({"type": String("minecraft:the_end")}),
        }),
    })
    return Compound({
        "seed": Long(seed),
        # 世界的「生成结构」总开关:0 = 完全禁用所有结构
        "generate_features": Byte(1 if generate_structures else 0),
        "bonus_chest": Byte(0),
        "dimensions": Compound({
            "minecraft:overworld": overworld,
            "minecraft:the_nether": nether,
            "minecraft:the_end": the_end,
        }),
    })


def _old_generator_options(layers, biome, structures, generate_structures: bool) -> str:
    payload: dict = {
        "layers": [{"block": ly["block"], "height": int(ly["height"])} for ly in layers],
        "biome": biome,
    }
    # structures 字段存在即生成结构;完全禁用则整段省略
    if generate_structures and structures:
        payload["structures"] = {s.split(":")[-1]: {} for s in structures}
    return json.dumps(payload, separators=(",", ":"))


def _base_data(mc_version: str, data_version: int, seed: int) -> Compound:
    return Compound({
        "DataVersion": Int(data_version),
        "version": Int(19133),
        "Version": Compound({
            "Id": Int(data_version),
            "Name": String(mc_version or ""),
            "Snapshot": Byte(0),
        }),
        "LevelName": String("world"),
        "GameType": Int(0),
        "Difficulty": Byte(2),
        "hardcore": Byte(0),
        "allowCommands": Byte(0),
        "initialized": Byte(0),
        "Time": Long(0),
        "DayTime": Long(0),
        "raining": Byte(0),
        "thundering": Byte(0),
        "DataPacks": Compound({
            "Enabled": List[String]([String("vanilla")]),
            "Disabled": List[String]([]),
        }),
    })


def build_level_dat(
    mc_version: str,
    layers: list[dict],
    biome: str,
    structures: list[str],
    generate_structures: bool = False,
    seed: int | None = None,
) -> bytes:
    if not layers:
        raise ValueError("至少需要一层")
    if seed is None:
        seed = int.from_bytes(secrets.token_bytes(8), "big", signed=True)
    data_version = data_version_for(mc_version)
    data = _base_data(mc_version, data_version, seed)

    if data_version >= _NEW_FORMAT_MIN:
        data["WorldGenSettings"] = _world_gen_settings(
            layers, biome, structures, seed, generate_structures
        )
    else:
        data["generatorName"] = String("flat")
        data["generatorVersion"] = Int(0)
        data["generatorOptions"] = String(
            _old_generator_options(layers, biome, structures, generate_structures)
        )
        data["MapFeatures"] = Byte(1 if generate_structures else 0)
        data["RandomSeed"] = Long(seed)

    nbt_file = nbtlib.File({"Data": data})
    nbt_file.root_name = ""
    fd, path = tempfile.mkstemp(suffix=".dat")
    os.close(fd)
    try:
        nbt_file.save(path, gzipped=True)
        return Path(path).read_bytes()
    finally:
        os.unlink(path)


def format_name(mc_version: str) -> str:
    return "worldgensettings" if data_version_for(mc_version) >= _NEW_FORMAT_MIN else "legacy"
