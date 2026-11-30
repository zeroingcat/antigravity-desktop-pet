r"""
Antigravity CLI (/statusline) bridge script for the Antigravity Desktop Pet.

Configure inside `agy` CLI:
    /statusline python <path-to-repo>\statusline_bridge.py

It reads the JSON state payload piped by `agy` on stdin, saves it atomically to
~/.gemini/antigravity-cli/pet-state.json for the desktop pet to consume in real time,
and prints a concise status line back to stdout for the CLI.
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

STATE_PATH = Path.home() / ".gemini" / "antigravity-cli" / "pet-state.json"


def _format_status(payload: dict) -> str:
    parts: list[str] = []
    state = payload.get("agent_state")
    if state:
        parts.append(f"[{state}]")

    quota = payload.get("quota")
    if isinstance(quota, dict) and quota:
        lowest = None
        for bucket_id, info in quota.items():
            if not isinstance(info, dict):
                continue
            frac = info.get("remaining_fraction")
            if isinstance(frac, (int, float)):
                if lowest is None or frac < lowest[1]:
                    lowest = (bucket_id, float(frac))
        if lowest is not None:
            pct = max(0, min(100, round(lowest[1] * 100)))
            parts.append(f"Quota {pct}%")

    vcs = payload.get("vcs")
    if isinstance(vcs, dict) and vcs.get("branch"):
        parts.append(f"git:{vcs['branch']}")

    return " · ".join(parts) if parts else "Desktop Pet Connected"


def main() -> None:
    raw = sys.stdin.read().strip()
    if not raw:
        return
    try:
        payload = json.loads(raw)
    except Exception:
        return

    if isinstance(payload, dict):
        envelope = {
            "updated_at": time.time(),
            "payload": payload,
        }
        try:
            STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
            tmp = STATE_PATH.with_suffix(".tmp")
            tmp.write_text(json.dumps(envelope, ensure_ascii=False), encoding="utf-8")
            tmp.replace(STATE_PATH)
        except Exception:
            pass
        sys.stdout.write(_format_status(payload))


if __name__ == "__main__":
    main()
