from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, List, Optional

from PySide6.QtCore import QObject, QThread, QTimer, Signal


@dataclass
class QuotaBucket:
    name: str
    remaining_fraction: float  # 0.0 ~ 1.0
    reset_text: str = ""
    disabled: bool = False
    bucket_id: str = ""
    group: str = ""  # "gemini" | "claude_gpt" | ""
    window: str = ""  # "5h" | "weekly" | ""

    @property
    def short_label(self) -> str:
        if self.group == "gemini":
            g = "Gemini"
        elif self.group == "claude_gpt":
            g = "Claude/GPT"
        else:
            g = self.name.split("·")[0].strip()
        if self.window == "5h":
            return f"{g} 5h"
        if self.window == "weekly":
            return f"{g} 周"
        return g


@dataclass
class QuotaSnapshot:
    source: str  # "statusline" | "cli" | "demo" | "unavailable"
    buckets: List[QuotaBucket] = field(default_factory=list)
    agent_state: str = "idle"
    updated_at: float = field(default_factory=time.time)
    error_message: str = ""

    @property
    def min_fraction(self) -> Optional[float]:
        active = [b.remaining_fraction for b in self.buckets if not b.disabled]
        if not active:
            return None
        return min(active)

    @property
    def avg_fraction(self) -> Optional[float]:
        active = [b.remaining_fraction for b in self.buckets if not b.disabled]
        if not active:
            return None
        return sum(active) / len(active)

    def select_bucket(
        self,
        mode: str = "active_5h",
        active_group: Optional[str] = None,
    ) -> Optional[QuotaBucket]:
        active = [b for b in self.buckets if not b.disabled]
        if not active:
            return None

        if mode.startswith("bucket:"):
            target = mode[len("bucket:") :]
            for b in active:
                if (b.bucket_id and b.bucket_id == target) or b.name == target:
                    return b

        if mode == "min":
            return min(active, key=lambda b: b.remaining_fraction)

        group_buckets = [b for b in active if active_group and b.group == active_group]
        if group_buckets:
            if mode == "active_5h":
                for b in group_buckets:
                    if b.window == "5h":
                        return b
            elif mode == "active_weekly":
                for b in group_buckets:
                    if b.window == "weekly":
                        return b
            return min(group_buckets, key=lambda b: b.remaining_fraction)

        if mode in ("active_5h", "active_weekly"):
            target_win = "5h" if mode == "active_5h" else "weekly"
            win_buckets = [b for b in active if b.window == target_win]
            used_win = [b for b in win_buckets if b.remaining_fraction < 0.999]
            if used_win:
                return min(used_win, key=lambda b: b.remaining_fraction)
            if win_buckets:
                return win_buckets[0]

        return min(active, key=lambda b: b.remaining_fraction)


def _format_reset(reset_time: Any = None, reset_in_seconds: Any = None) -> str:
    if isinstance(reset_in_seconds, (int, float)) and reset_in_seconds >= 0:
        secs = int(reset_in_seconds)
        if secs < 60:
            return f"{secs}秒后重置"
        mins = secs // 60
        if mins < 60:
            return f"{mins}分钟后重置"
        hours = mins // 60
        rem_mins = mins % 60
        if hours < 24:
            return f"{hours}小时{rem_mins}分后重置" if rem_mins else f"{hours}小时后重置"
        days = hours // 24
        rem_hours = hours % 24
        return f"{days}天{rem_hours}小时后重置" if rem_hours else f"{days}天后重置"

    if isinstance(reset_time, str) and reset_time.strip():
        s = reset_time.strip()
        if s.startswith("1970-01-01"):
            return "满额未消耗"
        try:
            dt = datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone()
            if dt.year <= 1970:
                return "满额未消耗"
            now = datetime.now().astimezone()
            delta = int((dt - now).total_seconds())
            if delta > 0:
                return _format_reset(reset_in_seconds=delta)
            return dt.strftime("%m-%d %H:%M")
        except Exception:
            return s
    return ""


def _normalize_group(group_name: str = "", raw_name: str = "", bucket_id: str = "") -> str:
    combined = f"{group_name} {raw_name} {bucket_id}".lower()
    if any(k in combined for k in ("claude", "gpt", "3p", "sonnet", "opus", "haiku")):
        return "claude_gpt"
    if any(k in combined for k in ("gemini", "neon", "hydrogen", "carbon", "argon", "flash")):
        return "gemini"
    return ""


def _normalize_window(window: str = "", raw_name: str = "", bucket_id: str = "") -> str:
    combined = f"{window} {raw_name} {bucket_id}".lower()
    if "5h" in combined or "five hour" in combined:
        return "5h"
    if "weekly" in combined or "week" in combined:
        return "weekly"
    return ""


def _pretty_group_bucket_name(group_name: str, window: str, raw_name: str) -> str:
    g_low = group_name.lower()
    if "gemini" in g_low:
        g_short = "Gemini"
    elif "claude" in g_low or "gpt" in g_low:
        g_short = "Claude / GPT"
    else:
        g_short = group_name.strip()

    w_low = (window or "").lower()
    if w_low == "5h" or "five hour" in raw_name.lower():
        w_label = "5小时额度"
    elif w_low == "weekly" or "weekly" in raw_name.lower():
        w_label = "每周额度"
    else:
        w_label = raw_name.strip() or w_low
    return f"{g_short} · {w_label}" if g_short else w_label


def _pretty_bucket_name(raw: str) -> str:
    cleaned = raw.replace("_", " ").replace("-", " ").strip()
    mapping = {
        "gemini": "Gemini",
        "gemini pro": "Gemini Pro / Neon",
        "gemini flash": "Gemini Flash / Hydrogen",
        "claude": "Claude",
        "weekly": "每周总额度",
        "5h": "5小时滚动额度",
    }
    low = cleaned.lower()
    for k, v in mapping.items():
        if low == k:
            return v
    return cleaned.title() if cleaned.isascii() else cleaned


def _extract_fraction(item: dict[str, Any]) -> Optional[float]:
    for key in ("remaining_fraction", "remainingFraction", "fraction", "remaining_ratio"):
        val = item.get(key)
        if isinstance(val, (int, float)):
            return max(0.0, min(1.0, float(val)))

    for key in ("remaining_percent", "remainingPercent", "percent", "percentage"):
        val = item.get(key)
        if isinstance(val, (int, float)):
            v = float(val)
            return max(0.0, min(1.0, v / 100.0 if v > 1.0 else v))

    rem = item.get("remaining_amount", item.get("remaining"))
    tot = item.get("total_amount", item.get("limit", item.get("total")))
    if isinstance(rem, (int, float)) and isinstance(tot, (int, float)) and tot > 0:
        return max(0.0, min(1.0, float(rem) / float(tot)))
    return None


def parse_quota_payload(data: Any) -> tuple[List[QuotaBucket], str]:
    """Parses quota buckets and optional agent_state from agy JSON payloads."""
    buckets: List[QuotaBucket] = []
    agent_state = "idle"

    if not isinstance(data, dict):
        return buckets, agent_state

    if isinstance(data.get("agent_state"), str):
        agent_state = data["agent_state"]

    cmd_obj = data.get("command")
    if isinstance(cmd_obj, dict):
        cmd_data = cmd_obj.get("data")
        if isinstance(cmd_data, dict) and isinstance(cmd_data.get("groups"), list):
            for grp in cmd_data["groups"]:
                if not isinstance(grp, dict):
                    continue
                g_name = str(grp.get("name") or "")
                g_buckets = grp.get("buckets")
                if not isinstance(g_buckets, list):
                    continue
                for item in g_buckets:
                    if not isinstance(item, dict):
                        continue
                    frac = _extract_fraction(item)
                    if frac is None:
                        continue
                    reset_text = _format_reset(
                        item.get("reset_time", item.get("resetTime", item.get("resets_at"))),
                        item.get("reset_in_seconds", item.get("resetInSeconds")),
                    )
                    raw_id = str(item.get("id") or "")
                    raw_win = str(item.get("window") or "")
                    raw_nm = str(item.get("name") or raw_id)
                    label = _pretty_group_bucket_name(g_name, raw_win, raw_nm)
                    buckets.append(
                        QuotaBucket(
                            name=label,
                            remaining_fraction=frac,
                            reset_text=reset_text,
                            disabled=bool(item.get("disabled", False)),
                            bucket_id=raw_id or label,
                            group=_normalize_group(g_name, raw_nm, raw_id),
                            window=_normalize_window(raw_win, raw_nm, raw_id),
                        )
                    )
            if buckets:
                return buckets, agent_state

    quota_obj = data.get("quota") or data.get("quotas") or data.get("pools")
    if isinstance(quota_obj, dict):
        if isinstance(quota_obj.get("buckets"), list):
            quota_obj = quota_obj["buckets"]
        elif isinstance(quota_obj.get("models"), list):
            quota_obj = quota_obj["models"]
        else:
            for k, v in quota_obj.items():
                if not isinstance(v, dict):
                    continue
                frac = _extract_fraction(v)
                if frac is None:
                    continue
                reset_text = _format_reset(
                    v.get("reset_time", v.get("resetTime", v.get("resets_at"))),
                    v.get("reset_in_seconds", v.get("resetInSeconds")),
                )
                raw_nm = str(v.get("label") or v.get("name") or k)
                buckets.append(
                    QuotaBucket(
                        name=_pretty_bucket_name(raw_nm),
                        remaining_fraction=frac,
                        reset_text=reset_text,
                        disabled=bool(v.get("disabled", False)),
                        bucket_id=str(k),
                        group=_normalize_group("", raw_nm, str(k)),
                        window=_normalize_window(str(v.get("window") or ""), raw_nm, str(k)),
                    )
                )

    if isinstance(quota_obj, list):
        for idx, item in enumerate(quota_obj):
            if not isinstance(item, dict):
                continue
            frac = _extract_fraction(item)
            if frac is None:
                continue
            raw_id = str(item.get("id") or "")
            name = str(item.get("label") or item.get("name") or raw_id or f"模型池 {idx + 1}")
            reset_text = _format_reset(
                item.get("reset_time", item.get("resetTime", item.get("resets_at"))),
                item.get("reset_in_seconds", item.get("resetInSeconds")),
            )
            buckets.append(
                QuotaBucket(
                    name=_pretty_bucket_name(name),
                    remaining_fraction=frac,
                    reset_text=reset_text,
                    disabled=bool(item.get("disabled", False)),
                    bucket_id=raw_id or name,
                    group=_normalize_group("", name, raw_id),
                    window=_normalize_window(str(item.get("window") or ""), name, raw_id),
                )
            )

    if not buckets:
        for list_key in ("buckets", "models", "pools", "model_quotas"):
            items = data.get(list_key)
            if isinstance(items, list):
                for idx, item in enumerate(items):
                    if not isinstance(item, dict):
                        continue
                    frac = _extract_fraction(item)
                    if frac is None:
                        continue
                    raw_id = str(item.get("id") or "")
                    name = str(item.get("label") or item.get("name") or raw_id or f"模型池 {idx + 1}")
                    reset_text = _format_reset(
                        item.get("reset_time", item.get("resetTime", item.get("resets_at"))),
                        item.get("reset_in_seconds", item.get("resetInSeconds")),
                    )
                    buckets.append(
                        QuotaBucket(
                            name=_pretty_bucket_name(name),
                            remaining_fraction=frac,
                            reset_text=reset_text,
                            disabled=bool(item.get("disabled", False)),
                            bucket_id=raw_id or name,
                            group=_normalize_group("", name, raw_id),
                            window=_normalize_window(str(item.get("window") or ""), name, raw_id),
                        )
                    )
                if buckets:
                    break

    return buckets, agent_state


def find_agy_binary(custom_path: str = "") -> Optional[str]:
    if custom_path and Path(custom_path).exists():
        return custom_path
    found = shutil.which("agy")
    if found:
        return found

    home = Path.home()
    candidates = [
        home / "AppData" / "Local" / "agy" / "bin" / "agy.exe",
        home / ".local" / "bin" / "agy.exe",
        home / ".local" / "bin" / "agy.cmd",
        home / "AppData" / "Local" / "Programs" / "antigravity" / "agy.exe",
        home / "AppData" / "Local" / "Antigravity" / "agy.exe",
        home / "AppData" / "Roaming" / "npm" / "agy.cmd",
    ]
    for c in candidates:
        if c.exists():
            return str(c)
    return None


class _CliPollWorker(QThread):
    finished_snapshot = Signal(object)

    def __init__(self, agy_bin: str) -> None:
        super().__init__()
        self.agy_bin = agy_bin

    def run(self) -> None:
        creationflags = 0x08000000 if os.name == "nt" else 0
        try:
            proc = subprocess.run(
                [self.agy_bin, "-p", "/usage", "--output-format", "json"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
                creationflags=creationflags,
            )
            stdout = (proc.stdout or "").strip()
            if proc.returncode != 0 or not stdout:
                err = (proc.stderr or stdout or f"退出码 {proc.returncode}").strip()
                self.finished_snapshot.emit(
                    QuotaSnapshot(
                        source="unavailable",
                        error_message=f"查询失败：{err[:160]}",
                    )
                )
                return

            start_idx = min(
                [i for i in (stdout.find("{"), stdout.find("[")) if i != -1],
                default=-1,
            )
            parsed = json.loads(stdout[start_idx:] if start_idx >= 0 else stdout)
            buckets, agent_state = parse_quota_payload(parsed)
            if not buckets:
                self.finished_snapshot.emit(
                    QuotaSnapshot(
                        source="unavailable",
                        error_message="已连接 agy，但未解析到配额字段（请确认已登录账号）。",
                    )
                )
                return

            self.finished_snapshot.emit(
                QuotaSnapshot(
                    source="cli",
                    buckets=buckets,
                    agent_state=agent_state,
                    updated_at=time.time(),
                )
            )
        except subprocess.TimeoutExpired:
            self.finished_snapshot.emit(
                QuotaSnapshot(source="unavailable", error_message="调用 agy /usage 超时。")
            )
        except Exception as exc:
            self.finished_snapshot.emit(
                QuotaSnapshot(source="unavailable", error_message=f"查询异常：{exc}")
            )


class QuotaMonitor(QObject):
    snapshot_updated = Signal(object)

    def __init__(self, cfg: dict[str, Any], parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self.cfg = cfg
        self.demo_mode: Optional[str] = None
        self.latest: QuotaSnapshot = QuotaSnapshot(source="unavailable", error_message="正在初始化...")
        self._worker: Optional[_CliPollWorker] = None
        self._last_statusline_mtime: float = 0.0

        self._file_timer = QTimer(self)
        self._file_timer.setInterval(2000)
        self._file_timer.timeout.connect(self._check_statusline_file)

        self._poll_timer = QTimer(self)
        self._poll_timer.timeout.connect(self.refresh_now)

    def start(self) -> None:
        self._file_timer.start()
        self.set_poll_interval(int(self.cfg.get("poll_interval_sec", 180)))
        self.refresh_now()

    def set_poll_interval(self, seconds: int) -> None:
        self.cfg["poll_interval_sec"] = max(30, seconds)
        self._poll_timer.setInterval(self.cfg["poll_interval_sec"] * 1000)
        if not self._poll_timer.isActive():
            self._poll_timer.start()

    def set_demo_preset(self, preset: Optional[str]) -> None:
        self.demo_mode = preset
        if preset is None:
            self.refresh_now()
            return

        presets = {
            "full": QuotaSnapshot(
                source="demo",
                agent_state="idle",
                buckets=[
                    QuotaBucket("Gemini · 5小时额度", 0.96, "4小时50分后重置", False, "gemini-5h", "gemini", "5h"),
                    QuotaBucket("Gemini · 每周额度", 0.92, "6天12小时后重置", False, "gemini-weekly", "gemini", "weekly"),
                    QuotaBucket("Claude / GPT · 5小时额度", 1.00, "满额未消耗", False, "3p-5h", "claude_gpt", "5h"),
                ],
            ),
            "normal": QuotaSnapshot(
                source="demo",
                agent_state="idle",
                buckets=[
                    QuotaBucket("Gemini · 5小时额度", 0.68, "3小时15分后重置", False, "gemini-5h", "gemini", "5h"),
                    QuotaBucket("Gemini · 每周额度", 0.85, "5天10小时后重置", False, "gemini-weekly", "gemini", "weekly"),
                    QuotaBucket("Claude / GPT · 每周额度", 0.54, "2天4小时后重置", False, "3p-weekly", "claude_gpt", "weekly"),
                ],
            ),
            "low": QuotaSnapshot(
                source="demo",
                agent_state="idle",
                buckets=[
                    QuotaBucket("Gemini · 5小时额度", 0.14, "42分钟后重置", False, "gemini-5h", "gemini", "5h"),
                    QuotaBucket("Gemini · 每周额度", 0.31, "2天4小时后重置", False, "gemini-weekly", "gemini", "weekly"),
                    QuotaBucket("Claude / GPT · 5小时额度", 0.62, "3小时后重置", False, "3p-5h", "claude_gpt", "5h"),
                ],
            ),
            "empty": QuotaSnapshot(
                source="demo",
                agent_state="error",
                buckets=[
                    QuotaBucket("Gemini · 5小时额度", 0.00, "18分钟后重置", False, "gemini-5h", "gemini", "5h"),
                    QuotaBucket("Gemini · 每周额度", 0.05, "2天后重置", False, "gemini-weekly", "gemini", "weekly"),
                ],
            ),
            "working": QuotaSnapshot(
                source="demo",
                agent_state="working",
                buckets=[
                    QuotaBucket("Gemini · 5小时额度", 0.74, "3小时20分后重置", False, "gemini-5h", "gemini", "5h"),
                    QuotaBucket("Gemini · 每周额度", 0.91, "5天10小时后重置", False, "gemini-weekly", "gemini", "weekly"),
                ],
            ),
            "review": QuotaSnapshot(
                source="demo",
                agent_state="reviewing",
                buckets=[
                    QuotaBucket("Gemini · 5小时额度", 0.71, "3小时10分后重置", False, "gemini-5h", "gemini", "5h"),
                    QuotaBucket("Gemini · 每周额度", 0.90, "5天10小时后重置", False, "gemini-weekly", "gemini", "weekly"),
                ],
            ),
        }
        snap = presets.get(preset, presets["normal"])
        snap.updated_at = time.time()
        self._emit(snap)

    def _emit(self, snap: QuotaSnapshot) -> None:
        self.latest = snap
        self.snapshot_updated.emit(snap)

    def _check_statusline_file(self) -> None:
        if self.demo_mode is not None:
            return
        path = Path(self.cfg.get("statusline_file", ""))
        try:
            if not path.exists():
                return
            mtime = path.stat().st_mtime
            if mtime <= self._last_statusline_mtime:
                return
            if time.time() - mtime > 300:
                return
            raw = json.loads(path.read_text(encoding="utf-8"))
            payload = raw.get("payload", raw) if isinstance(raw, dict) else raw
            buckets, agent_state = parse_quota_payload(payload)
            if buckets or agent_state != "idle":
                self._last_statusline_mtime = mtime
                self._emit(
                    QuotaSnapshot(
                        source="statusline",
                        buckets=buckets or self.latest.buckets,
                        agent_state=agent_state,
                        updated_at=raw.get("updated_at", mtime) if isinstance(raw, dict) else mtime,
                    )
                )
        except Exception:
            pass

    def refresh_now(self) -> None:
        if self.demo_mode is not None:
            self.set_demo_preset(self.demo_mode)
            return

        path = Path(self.cfg.get("statusline_file", ""))
        try:
            if path.exists() and time.time() - path.stat().st_mtime < 60:
                self._last_statusline_mtime = 0.0
                self._check_statusline_file()
                return
        except Exception:
            pass

        agy_bin = find_agy_binary(str(self.cfg.get("agy_path", "")))
        if not agy_bin:
            self._emit(
                QuotaSnapshot(
                    source="unavailable",
                    error_message=(
                        "本机未检测到 agy CLI。\n"
                        "安装并登录 Antigravity CLI 后即可自动读取实时额度；\n"
                        "现在可以先开启「演示模式」体验全部动画和提醒效果。"
                    ),
                )
            )
            return

        if self._worker is not None and self._worker.isRunning():
            return

        self._worker = _CliPollWorker(agy_bin)
        self._worker.finished_snapshot.connect(self._emit)
        self._worker.start()
