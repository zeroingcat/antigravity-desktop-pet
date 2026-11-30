from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from PySide6.QtCore import QObject, QTimer, Signal


TOOL_LABEL: Dict[str, str] = {
    "run_command": "在跑命令",
    "read_file": "在看文件",
    "edit_file": "在改代码",
    "write_file": "在写文件",
    "search_web": "在查资料",
    "invoke_subagent": "派了分身干活",
    "send_message": "在和分身沟通",
    "ask_question": "在等你回话",
    "update_steps": "在更新进度",
    "update_focus": "在推进任务",
    "run_workflow": "在跑工作流",
    "manage_task": "在查后台任务",
    "manage_subagents": "在看分身状态",
    "search_marketplace": "在查插件库",
    "schedule": "在设定时任务",
    "grep_search": "在翻代码",
    "find_by_name": "在找文件",
    "list_dir": "在看目录",
}

META_TOOLS = {"update_focus", "update_steps"}

_USER_REQ_RE = re.compile(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", re.DOTALL)
_MODEL_CHANGE_RE = re.compile(
    r"Model Selection`?\s+from\s+.*?\s+to\s+([^.\n<]+)",
    re.IGNORECASE,
)
_AT_REF_RE = re.compile(r"@\[([^\]]+)\]")


def tool_label(name: Optional[str]) -> str:
    if not name:
        return "在忙"
    if name in TOOL_LABEL:
        return TOOL_LABEL[name]
    low = name.lower()
    if low.startswith("mcp__") or low.startswith("mcp_"):
        return "在调外部服务"
    if "browser" in low:
        return "在看网页"
    if "search" in low or "grep" in low or "find" in low:
        return "在找代码"
    if "read" in low or "view" in low:
        return "在看文件"
    if "write" in low or "edit" in low:
        return "在改代码"
    return "在忙"


def model_to_quota_group(model: str) -> Optional[str]:
    """Maps a model identifier or display name to its Antigravity quota group key."""
    low = (model or "").strip().lower()
    if not low:
        return None
    if any(k in low for k in ("claude", "sonnet", "opus", "haiku", "gpt", "openai", "3p")):
        return "claude_gpt"
    if any(
        k in low
        for k in ("gemini", "neon", "carbon", "argon", "hydrogen", "flash", "orchestrator")
    ):
        return "gemini"
    return None


def pretty_model_name(raw: str) -> str:
    s = (raw or "").strip()
    if not s:
        return ""
    if " " in s and any(c.isupper() for c in s):
        return s
    parts = re.split(r"[-_]+", s)
    out: list[str] = []
    for p in parts:
        low = p.lower()
        if low in ("medium", "low", "high", "thinking"):
            continue
        if low == "gpt":
            out.append("GPT")
        elif low == "oss":
            out.append("OSS")
        elif low == "pro":
            out.append("Pro")
        elif low == "flash":
            out.append("Flash")
        else:
            out.append(p.capitalize() if p.isascii() else p)
    return " ".join(out) if out else s


def _unwrap_arg(val: Any) -> Any:
    """Transcript tool_calls args are often JSON-encoded strings; unwrap safely."""
    if isinstance(val, str):
        s = val.strip()
        if (s.startswith('"') and s.endswith('"')) or (
            s.startswith("{") and s.endswith("}")
        ) or (s.startswith("[") and s.endswith("]")):
            try:
                return json.loads(s)
            except Exception:
                return val
    return val


def _parse_iso_ts(val: Any) -> float:
    if isinstance(val, (int, float)) and val > 0:
        return float(val) / 1000.0 if val > 1e12 else float(val)
    if isinstance(val, str) and val.strip():
        try:
            dt = datetime.fromisoformat(val.strip().replace("Z", "+00:00"))
            return dt.timestamp()
        except Exception:
            return 0.0
    return 0.0


def _extract_title_from_user_input(content: str) -> str:
    m = _USER_REQ_RE.search(content)
    text = m.group(1) if m else content

    def _short_ref(match: re.Match[str]) -> str:
        raw_path = match.group(1).strip()
        parts = re.split(r"[\\/]", raw_path)
        parts = [p for p in parts if p]
        return parts[-1] if parts else raw_path

    text = _AT_REF_RE.sub(_short_ref, text)
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > 48:
        return text[:47] + "…"
    return text


def format_relative_time(ts: float, now: Optional[float] = None) -> str:
    if not ts or ts <= 0:
        return "暂无活动"
    now_ts = time.time() if now is None else now
    sec = max(0, int(now_ts - ts))
    if sec < 10:
        return "刚刚"
    if sec < 60:
        return f"{sec} 秒前"
    if sec < 3600:
        return f"{sec // 60} 分钟前"
    if sec < 86400:
        return f"{sec // 3600} 小时前"
    return f"{sec // 86400} 天前"


def format_tokens(count: int) -> str:
    if count <= 0:
        return ""
    if count >= 10000:
        return f"{round(count / 1000)}k"
    if count >= 1000:
        return f"{count / 1000:.1f}k"
    return str(count)


@dataclass
class StepItem:
    title: str
    status: str  # "pending" | "in_progress" | "done" | "skipped" | "failed"


@dataclass
class SessionSnapshot:
    ok: bool = False
    conversation_id: str = ""
    title: str = "未检测到活跃对话"
    model_raw: str = ""
    model_display: str = ""
    quota_group: Optional[str] = None  # "gemini" | "claude_gpt" | None
    status_code: str = "idle"
    status_label: str = "空闲"
    status_tone: str = "muted"
    focus: str = ""
    last_tool: str = ""
    last_tool_summary: str = ""
    tool_calls: int = 0
    context_tokens: int = 0
    steps: List[StepItem] = field(default_factory=list)
    last_event_at: float = 0.0
    updated_at: float = field(default_factory=time.time)

    @property
    def steps_total(self) -> int:
        return len(self.steps)

    @property
    def steps_done(self) -> int:
        return sum(1 for s in self.steps if s.status in ("done", "skipped"))

    @property
    def steps_doing(self) -> int:
        return sum(1 for s in self.steps if s.status == "in_progress")

    @property
    def current_step_title(self) -> str:
        for s in self.steps:
            if s.status == "in_progress":
                return s.title
        return ""


@dataclass
class _TranscriptCursor:
    offset: int = 0
    carry: str = ""
    title: str = ""
    model_raw: str = ""
    last_type: str = ""
    last_tool: str = ""
    last_tool_summary: str = ""
    focus: str = ""
    tool_calls: int = 0
    context_tokens: int = 0
    steps: List[StepItem] = field(default_factory=list)
    last_event_at: float = 0.0


def _apply_transcript_event(st: _TranscriptCursor, obj: dict[str, Any]) -> None:
    ts = _parse_iso_ts(obj.get("created_at") or obj.get("timestamp"))
    if ts > st.last_event_at:
        st.last_event_at = ts

    ev_type = str(obj.get("type") or "").upper()
    if ev_type == "USER_INPUT":
        content = str(obj.get("content") or "")
        if not st.title and content:
            extracted = _extract_title_from_user_input(content)
            if extracted:
                st.title = extracted
        m_chg = _MODEL_CHANGE_RE.search(content)
        if m_chg:
            st.model_raw = m_chg.group(1).strip()
        st.last_type = "user"
        st.last_tool = ""
        st.last_tool_summary = ""
        return

    if ev_type == "PLANNER_RESPONSE":
        model = obj.get("model")
        if isinstance(model, str) and model.strip():
            st.model_raw = model.strip()

        in_tok = obj.get("input_tokens") or 0
        cache_tok = obj.get("cache_read_tokens") or 0
        if isinstance(in_tok, (int, float)) and isinstance(cache_tok, (int, float)):
            total_ctx = int(in_tok) + int(cache_tok)
            if total_ctx > 0:
                st.context_tokens = total_ctx

        calls = obj.get("tool_calls")
        if isinstance(calls, list) and calls:
            st.last_type = "tool_call"
            non_meta_tool = ""
            non_meta_summary = ""
            for call in calls:
                if not isinstance(call, dict):
                    continue
                cname = str(call.get("name") or "")
                cargs = call.get("args") if isinstance(call.get("args"), dict) else {}
                if cname == "update_focus":
                    focus_val = _unwrap_arg(cargs.get("focus"))
                    if isinstance(focus_val, str) and focus_val.strip():
                        st.focus = focus_val.strip()
                elif cname == "update_steps":
                    steps_val = _unwrap_arg(cargs.get("steps"))
                    if isinstance(steps_val, list):
                        parsed_steps: List[StepItem] = []
                        for item in steps_val:
                            if isinstance(item, dict) and item.get("title"):
                                parsed_steps.append(
                                    StepItem(
                                        title=str(item.get("title")),
                                        status=str(item.get("status") or "pending"),
                                    )
                                )
                        st.steps = parsed_steps
                else:
                    st.tool_calls += 1
                    non_meta_tool = cname
                    summary_val = _unwrap_arg(cargs.get("toolSummary"))
                    if isinstance(summary_val, str) and summary_val.strip():
                        non_meta_summary = summary_val.strip()

            if non_meta_tool:
                st.last_tool = non_meta_tool
                st.last_tool_summary = non_meta_summary
            elif calls:
                last_c = calls[-1]
                if isinstance(last_c, dict):
                    st.last_tool = str(last_c.get("name") or "")
                    st.last_tool_summary = ""
        else:
            st.last_type = "reply"
            st.last_tool = ""
            st.last_tool_summary = ""
        return

    if ev_type == "GENERIC":
        st.last_type = "tool_result"


def _derive_status(st: _TranscriptCursor, file_mtime: float, now: float) -> tuple[str, str, str]:
    last_ts = max(st.last_event_at, file_mtime)
    fresh = max(0.0, now - last_ts)

    if st.last_type == "tool_call":
        if st.last_tool == "ask_question" and fresh < 600:
            return "waiting", "等你回话", "idle"
        if fresh < 180:
            return "running", tool_label(st.last_tool), "busy"
        return "idle", "空闲", "idle"

    if st.last_type == "user":
        if fresh < 120:
            return "thinking", "刚接到指令", "thinking"
        return "idle", "空闲", "idle"

    if st.last_type == "tool_result":
        if fresh < 45:
            return "thinking", "在想下一步", "thinking"
        if fresh < 180:
            return "waiting", "等待中", "idle"
        return "idle", "空闲", "idle"

    if st.last_type == "reply":
        if fresh < 600:
            return "completed", "做完了", "done"
        return "idle", "空闲", "idle"

    return "idle", "空闲", "idle"


class AntigravitySessionMonitor(QObject):
    """Read-only incremental monitor for the active Antigravity conversation."""

    session_updated = Signal(object)

    def __init__(
        self,
        brain_dir: Optional[Path] = None,
        poll_ms: int = 1500,
        parent: Optional[QObject] = None,
    ) -> None:
        super().__init__(parent)
        self.brain_dir = brain_dir or (Path.home() / ".gemini" / "antigravity" / "brain")
        self._cursors: Dict[str, _TranscriptCursor] = {}
        self.latest: SessionSnapshot = SessionSnapshot()
        self._last_sig: tuple = ()

        self._timer = QTimer(self)
        self._timer.setInterval(max(500, poll_ms))
        self._timer.timeout.connect(self.poll_now)

    def start(self) -> None:
        self.poll_now()
        self._timer.start()

    def stop(self) -> None:
        self._timer.stop()

    def _find_latest_transcript(self) -> Optional[tuple[str, Path, float]]:
        if not self.brain_dir.exists():
            return None
        best: Optional[tuple[str, Path, float]] = None
        try:
            for entry in self.brain_dir.iterdir():
                if not entry.is_dir():
                    continue
                t_path = entry / ".system_generated" / "logs" / "transcript.jsonl"
                try:
                    st = t_path.stat()
                except OSError:
                    continue
                if st.st_size <= 0:
                    continue
                if best is None or st.st_mtime > best[2]:
                    best = (entry.name, t_path, st.st_mtime)
        except OSError:
            return None
        return best

    def _read_increment(self, path: Path) -> _TranscriptCursor:
        key = str(path)
        cur = self._cursors.get(key)
        if cur is None:
            cur = _TranscriptCursor()
            self._cursors[key] = cur

        try:
            size = path.stat().st_size
        except OSError:
            return cur

        if size < cur.offset:
            cur = _TranscriptCursor()
            self._cursors[key] = cur

        if size == cur.offset:
            return cur

        try:
            with path.open("rb") as f:
                f.seek(cur.offset)
                chunk = f.read(size - cur.offset)
            cur.offset += len(chunk)
        except OSError:
            return cur

        text = cur.carry + chunk.decode("utf-8", errors="replace")
        lines = text.split("\n")
        cur.carry = lines.pop() if lines else ""
        for line in lines:
            s = line.strip()
            if not s:
                continue
            try:
                obj = json.loads(s)
            except Exception:
                continue
            if isinstance(obj, dict):
                _apply_transcript_event(cur, obj)
        return cur

    def poll_now(self) -> SessionSnapshot:
        now = time.time()
        found = self._find_latest_transcript()
        if not found:
            snap = SessionSnapshot(ok=False, updated_at=now)
        else:
            conv_id, t_path, mtime = found
            cur = self._read_increment(t_path)
            code, label, tone = _derive_status(cur, mtime, now)
            snap = SessionSnapshot(
                ok=True,
                conversation_id=conv_id,
                title=cur.title or f"对话 {conv_id[:8]}",
                model_raw=cur.model_raw,
                model_display=pretty_model_name(cur.model_raw),
                quota_group=model_to_quota_group(cur.model_raw),
                status_code=code,
                status_label=label,
                status_tone=tone,
                focus=cur.focus,
                last_tool=cur.last_tool,
                last_tool_summary=cur.last_tool_summary,
                tool_calls=cur.tool_calls,
                context_tokens=cur.context_tokens,
                steps=list(cur.steps),
                last_event_at=max(cur.last_event_at, mtime),
                updated_at=now,
            )

        sig = (
            snap.ok,
            snap.conversation_id,
            snap.title,
            snap.model_raw,
            snap.status_code,
            snap.status_label,
            snap.focus,
            snap.last_tool,
            snap.tool_calls,
            snap.context_tokens,
            snap.steps_done,
            snap.steps_doing,
            snap.steps_total,
            int(snap.last_event_at),
        )
        self.latest = snap
        if sig != self._last_sig:
            self._last_sig = sig
            self.session_updated.emit(snap)
        return snap
