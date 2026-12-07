#!/usr/bin/env python3
from __future__ import annotations

import json
import os
import sys
import time
from datetime import datetime, timezone, tzinfo
from pathlib import Path
from typing import Any, Dict, List, Optional

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import budget_core  # noqa: E402

RESET = "\033[0m"
DIM = "\033[2m"
BOLD = "\033[1m"
CYAN = "\033[36m"
GREEN = "\033[32m"
YELLOW = "\033[33m"
RED = "\033[31m"


def _pick_active_buckets(
    buckets: List[Dict[str, Any]], active_group: str
) -> Dict[str, Dict[str, Any]]:
    chosen: Dict[str, Dict[str, Any]] = {}
    for b in buckets:
        if b.get("model_group") == active_group:
            chosen[str(b.get("window") or "5h")] = b
    if not chosen and buckets:
        for b in buckets:
            win = str(b.get("window") or "5h")
            if win not in chosen:
                chosen[win] = b
    return chosen


def _session_segment(
    payload: Dict[str, Any], cached_session: Optional[Dict[str, Any]], compact: bool
) -> str:
    ctx = payload.get("context_window") or {}
    cost_obj = payload.get("cost") or {}
    conv_id = str(payload.get("conversation_id") or payload.get("session_id") or "")

    use_cache = (
        isinstance(cached_session, dict)
        and conv_id
        and cached_session.get("session_id") == conv_id
        and int(cached_session.get("total_tokens") or 0) > 0
    )

    if use_cache:
        assert cached_session is not None
        tot_str = budget_core.format_tokens(int(cached_session["total_tokens"]))
        cache_pct = int(round(float(cached_session.get("cache_hit_rate_pct") or 0.0)))
        cost_val = cached_session.get("cost_usd")
        if cost_val is None and isinstance(cost_obj, dict):
            cost_val = cost_obj.get("total_usd")
        cost_str = budget_core.format_usd(float(cost_val)) if cost_val is not None else ""
        if compact:
            return f"Sess {tot_str}" + (f" {cost_str}" if cost_str else "")
        parts = [f"Sess {tot_str}"]
        if cache_pct > 0:
            parts.append(f"{cache_pct}% cache")
        if cost_str:
            parts.append(cost_str)
        return parts[0] + (f" ({', '.join(parts[1:])})" if len(parts) > 1 else "")

    inp = int(ctx.get("total_input_tokens") or 0)
    out = int(ctx.get("total_output_tokens") or 0)
    total = inp + out
    cost_val = cost_obj.get("total_usd") if isinstance(cost_obj, dict) else None
    if total <= 0 and cost_val is None:
        return "Sess 0 tok"
    tot_str = budget_core.format_tokens(total)
    cost_str = budget_core.format_usd(float(cost_val)) if cost_val is not None else ""
    if cost_str and not compact:
        return f"Sess {tot_str} ({cost_str})"
    return f"Sess {tot_str}"


def _format_bucket_segment(
    label: str,
    fc: Dict[str, Any],
    compact: bool,
    show_tokens: bool = True,
    show_bar: bool = False,
) -> str:
    rem_pct = fc["remaining_pct"]
    risk = fc["risk"]
    rst = fc["reset_in_human"]
    bar_str = (
        f"[{budget_core.render_progress_bar(fc['remaining_fraction'], width=8)}] "
        if show_bar and not compact
        else ""
    )

    if risk == "exhausted":
        return f"{BOLD}{RED}⚠ {label} {bar_str}0.0% EXHAUSTED (rst {rst}){RESET}"

    if risk == "idle":
        return f"{GREEN}{label} {bar_str}{rem_pct:.0f}%{RESET}"

    if fc["will_run_out_before_reset"]:
        color = f"{BOLD}{RED}" if risk == "critical" else YELLOW
        tte = fc["time_to_exhaustion_human"] or "?"
        est_part = ""
        if show_tokens and not compact:
            tok_rem = fc.get("estimated_fresh_tokens_remaining") or fc.get("estimated_total_tokens_remaining")
            if tok_rem is not None:
                est_part = f" · ~{budget_core.format_tokens(tok_rem)} tok"
        if compact:
            return f"{color}⚠ {label} {rem_pct:.1f}% RUNOUT ~{tte}{RESET}"
        return f"{color}⚠ {label} {bar_str}{rem_pct:.1f}% RUNOUT ~{tte} (rst {rst}{est_part}){RESET}"

    color = YELLOW if risk == "warning" else GREEN
    if compact:
        return f"{color}{label} {rem_pct:.1f}% (rst {rst}){RESET}"

    proj = fc["projected_remaining_at_reset_pct"]
    extras = [f"rst {rst}", f"SAFE ~{proj:.0f}%"]
    if show_tokens:
        tok_rem = fc.get("estimated_total_tokens_remaining")
        if tok_rem is not None:
            extras.append(f"~{budget_core.format_tokens(tok_rem)} tok")
        turns = fc.get("estimated_turns_remaining")
        if turns is not None and turns > 0:
            extras.append(f"~{turns}t")
    return f"{color}{label} {bar_str}{rem_pct:.1f}%{RESET} {DIM}({' · '.join(extras)}){RESET}"


def render_statusline(
    payload: Dict[str, Any],
    data_dir: Optional[Path] = None,
    now: Optional[datetime] = None,
    local_tz: Optional[tzinfo] = None,
    spawn_refresh: bool = True,
) -> str:
    now_utc = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    resolved_dir = Path(data_dir) if data_dir else budget_core.get_data_dir()
    store = budget_core.SnapshotStore(resolved_dir)
    cache_mgr = budget_core.TokscaleCache(resolved_dir)
    cache_data = cache_mgr.read()

    conv_id = str(payload.get("conversation_id") or payload.get("session_id") or "")
    model_obj = payload.get("model") or {}
    model_name = (
        str(model_obj.get("display_name") or model_obj.get("id") or "")
        if isinstance(model_obj, dict)
        else str(model_obj or "")
    )
    active_group = budget_core.classify_model_group(model_name) or "gemini"
    width = int(payload.get("terminal_width") or 120)
    compact = width < 100

    # Merge stdin quota buckets with cached agy_usage buckets if stdin omits a window (e.g. 5h)
    stdin_buckets = budget_core.normalize_statusline_quota(payload.get("quota") or {})
    buckets_by_id: Dict[str, Dict[str, Any]] = {b["id"]: b for b in stdin_buckets}

    cached_agy = cache_data.get("agy_usage")
    cache_age = now_utc.timestamp() - float(cache_data.get("updated_ts") or 0.0)
    if isinstance(cached_agy, dict) and cache_age < 300.0:
        cached_buckets, _ = budget_core.normalize_agy_usage_buckets(cached_agy)
        for cb in cached_buckets:
            if cb["id"] not in buckets_by_id:
                buckets_by_id[cb["id"]] = cb

    buckets = list(buckets_by_id.values())
    active_buckets = _pick_active_buckets(buckets, active_group)

    cached_session = cache_data.get("session") if isinstance(cache_data.get("session"), dict) else None
    hourly = cache_data.get("hourly") if isinstance(cache_data.get("hourly"), list) else []

    # Record snapshot if quota data is present
    if buckets:
        ctx = payload.get("context_window") or {}
        cost_obj = payload.get("cost") or {}
        curr_usage = ctx.get("current_usage") or {}
        session_cost = None
        if cached_session and conv_id and cached_session.get("session_id") == conv_id:
            session_cost = cached_session.get("cost_usd")
            session_tokens = {
                "input": cached_session.get("input", 0),
                "output": cached_session.get("output", 0),
                "cache_read": cached_session.get("cache_read", 0),
                "cache_write": cached_session.get("cache_write", 0),
                "reasoning": cached_session.get("reasoning", 0),
            }
        else:
            if isinstance(cost_obj, dict) and cost_obj.get("total_usd") is not None:
                session_cost = float(cost_obj["total_usd"])
            session_tokens = {
                "input": int(ctx.get("total_input_tokens") or 0),
                "output": int(ctx.get("total_output_tokens") or 0),
                "cache_read": int(curr_usage.get("cache_read_input_tokens") or 0),
                "cache_write": int(curr_usage.get("cache_creation_input_tokens") or 0),
                "reasoning": 0,
            }

        snap = {
            "ts": now_utc.timestamp(),
            "source": "statusline",
            "conversation_id": conv_id,
            "model": model_name,
            "model_group": active_group,
            "session_cost_usd": session_cost,
            "session_tokens": session_tokens,
            "buckets": {
                b["id"]: {
                    "remaining_fraction": b["remaining_fraction"],
                    "reset_time": b["reset_time"],
                    "window": b["window"],
                }
                for b in buckets
            },
        }
        store.record(snap, min_interval_s=30.0)

    # Trigger non-blocking background refresh when cache is stale
    if spawn_refresh:
        need_agy = "5h" not in {b["window"] for b in stdin_buckets if b.get("model_group") == active_group}
        if cache_mgr.is_stale(max_age_s=60.0, conversation_id=conv_id or None):
            cache_mgr.spawn_background_refresh(
                conversation_id=conv_id or None,
                include_agy_usage=need_agy,
            )

    snapshots = store.load(limit=400)
    sep = f" {DIM}│{RESET} "
    segments: List[str] = [f"{CYAN}tokscale{RESET}", _session_segment(payload, cached_session, compact)]

    if "5h" in active_buckets:
        fc_5h = budget_core.forecast_bucket(
            bucket=active_buckets["5h"],
            now=now_utc,
            snapshots=snapshots,
            tokscale_hourly=hourly,
            current_session=cached_session,
            local_tz=local_tz,
        )
        bar_enabled = os.environ.get("TOKSCALE_STATUSLINE_BAR", "1") != "0" and width >= 115
        segments.append(
            _format_bucket_segment("5h", fc_5h, compact=compact, show_tokens=True, show_bar=bar_enabled)
        )

    if "weekly" in active_buckets:
        fc_wk = budget_core.forecast_bucket(
            bucket=active_buckets["weekly"],
            now=now_utc,
            snapshots=snapshots,
            tokscale_hourly=hourly,
            current_session=cached_session,
            local_tz=local_tz,
        )
        if fc_wk["will_run_out_before_reset"] or fc_wk["risk"] in ("warning", "critical", "exhausted"):
            segments.append(_format_bucket_segment("Wk", fc_wk, compact=compact, show_tokens=False))
        else:
            segments.append(f"{GREEN}Wk {fc_wk['remaining_pct']:.1f}%{RESET}")

    return sep.join(segments)


def handle_raw_stdin(
    raw: str,
    data_dir: Optional[Path] = None,
    spawn_refresh: bool = True,
) -> str:
    text = (raw or "").strip()
    if not text:
        return ""
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        return ""
    if not isinstance(payload, dict):
        return ""
    return render_statusline(payload=payload, data_dir=data_dir, spawn_refresh=spawn_refresh)


def main() -> int:
    try:
        raw = sys.stdin.read()
        output = handle_raw_stdin(raw)
        if output:
            sys.stdout.write(output + "\n")
    except Exception:  # noqa: BLE001
        # Status line must never fail repeatedly (30 consecutive errors auto-disables it).
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
