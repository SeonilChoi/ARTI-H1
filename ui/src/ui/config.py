"""Settings of the operator screen. The robot address comes from the gateway config, so it lives in one place."""

from __future__ import annotations

import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import yaml

DEFAULT_CONFIG = Path(__file__).resolve().parents[2] / "config" / "ui.yaml"


@dataclass
class GatewaySettings:
    dir: Path
    config: Path
    binary: Path
    robot_kind: str          # zenoh, read from the gateway config
    connect: Optional[str]   # robot.link.connect when robot_kind is zenoh


@dataclass
class StatusSettings:
    stale_after: float = 0.5
    push_period: float = 0.1
    commander_window: float = 1.0


@dataclass
class ChatSettings:
    enabled: bool = True
    provider: str = "gemini"
    model: str = "gemini-3.8-flash"
    effort: str = "medium"
    max_tokens: int = 16000
    fallbacks: bool = True
    confirm_moving_tools: bool = True
    moving_tools: list[str] = field(default_factory=lambda: ["walk", "set_stand_pose", "switch_policy"])
    approval_timeout: float = 60.0
    max_tool_rounds: int = 20
    system: Optional[str] = None   # system prompt text; None: the operator-screen prompt (chat.SYSTEM)


@dataclass
class Settings:
    host: str
    port: int
    gateway: GatewaySettings
    status: StatusSettings
    chat: ChatSettings


def _built_binary(d: Path) -> Path:
    return d / "target" / "release" / ("gateway.exe" if sys.platform == "win32" else "gateway")


def load_gateway(gw_dir: Path, gw_config: Path, binary: Optional[str]) -> GatewaySettings:
    with open(gw_config, encoding="utf-8") as f:
        robot = (yaml.safe_load(f) or {}).get("robot", {})
    kind = robot.get("kind", "zenoh")
    connect = robot.get("link", {}).get("connect") if kind == "zenoh" else None
    exe = Path(binary) if binary else _built_binary(gw_dir)
    if not exe.is_absolute():
        exe = (gw_dir / exe).resolve()
    return GatewaySettings(dir=gw_dir, config=gw_config, binary=exe, robot_kind=kind, connect=connect)


def load_settings(path: Path | str = DEFAULT_CONFIG) -> Settings:
    path = Path(path).resolve()
    with open(path, encoding="utf-8") as f:
        y = yaml.safe_load(f) or {}
    srv, gw = y.get("server", {}), y.get("gateway", {})
    gw_dir = (path.parent / gw.get("dir", "../../gateway")).resolve()
    gw_config = (gw_dir / gw.get("config", "config/gateway.yaml")).resolve()
    return Settings(
        host=srv.get("host", "127.0.0.1"),
        port=int(srv.get("port", 8080)),
        gateway=load_gateway(gw_dir, gw_config, gw.get("binary")),
        status=StatusSettings(**y.get("status", {})),
        chat=ChatSettings(**y.get("chat", {})),
    )
