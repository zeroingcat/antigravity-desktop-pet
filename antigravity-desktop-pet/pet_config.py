from __future__ import annotations

import json
from pathlib import Path
from typing import Any

APP_DIR = Path(__file__).resolve().parent
CONFIG_PATH = APP_DIR / "config.json"
ASSETS_DIR = APP_DIR / "assets"
DEFAULT_STATUSLINE_FILE = Path.home() / ".gemini" / "antigravity-cli" / "pet-state.json"

KNOWN_SKIN_LABELS = {
    "liuying-kawaii": "流萤 · 软萌版 (Kawaii)",
    "liuying-image2": "流萤 · 经典版 (Image2)",
}

BUILTIN_SKIN_ID = "builtin-orb"


def discover_skins(assets_dir: Path = ASSETS_DIR) -> dict[str, str]:
    """Auto-discovers any skin folder in assets/ containing spritesheet.webp or spritesheet.png."""
    found: dict[str, str] = {}
    if assets_dir.exists():
        for entry in sorted(assets_dir.iterdir(), key=lambda p: p.name.lower()):
            if not entry.is_dir():
                continue
            if (entry / "spritesheet.webp").exists() or (entry / "spritesheet.png").exists():
                found[entry.name] = KNOWN_SKIN_LABELS.get(entry.name, entry.name)
    if not found:
        found[BUILTIN_SKIN_ID] = "内置占位精灵（可在 assets/ 放入自定义精灵图）"
    return found


SKINS = discover_skins()

DEFAULT_CONFIG: dict[str, Any] = {
    "skin": next(iter(SKINS.keys())),
    "scale": 0.75,
    "anim_speed": 0.65,
    "poll_interval_sec": 180,
    "warn_threshold": 0.20,
    "quota_display_mode": "active_5h",
    "wander_enabled": True,
    "always_on_top": True,
    "show_mini_bar": True,
    "agy_path": "",
    "statusline_file": str(DEFAULT_STATUSLINE_FILE),
    "window_pos": None,
}


def load_config() -> dict[str, Any]:
    skins = discover_skins()
    cfg = dict(DEFAULT_CONFIG)
    if CONFIG_PATH.exists():
        try:
            data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                cfg.update(data)
        except Exception:
            pass
    if cfg.get("skin") not in skins:
        cfg["skin"] = next(iter(skins.keys()))
    return cfg


def save_config(cfg: dict[str, Any]) -> None:
    try:
        CONFIG_PATH.write_text(
            json.dumps(cfg, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except Exception:
        pass
