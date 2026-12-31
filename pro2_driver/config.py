"""Persistent JSON configuration for Switch Pro 2 Wireless Driver."""

from __future__ import annotations

import json
import logging
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path

logger = logging.getLogger(__name__)


def get_app_dir() -> Path:
    """Return directory where persistent files (config.json, crash.log) should live."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def get_resource_path(relative: str) -> Path:
    """Return path to bundled read-only assets (works both frozen and unfrozen)."""
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
    return base / relative


DEFAULT_CONFIG_PATH = get_app_dir() / "config.json"

# Available remap targets for extra Pro 2 buttons (GL, GR, C, CAPTURE, HOME)
REMAP_TARGETS = [
    "None",
    "A",
    "B",
    "X",
    "Y",
    "L",
    "R",
    "ZL",
    "ZR",
    "L_STICK",
    "R_STICK",
    "PLUS",
    "MINUS",
    "UP",
    "DOWN",
    "LEFT",
    "RIGHT",
    "GUIDE",
    "DS4_TOUCHPAD",
    "SCREENSHOT",
    "XBOX_GAME_BAR",
    "STEAM_BIG_PICTURE",
]

REMAP_TARGET_LABELS = {
    "None": "禁用",
    "A": "A / ✕",
    "B": "B / ○",
    "X": "X / □",
    "Y": "Y / △",
    "L": "L / LB",
    "R": "R / RB",
    "ZL": "ZL / LT",
    "ZR": "ZR / RT",
    "L_STICK": "L3 (左摇杆按下)",
    "R_STICK": "R3 (右摇杆按下)",
    "PLUS": "+ / Start",
    "MINUS": "- / Back",
    "UP": "十字键 上",
    "DOWN": "十字键 下",
    "LEFT": "十字键 左",
    "RIGHT": "十字键 右",
    "GUIDE": "Xbox Guide / PS 键",
    "DS4_TOUCHPAD": "DS4 触摸板按下",
    "SCREENSHOT": "系统截屏 (Win+PrtSc)",
    "XBOX_GAME_BAR": "Xbox Game Bar",
    "STEAM_BIG_PICTURE": "Steam 大屏幕模式",
}


@dataclass
class DriverConfig:
    # Virtual controller output mode: "xbox360" or "ds4"
    emulation_mode: str = "xbox360"
    # ABXY layout: "xbox" (physical position match) or "switch" (label match)
    abxy_layout: str = "xbox"

    # Extra Pro 2 buttons remapping
    gl_mapping: str = "L_STICK"
    gr_mapping: str = "R_STICK"
    c_mapping: str = "DS4_TOUCHPAD"
    capture_mapping: str = "SCREENSHOT"
    home_mapping: str = "GUIDE"

    # Stick tuning
    stick_deadzone: float = 0.06
    stick_outer_threshold: float = 0.96

    # Rumble tuning (0.0 .. 1.5)
    rumble_strength: float = 1.0
    rumble_enabled: bool = True

    # BLE connection & pairing behavior
    auto_pair_on_sync: bool = True
    allow_other_host_devices: bool = True
    auto_scan_on_start: bool = True

    # Cemuhook DSU motion server
    dsu_enabled: bool = True
    dsu_host: str = "127.0.0.1"
    dsu_port: int = 26760

    # UI behavior
    minimize_to_tray: bool = True

    # Saved per-controller gyro zero-bias offsets: { "AA:BB:CC:DD:EE:FF": [bx, by, bz] }
    gyro_calibration: dict[str, list[float]] = field(default_factory=dict)

    def save(self, path: Path = DEFAULT_CONFIG_PATH) -> None:
        try:
            path.write_text(
                json.dumps(asdict(self), indent=2, ensure_ascii=False),
                encoding="utf-8",
            )
        except Exception as exc:
            logger.warning("Failed to save config to %s: %s", path, exc)

    @classmethod
    def load(cls, path: Path = DEFAULT_CONFIG_PATH) -> "DriverConfig":
        if not path.exists():
            cfg = cls()
            cfg.save(path)
            return cfg
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            valid_fields = {f.name for f in cls.__dataclass_fields__.values()}
            filtered = {k: v for k, v in raw.items() if k in valid_fields}
            return cls(**filtered)
        except Exception as exc:
            logger.warning("Failed to load config from %s, using defaults: %s", path, exc)
            return cls()
