"""Pydantic v2 请求/响应模型。"""
from __future__ import annotations

from datetime import datetime
from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, field_validator

from .security import validate_password

Password = Annotated[str, AfterValidator(validate_password)]


# ---------- 鉴权 ----------
class Credentials(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: Password


class TokenResponse(BaseModel):
    token: str


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    username: str
    role: str
    verified: bool = False
    player_id: str = ""
    created_at: datetime


class MeOut(UserOut):
    """当前用户:额外带上进行中的验证信息(验证码 / 目标玩家名)。"""

    verify_code: str = ""
    verify_target: str = ""


class AuthStatusResponse(BaseModel):
    authenticated: bool
    user: UserOut | None = None


class BootstrapInfo(BaseModel):
    needs_setup: bool
    allow_register: bool


class ChangePasswordRequest(BaseModel):
    old_password: Password
    new_password: Password


class VerifyRequest(BaseModel):
    player_id: str = Field(min_length=1, max_length=64)


class VerifyInfo(BaseModel):
    code: str
    player_id: str
    command: str


class UserCreate(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: Password
    role: str = "user"


class UserUpdate(BaseModel):
    username: str | None = Field(default=None, min_length=1, max_length=64)
    role: str | None = None
    new_password: Password | None = None
    verified: bool | None = None
    player_id: str | None = None


# ---------- 互联组 ----------
class ServerGroupCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    bridge_enabled: bool = True
    qq_group_ids: list[int] = []


class ServerGroupUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    bridge_enabled: bool | None = None
    qq_group_ids: list[int] | None = None


class ServerGroupOut(BaseModel):
    id: int
    name: str
    bridge_enabled: bool
    qq_group_ids: list[int] = []
    created_at: datetime
    server_count: int = 0


# ---------- 服务器 ----------
class ServerCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    server_type: str = "vanilla"  # vanilla / fabric / forge / velocity
    mc_version: str = ""  # velocity 无需 MC 版本
    loader_version: str = ""  # fabric/forge/velocity 的核心版本
    min_memory: str = "1G"
    max_memory: str = "2G"
    port: int = 25565
    group_id: int | None = None


class ServerUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    min_memory: str | None = None
    max_memory: str | None = None
    port: int | None = None
    mc_version: str | None = None
    loader_version: str | None = None
    extra_jvm_args: str | None = None
    auto_start: bool | None = None
    java_path_override: str | None = None
    protected: bool | None = None
    group_id: int | None = None
    proxy_id: int | None = None
    start_command_override: str | None = None
    mcdr_language: str | None = None
    startup_commands: list[str] | None = None
    autostart_priority: int | None = None


# ---------- 代理网络:自定义子服 ----------
class CustomBackendCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    host: str = Field(default="127.0.0.1", min_length=1, max_length=255)
    port: int = Field(default=25565, ge=1, le=65535)


class CustomBackendOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    proxy_id: int
    name: str
    host: str
    port: int
    created_at: datetime


class PropertiesResponse(BaseModel):
    properties: dict[str, str]


class PropertiesUpdate(BaseModel):
    properties: dict[str, str]


class InstallProgress(BaseModel):
    downloaded: int
    total: int
    percent: float


USER_HIDDEN_SERVER_FIELDS = {
    "group_id", "group_name", "port",
    "auto_start", "autostart_priority", "rcon_port",
    "extra_jvm_args", "start_command_override", "startup_commands",
}


class ServerSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    server_type: str
    mc_version: str
    loader_version: str = ""
    min_memory: str
    max_memory: str
    port: int
    extra_jvm_args: str = ""
    auto_start: bool = False
    java_path_override: str = ""
    protected: bool = False
    group_id: int | None = None
    group_name: str = ""
    proxy_id: int | None = None
    start_command_override: str = ""
    mcdr_language: str = ""
    startup_commands: list[str] = []
    autostart_priority: int = 0
    rcon_enabled: bool = False
    rcon_port: int = 0  # 仅供展示;密码不回传前端
    sort_order: int = 0
    created_at: datetime
    # 运行时派生字段
    status: str = "stopped"
    needs_restart: bool = False

    @field_validator("startup_commands", mode="before")
    @classmethod
    def _parse_cmds(cls, v: object) -> object:
        if isinstance(v, str):
            try:
                import json as _json

                return _json.loads(v or "[]")
            except Exception:  # noqa: BLE001
                return []
        return v
    install: InstallProgress | None = None


class CreateServerResponse(BaseModel):
    id: int


class VersionList(BaseModel):
    versions: list[str]


class JavaInstall(BaseModel):
    path: str
    major: int | None = None


class JavaInfo(BaseModel):
    """某 MC 版本的 Java 需求与当前是否可满足(供新建对话框提示)。"""

    mc_version: str
    required_major: int | None
    satisfied: bool
    chosen_major: int | None = None
    message: str | None = None


# ---------- 世界地图地标 ----------
class MarkerCreate(BaseModel):
    dim: str = "minecraft:overworld"
    name: str = Field(min_length=1, max_length=64)
    x: float
    y: float = 64.0
    z: float
    icon: str = Field(default="📍", max_length=16)
    color: str = Field(default="#f87171", max_length=16)


class MarkerUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=64)
    x: float | None = None
    y: float | None = None
    z: float | None = None
    icon: str | None = Field(default=None, max_length=16)
    color: str | None = Field(default=None, max_length=16)


class MarkerOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    server_id: int
    dim: str
    name: str
    x: float
    y: float
    z: float
    icon: str
    color: str
    created_at: datetime


# ---------- 仪表盘 ----------
class ResourceUsage(BaseModel):
    used_gb: float
    total_gb: float
    percent: float


class DashboardArchive(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    size: int
    source: str
    created_at: datetime


class HostResourcePoint(BaseModel):
    time: float
    cpu: float
    memory: float


class DashboardOverview(BaseModel):
    cpu_percent: float
    memory: ResourceUsage
    disk: ResourceUsage
    total_servers: int
    running_servers: int
    servers: list[ServerSummary]
    sampled_at: datetime
    cpu_threads: int
    host_uptime_seconds: int | None = None
    available_memory_gb: float
    free_disk_gb: float
    archive_count: int | None = None
    archive_bytes: int | None = None
    recent_archives: list[DashboardArchive] | None = None
    history: list[HostResourcePoint]
    history_interval_seconds: int


# ---------- 系统设置 ----------
class ArchiveOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    filename: str
    size: int
    source: str
    source_server_id: int | None
    mc_version: str
    data_version: int | None = None
    notes: str = ""
    owner_user_id: int | None = None
    operator_name: str = ""
    created_at: datetime


class SettingsResponse(BaseModel):
    python_executable: str
    java_command: str
    default_min_memory: str
    default_max_memory: str
    token_expire_minutes: int
    download_proxy: str = ""
    allow_register: bool = False
    port_min: int = 25565
    port_max: int = 25999
    base_url: str = ""
    onebot_enabled: bool = False
    onebot_ws_url: str = ""
    onebot_token: str = ""
    onebot_connected: bool = False
    # Java 安装池(带探测到的大版本)
    java_installs: list[JavaInstall] = []


class SettingsUpdate(BaseModel):
    python_executable: str | None = None
    java_command: str | None = None
    default_min_memory: str | None = None
    default_max_memory: str | None = None
    token_expire_minutes: int | None = Field(default=None, ge=5)
    download_proxy: str | None = None
    allow_register: bool | None = None
    port_min: int | None = Field(default=None, ge=1, le=65535)
    port_max: int | None = Field(default=None, ge=1, le=65535)
    base_url: str | None = None
    onebot_enabled: bool | None = None
    onebot_ws_url: str | None = None
    onebot_token: str | None = None
    # Java 安装池路径列表(整体替换);为 None 时不改动
    java_paths: list[str] | None = None


class OneBotPrivateTestRequest(BaseModel):
    ws_url: str = Field(min_length=1, max_length=255)
    token: str = Field(default="", max_length=255)
    qq: str = Field(min_length=1, max_length=32)
    message: str = Field(default="MC Panel QQ 互通测试消息", min_length=1, max_length=300)
