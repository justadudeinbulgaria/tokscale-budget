#!/usr/bin/env python3
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
import select
import sys
import time
from datetime import datetime, timezone, tzinfo
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import budget_core  # noqa: E402

RESET = "\033[0m"
BOLD = "\033[1m"
DIM = "\033[2m"
CYAN = "\033[36m"
GREEN = "\033[32m"
YELLOW = "\033[33m"
RED = "\033[31m"
MAGENTA = "\033[35m"


def _c(code: str, text: str, enabled: bool) -> str:
    return f"{code}{text}{RESET}" if enabled else text


def _risk_color(risk: str) -> str:
    if risk in ("critical", "exhausted"):
        return BOLD + RED
    if risk == "warning":
        return YELLOW
    return GREEN


def render_dashboard(
    usage_payload: Dict[str, Any],
    hourly_entries: Sequence[Dict[str, Any]] = (),
    today_entries: Sequence[Dict[str, Any]] = (),
    snapshots: Sequence[Dict[str, Any]] = (),
    conversation_id: Optional[str] = None,
    model_group_filter: str = "all",
    now: Optional[datetime] = None,
    local_tz: Optional[tzinfo] = None,
    color: bool = True,
    ascii_only: bool = False,
    width: int = 86,
) -> str:
    now_utc = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    tz: tzinfo = local_tz or datetime.now().astimezone().tzinfo or timezone.utc
    buckets, policy_note = budget_core.normalize_agy_usage_buckets(usage_payload)

    active_conv = conversation_id or None
    session_summary = (
        budget_core.summarize_session_entries(today_entries, active_conv)
        if active_conv and today_entries
        else None
    )
    top_sessions = budget_core.summarize_top_sessions(today_entries, limit=5) if today_entries else []

    h_rule = ("-" if ascii_only else "─") * max(56, min(width, 100))
    eq_rule = ("=" if ascii_only else "━") * max(56, min(width, 100))
    now_local_str = now_utc.astimezone(tz).strftime("%Y-%m-%d %H:%M:%S")

    lines: List[str] = [
        _c(BOLD + CYAN, eq_rule, color),
        _c(BOLD + CYAN, "  ANTIGRAVITY /usage+  ·  Tokscale Budget & Runout Forecast", color)
        + _c(DIM, f"   ({now_local_str})", color),
        _c(BOLD + CYAN, eq_rule, color),
    ]

    # Group buckets by display group name preserving order
    grouped: Dict[str, List[Dict[str, Any]]] = {}
    group_descs: Dict[str, str] = {}
    for b in buckets:
        if model_group_filter != "all" and b.get("model_group") != model_group_filter:
            continue
        gname = str(b.get("group_name") or b.get("model_group") or "Quota")
        grouped.setdefault(gname, []).append(b)
        if b.get("group_description"):
            group_descs[gname] = str(b["group_description"])

    primary_active_forecast: Optional[Dict[str, Any]] = None

    for gname, gbuckets in grouped.items():
        lines.append("")
        header = f" {gname}"
        if group_descs.get(gname):
            header += f"  ({group_descs[gname]})"
        lines.append(_c(BOLD, header, color))
        lines.append(_c(DIM, h_rule, color))

        # Show 5h before weekly within each group
        ordered = sorted(gbuckets, key=lambda x: (0 if x.get("window") == "5h" else 1, x.get("id", "")))
        for b in ordered:
            fc = budget_core.forecast_bucket(
                bucket=b,
                now=now_utc,
                snapshots=snapshots,
                tokscale_hourly=hourly_entries,
                current_session=session_summary,
                local_tz=tz,
            )
            if (
                primary_active_forecast is None
                and fc["window"] == "5h"
                and fc["risk"] not in ("idle",)
            ):
                primary_active_forecast = fc

            bar = budget_core.render_progress_bar(fc["remaining_fraction"], width=22, ascii_only=ascii_only)
            rcolor = _risk_color(fc["risk"])
            win_lbl = f"{fc['window']:<6}"
            rst_clock = budget_core.format_local_reset_time(fc.get("reset_time"), now=now_utc, local_tz=tz)
            rst_str = (
                f"resets {rst_clock} ({fc['reset_in_human']})"
                if fc.get("reset_time")
                else "starts on first use"
            )

            badge = {
                "idle": "FULL",
                "safe": "SAFE",
                "warning": "WARNING",
                "critical": "CRITICAL",
                "exhausted": "EXHAUSTED",
            }.get(fc["risk"], fc["risk"].upper())

            rem_str = f"{fc['remaining_pct']:5.1f}%"
            badge_str = f"[{badge}]"
            lines.append(
                f"  {_c(BOLD, win_lbl, color)} "
                f"[{_c(rcolor, bar, color)}] "
                f"{_c(rcolor, rem_str, color)} left  "
                f"{_c(rcolor, badge_str, color)}  "
                f"{_c(DIM, rst_str, color)}"
            )

            if fc["risk"] not in ("idle", "exhausted"):
                spark = budget_core.compute_burn_sparkline(
                    snapshots, fc["id"], fc.get("reset_time"), bins=12, ascii_only=ascii_only
                )
                spark_part = f"  trend {_c(MAGENTA, spark, color)}" if spark else ""
                if fc["will_run_out_before_reset"]:
                    verdict = _c(
                        BOLD + RED,
                        f"WILL RUN OUT in ~{fc['time_to_exhaustion_human']} (before reset!)",
                        color,
                    )
                elif fc.get("early_window"):
                    verdict = _c(
                        GREEN,
                        f"Early 7d window (~{fc['time_to_exhaustion_human']} active coding left at current pace)",
                        color,
                    )
                else:
                    verdict = _c(
                        GREEN,
                        f"SAFE (~{fc['projected_remaining_at_reset_pct']:.0f}% projected at reset)",
                        color,
                    )
                lines.append(
                    f"         Pace: {fc['burn_rate_pct_per_hour']:.2f}%/hr "
                    f"(safe max {fc['safe_max_burn_pct_per_hour']}%/hr){spark_part}  |  {verdict}"
                )

                est_bits: List[str] = []
                if fc["estimated_total_tokens_remaining"] is not None:
                    est_bits.append(
                        f"~{budget_core.format_tokens(fc['estimated_total_tokens_remaining'])} total "
                        f"(~{budget_core.format_tokens(fc['estimated_fresh_tokens_remaining'])} fresh) tok"
                    )
                if fc["estimated_usd_remaining"] is not None:
                    est_bits.append(
                        f"~{budget_core.format_usd(fc['estimated_usd_remaining'])} eq "
                        f"(pool ~{budget_core.format_usd(fc['implied_pool_usd'])})"
                    )
                if fc["estimated_turns_remaining"] is not None:
                    est_bits.append(f"~{fc['estimated_turns_remaining']:,} similar turns")
                if est_bits:
                    lines.append(
                        f"         Est Left ({fc['confidence']} conf): " + "  ·  ".join(est_bits)
                    )

    # What-If Savings section for primary active 5h bucket
    if primary_active_forecast is not None:
        scenarios = budget_core.estimate_what_if_scenarios(primary_active_forecast, session_summary)
        if scenarios:
            lines.append("")
            lines.append(_c(BOLD, f" What-If Quota Stretch ({primary_active_forecast['id']})", color))
            lines.append(_c(DIM, h_rule, color))
            for sc in scenarios:
                turns_str = f"~{sc['estimated_turns_remaining']:,} turns"
                extra_str = f"(+{sc['extra_turns_gained']:,})"
                lines.append(
                    f"  - {sc['label']:<48} "
                    f"{_c(CYAN, turns_str, color)} "
                    f"{_c(GREEN, extra_str, color)}  "
                    f"{_c(DIM, sc['note'], color)}"
                )

    # Current Session Card
    if session_summary:
        lines.append("")
        lines.append(_c(BOLD, f" Active Session ({session_summary['session_id']})", color))
        lines.append(_c(DIM, h_rule, color))
        avg_turn = (
            session_summary["cost_usd"] / session_summary["message_count"]
            if session_summary["message_count"] > 0
            else 0.0
        )
        lines.append(
            f"  Tokens: {_c(BOLD, budget_core.format_tokens(session_summary['total_tokens']), color)} total  "
            f"({_c(CYAN, budget_core.format_tokens(session_summary['fresh_tokens']), color)} fresh · "
            f"{session_summary['cache_hit_rate_pct']:.1f}% cache hit · "
            f"{budget_core.format_tokens(session_summary['reasoning'])} reasoning)"
        )
        lines.append(
            f"  Cost:   {_c(BOLD, budget_core.format_usd(session_summary['cost_usd']), color)}  "
            f"({session_summary['message_count']} msgs · ~${avg_turn:.3f}/msg)"
        )

    # Top Sessions Today
    if top_sessions:
        today_total_cost = sum(float(e.get("cost") or 0.0) for e in today_entries)
        lines.append("")
        lines.append(
            _c(
                BOLD,
                f" Top Antigravity CLI Sessions Today  (total {budget_core.format_usd(today_total_cost)})",
                color,
            )
        )
        lines.append(_c(DIM, h_rule, color))
        for s in top_sessions:
            marker = "*" if active_conv and s["session_id"] == active_conv else " "
            short_id = s["session_id"][:12]
            models = ",".join(m["model"] for m in s.get("models") or [])[:24]
            lines.append(
                f" {marker} {short_id:<12}  {models:<24}  "
                f"{budget_core.format_tokens(s['total_tokens']):>7} tok  "
                f"{s['cache_hit_rate_pct']:5.1f}% cache  "
                f"{budget_core.format_usd(s['cost_usd']):>7}"
            )

    if policy_note:
        lines.append("")
        lines.append(_c(DIM, f" Note: {policy_note}", color))

    lines.append(_c(DIM, eq_rule, color))
    return "\n".join(lines)


def collect_live_state(
    data_dir: Optional[Path] = None,
    conversation_id: Optional[str] = None,
) -> Dict[str, Any]:
    resolved_dir = Path(data_dir) if data_dir else budget_core.get_data_dir()
    conv_id = conversation_id or budget_core.detect_latest_conversation_id()

    def _get_hourly() -> List[Dict[str, Any]]:
        try:
            h = budget_core.run_tokscale_safe("hourly", ["--json", "--week"], expect_json=True)
            if isinstance(h, dict) and isinstance(h.get("entries"), list):
                return h["entries"]
        except Exception:  # noqa: BLE001
            pass
        return []

    def _get_today() -> List[Dict[str, Any]]:
        try:
            m = budget_core.run_tokscale_safe(
                "models", ["--group-by", "session,model", "--json", "--today"], expect_json=True
            )
            if isinstance(m, dict) and isinstance(m.get("entries"), list):
                return m["entries"]
        except Exception:  # noqa: BLE001
            pass
        return []

    with ThreadPoolExecutor(max_workers=3) as pool:
        f_usage = pool.submit(budget_core.fetch_agy_usage)
        f_hourly = pool.submit(_get_hourly)
        f_today = pool.submit(_get_today)
        usage_payload = f_usage.result()
        hourly_entries = f_hourly.result()
        today_entries = f_today.result()

    store = budget_core.SnapshotStore(resolved_dir)
    buckets, _ = budget_core.normalize_agy_usage_buckets(usage_payload)
    sess = budget_core.summarize_session_entries(today_entries, conv_id) if conv_id else None
    store.record(
        {
            "ts": time.time(),
            "source": "dashboard",
            "conversation_id": conv_id or "",
            "model_group": (sess or {}).get("model_group") or "gemini",
            "session_cost_usd": (sess or {}).get("cost_usd"),
            "session_tokens": {
                "input": (sess or {}).get("input", 0),
                "output": (sess or {}).get("output", 0),
                "cache_read": (sess or {}).get("cache_read", 0),
                "cache_write": (sess or {}).get("cache_write", 0),
                "reasoning": (sess or {}).get("reasoning", 0),
            },
            "buckets": {
                b["id"]: {
                    "remaining_fraction": b["remaining_fraction"],
                    "reset_time": b["reset_time"],
                    "window": b["window"],
                }
                for b in buckets
            },
        },
        min_interval_s=15.0,
    )
    snapshots = store.load(limit=500)
    return {
        "usage_payload": usage_payload,
        "hourly_entries": hourly_entries,
        "today_entries": today_entries,
        "snapshots": snapshots,
        "conversation_id": conv_id,
    }


def _wait_for_key_or_timeout(seconds: float) -> Optional[str]:
    if not sys.stdin.isatty():
        time.sleep(seconds)
        return None
    if os.name == "nt":
        import msvcrt  # type: ignore[import-not-found]

        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if msvcrt.kbhit():
                ch = msvcrt.getwch()
                return ch.lower()
            time.sleep(0.1)
        return None
    import termios
    import tty

    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    try:
        tty.setcbreak(fd)
        ready, _, _ = select.select([sys.stdin], [], [], seconds)
        if ready:
            return sys.stdin.read(1).lower()
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)
    return None


def main() -> int:
    parser = argparse.ArgumentParser(
        prog="agy-usage",
        description="Enhanced ToS-compliant /usage dashboard combining official `agy usage` with local `tokscale`.",
    )
    parser.add_argument("--watch", action="store_true", help="Continuously refresh dashboard (press r to refresh, q to quit)")
    parser.add_argument("--interval", type=float, default=20.0, help="Refresh interval in seconds for --watch (default: 20)")
    parser.add_argument("--group", choices=["all", "gemini", "3p"], default="all", help="Filter model group")
    parser.add_argument("--conversation-id", default=None, help="Highlight a specific conversation UUID")
    parser.add_argument("--json", action="store_true", help="Emit structured JSON forecast instead of visual dashboard")
    parser.add_argument("--no-color", action="store_true", help="Disable ANSI colors")
    parser.add_argument("--ascii", action="store_true", help="Use ASCII bars/sparklines instead of Unicode")
    args = parser.parse_args()

    use_color = (not args.no_color) and sys.stdout.isatty() and not os.environ.get("NO_COLOR")

    while True:
        state = collect_live_state(conversation_id=args.conversation_id)
        if args.json:
            buckets, note = budget_core.normalize_agy_usage_buckets(state["usage_payload"])
            sess = (
                budget_core.summarize_session_entries(state["today_entries"], state["conversation_id"])
                if state["conversation_id"]
                else None
            )
            forecasts = [
                budget_core.forecast_bucket(
                    bucket=b,
                    snapshots=state["snapshots"],
                    tokscale_hourly=state["hourly_entries"],
                    current_session=sess,
                )
                for b in buckets
                if args.group == "all" or b.get("model_group") == args.group
            ]
            print(json.dumps({"forecasts": forecasts, "session": sess, "note": note}, indent=2))
            return 0

        panel = render_dashboard(
            usage_payload=state["usage_payload"],
            hourly_entries=state["hourly_entries"],
            today_entries=state["today_entries"],
            snapshots=state["snapshots"],
            conversation_id=state["conversation_id"],
            model_group_filter=args.group,
            color=use_color,
            ascii_only=args.ascii,
        )
        if args.watch:
            sys.stdout.write("\033[2J\033[H")
            sys.stdout.write(panel + "\n")
            sys.stdout.write(
                _c(DIM, f"  [watch: every {int(args.interval)}s · press 'r' to refresh · 'q' to quit]", use_color)
                + "\n"
            )
            sys.stdout.flush()
            try:
                key = _wait_for_key_or_timeout(max(2.0, args.interval))
            except KeyboardInterrupt:
                return 0
            if key == "q":
                return 0
            continue

        sys.stdout.write(panel + "\n")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
