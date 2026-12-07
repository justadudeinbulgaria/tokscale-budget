#!/usr/bin/env python3
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import budget_core  # noqa: E402

STATE_ICONS = {
    "working": "⏳",
    "tool_use": "⚙",
    "reviewing": "?",
    "error": "!",
    "idle": "✓",
}


def render_title(
    payload: Dict[str, Any],
    data_dir: Optional[Path] = None,
    now: Optional[datetime] = None,
) -> str:
    now_utc = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    resolved_dir = Path(data_dir) if data_dir else budget_core.get_data_dir()

    state = str(payload.get("agent_state") or "idle")
    icon = STATE_ICONS.get(state, "·")

    ws = payload.get("workspace") or {}
    project_dir = str(ws.get("project_dir") or ws.get("current_dir") or payload.get("cwd") or "")
    proj_name = Path(project_dir).name if project_dir else "agy"

    model_obj = payload.get("model") or {}
    model_name = (
        str(model_obj.get("display_name") or model_obj.get("id") or "")
        if isinstance(model_obj, dict)
        else ""
    )
    active_group = budget_core.classify_model_group(model_name) or "gemini"

    buckets = budget_core.normalize_statusline_quota(payload.get("quota") or {})
    five_h = next(
        (b for b in buckets if b.get("model_group") == active_group and b.get("window") == "5h"),
        None,
    )
    if five_h is None:
        five_h = next((b for b in buckets if b.get("window") == "5h"), None)

    parts = [f"{icon} {proj_name}"]

    if five_h is not None:
        snapshots = budget_core.SnapshotStore(resolved_dir).load(limit=200)
        fc = budget_core.forecast_bucket(bucket=five_h, now=now_utc, snapshots=snapshots)
        pct_int = int(fc["remaining_pct"])
        if fc["risk"] == "exhausted":
            parts.append("5h 0% EXHAUSTED")
        elif fc["will_run_out_before_reset"]:
            parts.append(f"⚠ 5h {pct_int}% RUNOUT ~{fc['time_to_exhaustion_human']}")
        else:
            parts.append(f"5h {pct_int}% SAFE")

    cost_obj = payload.get("cost") or {}
    if isinstance(cost_obj, dict) and cost_obj.get("total_usd") is not None:
        parts.append(budget_core.format_usd(float(cost_obj["total_usd"])))

    return " · ".join(parts).replace("\n", " ").replace("\r", " ")


def handle_raw_stdin(raw: str, data_dir: Optional[Path] = None) -> str:
    text = (raw or "").strip()
    if not text:
        return ""
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        return ""
    if not isinstance(payload, dict):
        return ""
    return render_title(payload, data_dir=data_dir)


def main() -> int:
    try:
        out = handle_raw_stdin(sys.stdin.read())
        if out:
            sys.stdout.write(out + "\n")
    except Exception:  # noqa: BLE001
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
