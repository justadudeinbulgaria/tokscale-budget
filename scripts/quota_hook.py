#!/usr/bin/env python3
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import budget_core  # noqa: E402

ALERT_COOLDOWN_SECONDS = 20 * 60
SEVERITY_RANK = {"safe": 0, "idle": 0, "warning": 1, "critical": 2, "exhausted": 3}


def _load_alert_state(path: Path) -> Dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _latest_buckets_from_sources(
    snapshots: List[Dict[str, Any]], cache_data: Dict[str, Any]
) -> List[Dict[str, Any]]:
    buckets_by_id: Dict[str, Dict[str, Any]] = {}
    if snapshots:
        latest = snapshots[-1]
        for bid, info in (latest.get("buckets") or {}).items():
            if not isinstance(info, dict) or info.get("remaining_fraction") is None:
                continue
            mg = budget_core.classify_bucket_group(bid)
            buckets_by_id[bid] = {
                "id": bid,
                "group_name": "Gemini Models" if mg == "gemini" else "Claude and GPT models",
                "model_group": mg,
                "window": str(info.get("window") or ("5h" if "5h" in bid else "weekly")),
                "remaining_fraction": float(info["remaining_fraction"]),
                "reset_time": str(info.get("reset_time") or ""),
            }
    cached_agy = cache_data.get("agy_usage")
    if isinstance(cached_agy, dict):
        cbuckets, _ = budget_core.normalize_agy_usage_buckets(cached_agy)
        for cb in cbuckets:
            if cb["id"] not in buckets_by_id:
                buckets_by_id[cb["id"]] = cb
    return list(buckets_by_id.values())


def evaluate_post_invocation(
    hook_input: Dict[str, Any],
    data_dir: Optional[Path] = None,
    now: Optional[datetime] = None,
    spawn_refresh: bool = True,
    notify_model: Optional[bool] = None,
) -> Dict[str, Any]:
    now_utc = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    resolved_dir = Path(data_dir) if data_dir else budget_core.get_data_dir()
    should_notify_model = (
        notify_model
        if notify_model is not None
        else os.environ.get("TOKSCALE_HOOK_NOTIFY_MODEL", "1").strip() != "0"
    )
    conv_id = str(hook_input.get("conversationId") or "")
    model_name = str(hook_input.get("modelName") or "")
    active_group = budget_core.classify_model_group(model_name)

    store = budget_core.SnapshotStore(resolved_dir)
    cache_mgr = budget_core.TokscaleCache(resolved_dir)
    cache_data = cache_mgr.read()

    if spawn_refresh and cache_mgr.is_stale(max_age_s=120.0, conversation_id=conv_id or None):
        cache_mgr.spawn_background_refresh(
            conversation_id=conv_id or None,
            include_agy_usage=True,
        )

    snapshots = store.load(limit=400)
    buckets = _latest_buckets_from_sources(snapshots, cache_data)
    if not buckets:
        return {}

    hourly = cache_data.get("hourly") if isinstance(cache_data.get("hourly"), list) else []
    cached_session = cache_data.get("session") if isinstance(cache_data.get("session"), dict) else None

    alert_path = resolved_dir / "alert_state.json"
    alert_state = _load_alert_state(alert_path)
    alerts: List[str] = []
    model_notes: List[str] = []
    state_dirty = False

    for b in buckets:
        if active_group and b.get("model_group") != active_group:
            continue
        fc = budget_core.forecast_bucket(
            bucket=b,
            now=now_utc,
            snapshots=snapshots,
            tokscale_hourly=hourly,
            current_session=cached_session,
        )
        risk = fc["risk"]
        if not (fc["will_run_out_before_reset"] or risk in ("critical", "exhausted")):
            continue

        bid = fc["id"]
        prev = alert_state.get(bid) if isinstance(alert_state.get(bid), dict) else {}
        prev_ts = float(prev.get("ts") or 0.0)
        prev_rank = SEVERITY_RANK.get(str(prev.get("risk") or "safe"), 0)
        curr_rank = SEVERITY_RANK.get(risk, 0)
        same_reset = prev.get("reset_time") == fc.get("reset_time")

        if same_reset and curr_rank <= prev_rank and (now_utc.timestamp() - prev_ts) < ALERT_COOLDOWN_SECONDS:
            continue

        alert_state[bid] = {
            "ts": now_utc.timestamp(),
            "risk": risk,
            "reset_time": fc.get("reset_time"),
        }
        state_dirty = True

        if risk == "exhausted":
            alerts.append(
                f"**`{bid}`** is at **0.0%** remaining (resets in {fc['reset_in_human']})."
            )
            model_notes.append(
                f"{bid} exhausted (0% left, resets in {fc['reset_in_human']}); pause non-essential work and inform user."
            )
        else:
            est_tok = ""
            if fc.get("estimated_fresh_tokens_remaining") is not None:
                est_tok = f", ~{budget_core.format_tokens(fc['estimated_fresh_tokens_remaining'])} fresh tok left"
            est_turns = ""
            if fc.get("estimated_turns_remaining") is not None:
                est_turns = f", ~{fc['estimated_turns_remaining']:,} turns est"
            alerts.append(
                f"**`{bid}`** is at **{fc['remaining_pct']:.1f}%** — pacing to **run out in ~{fc['time_to_exhaustion_human']}** "
                f"(reset in {fc['reset_in_human']}{est_tok}). Consider `/compact`, lowering `/effort`, or `/usage-pro`."
            )
            mode = "minimal" if risk == "critical" else "conserve"
            model_notes.append(
                f"{bid} at {fc['remaining_pct']:.1f}% remaining, pacing to run out in ~{fc['time_to_exhaustion_human']} "
                f"(reset in {fc['reset_in_human']}{est_tok}{est_turns}); switch to {mode} mode: avoid subagent fan-out, "
                f"batch reads, and suggest /compact or lower /effort."
            )

    if state_dirty:
        try:
            budget_core._atomic_write_json(alert_path, alert_state)
        except OSError:
            pass

    if not alerts:
        return {}

    md = "> [!WARNING]\n> **Tokscale Quota Alert:** " + " ".join(alerts)
    model_msg = (
        "[tokscale-budget predictive alert] " + " ".join(model_notes)
        if should_notify_model
        else ""
    )
    return {
        "injectSteps": [
            {
                "systemMessage": {
                    "systemMessage": model_msg,
                    "metadata": {"user_markdown": md},
                }
            }
        ]
    }


def main() -> int:
    try:
        raw = sys.stdin.read().strip()
        payload = json.loads(raw) if raw else {}
        if not isinstance(payload, dict):
            payload = {}
        out = evaluate_post_invocation(payload)
        sys.stdout.write(json.dumps(out) + "\n")
    except Exception:  # noqa: BLE001
        sys.stdout.write("{}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
