from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional

from PIL import Image, ImageDraw
from PySide6.QtGui import QImage, QPixmap

CELL_W = 192
CELL_H = 208
COLS = 8
ROWS = 9


@dataclass(frozen=True)
class ActionSpec:
    row: int
    frames: int
    delays_ms: tuple[int, ...]


ACTIONS: Dict[str, ActionSpec] = {
    "idle": ActionSpec(0, 6, (280, 110, 110, 140, 140, 320)),
    "running-right": ActionSpec(1, 8, (120, 120, 120, 120, 120, 120, 120, 220)),
    "running-left": ActionSpec(2, 8, (120, 120, 120, 120, 120, 120, 120, 220)),
    "waving": ActionSpec(3, 4, (140, 140, 140, 280)),
    "jumping": ActionSpec(4, 5, (140, 140, 140, 140, 280)),
    "failed": ActionSpec(5, 8, (140, 140, 140, 140, 140, 140, 140, 240)),
    "waiting": ActionSpec(6, 6, (150, 150, 150, 150, 150, 260)),
    "running": ActionSpec(7, 6, (120, 120, 120, 120, 120, 220)),
    "review": ActionSpec(8, 6, (150, 150, 150, 150, 150, 280)),
}


def _pil_to_pixmap(img: Image.Image) -> QPixmap:
    raw = img.tobytes("raw", "RGBA")
    qimg = QImage(raw, img.width, img.height, img.width * 4, QImage.Format.Format_RGBA8888)
    return QPixmap.fromImage(qimg.copy())


def _generate_placeholder_frames(target_w: int, target_h: int) -> dict[str, List[QPixmap]]:
    """Generates a lightweight glowing orb mascot when no custom spritesheet is present."""
    palette = {
        "idle": (95, 227, 192),
        "running": (56, 189, 248),
        "running-right": (56, 189, 248),
        "running-left": (56, 189, 248),
        "waving": (125, 211, 252),
        "jumping": (251, 191, 36),
        "review": (147, 162, 255),
        "waiting": (148, 163, 184),
        "failed": (248, 113, 113),
    }
    frames_by_action: dict[str, List[QPixmap]] = {}
    for action_name, spec in ACTIONS.items():
        r, g, b = palette.get(action_name, (95, 227, 192))
        frames: List[QPixmap] = []
        for col in range(spec.frames):
            img = Image.new("RGBA", (CELL_W, CELL_H), (0, 0, 0, 0))
            draw = ImageDraw.Draw(img)
            phase = (col / max(1, spec.frames)) * 2.0 * math.pi
            bob = round(math.sin(phase) * (10 if action_name == "jumping" else 4))
            cx = CELL_W // 2
            cy = CELL_H // 2 + 12 + bob

            # Soft outer glow
            draw.ellipse((cx - 56, cy - 56, cx + 56, cy + 56), fill=(r, g, b, 42))
            draw.ellipse((cx - 44, cy - 44, cx + 44, cy + 44), fill=(r, g, b, 95))
            # Core body
            draw.ellipse(
                (cx - 34, cy - 34, cx + 34, cy + 34),
                fill=(24, 31, 48, 235),
                outline=(r, g, b, 240),
                width=4,
            )
            # Eyes
            eye_dx = 6 if action_name == "running-right" else (-6 if action_name == "running-left" else 0)
            if action_name == "failed":
                draw.line((cx - 16, cy - 6, cx - 6, cy + 4), fill=(r, g, b, 255), width=3)
                draw.line((cx - 6, cy - 6, cx - 16, cy + 4), fill=(r, g, b, 255), width=3)
                draw.line((cx + 6, cy - 6, cx + 16, cy + 4), fill=(r, g, b, 255), width=3)
                draw.line((cx + 16, cy - 6, cx + 6, cy + 4), fill=(r, g, b, 255), width=3)
            else:
                draw.ellipse((cx - 14 + eye_dx, cy - 6, cx - 6 + eye_dx, cy + 4), fill=(248, 250, 252, 255))
                draw.ellipse((cx + 6 + eye_dx, cy - 6, cx + 14 + eye_dx, cy + 4), fill=(248, 250, 252, 255))

            if target_w != CELL_W or target_h != CELL_H:
                img = img.resize((target_w, target_h), Image.Resampling.LANCZOS)
            frames.append(_pil_to_pixmap(img))
        frames_by_action[action_name] = frames
    return frames_by_action


class SpriteSheetLoader:
    """Loads 8x9 192x208 WebP/PNG spritesheets into scaled QPixmap frames, with built-in fallback."""

    def __init__(self, assets_dir: Path) -> None:
        self.assets_dir = assets_dir
        self._cache: dict[tuple[str, float], dict[str, List[QPixmap]]] = {}

    def _find_sheet(self, skin: str) -> Optional[Path]:
        skin_dir = self.assets_dir / skin
        for name in ("spritesheet.webp", "spritesheet.png"):
            p = skin_dir / name
            if p.exists():
                return p
        return None

    def get_frames(self, skin: str, scale: float) -> dict[str, List[QPixmap]]:
        key = (skin, round(scale, 2))
        if key in self._cache:
            return self._cache[key]

        target_w = max(1, round(CELL_W * scale))
        target_h = max(1, round(CELL_H * scale))
        sheet_path = self._find_sheet(skin)
        if sheet_path is None:
            frames_by_action = _generate_placeholder_frames(target_w, target_h)
            self._cache[key] = frames_by_action
            return frames_by_action

        sheet = Image.open(sheet_path).convert("RGBA")
        frames_by_action: dict[str, List[QPixmap]] = {}
        for action_name, spec in ACTIONS.items():
            frames: List[QPixmap] = []
            for col in range(spec.frames):
                left = col * CELL_W
                top = spec.row * CELL_H
                cell = sheet.crop((left, top, left + CELL_W, top + CELL_H))
                if target_w != CELL_W or target_h != CELL_H:
                    cell = cell.resize((target_w, target_h), Image.Resampling.LANCZOS)
                frames.append(_pil_to_pixmap(cell))
            frames_by_action[action_name] = frames

        self._cache[key] = frames_by_action
        return frames_by_action
