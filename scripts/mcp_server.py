#!/usr/bin/env python3
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import sys
import time
from datetime import datetime, timezone, tzinfo
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import budget_core  # noqa: E402

SUPPORTED_PROTOCOL_VERSIONS = {"2024-11-05", "2025-03-26", "2025-06-18"}
ALLOWED_REPORT_VIEWS = {"models", "hourly", "monthly", "time-metrics"}
ALLOWED_PERIODS = {"today", "yesterday", "week", "month"}
ALLOWED_GROUP_BYS = {
    "model",
    "client,model",
    "client,provider,model",
    "workspace,model",
    "session,model",
    "client,session,model",
}

TOOLS_SCHEMA: List[Dict[str, Any]] = [
    {
        "name": "tokscale_current_session",
        "description": (
            "Inspect current Antigravity CLI session token usage, cache hit rate, reasoning tokens, "
            "and estimated USD cost via policy-safe local tokscale (--offline --client antigravity-cli)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "conversation_id": {
                    "type": "string",
                    "description": "Active conversation UUID. Auto-detects the latest Antigravity CLI session if omitted.",
                },
                "include_all_today": {
                    "type": "boolean",
                    "description": "When true, also include a summary of all Antigravity CLI sessions from today.",
                    "default": False,
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "tokscale_quota_forecast",
        "description": (
            "Check official Antigravity quota (via `agy usage --json`), calculate active burn rate, "
            "predict whether you will run out before the 5h or weekly reset, and estimate remaining "
            "tokens, USD-equivalent pool, and turns left using local tokscale data."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "conversation_id": {
                    "type": "string",
                    "description": "Optional active conversation UUID for session-adjusted turns/tokens estimation.",
                },
                "model_group": {
                    "type": "string",
                    "enum": ["all", "gemini", "3p"],
                    "description": "Filter quota forecast to a model group (default: all).",
                    "default": "all",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "tokscale_agent_budget",
        "description": (
            "Compact, low-token JSON budget check designed for the AI agent itself to inspect "
            "remaining 5h/weekly quota, burn rate, predicted runout ETA, estimated tokens/turns left, "
            "budget_mode directives (normal/conserve/minimal/stop_and_notify), and whether a planned "
            "multi-turn or multi-subagent task fits safely before reset."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "conversation_id": {
                    "type": "string",
                    "description": "Optional active conversation UUID.",
                },
                "model_group": {
                    "type": "string",
                    "enum": ["gemini", "3p"],
                    "description": "Model group to inspect (auto-detected from current session if omitted, defaulting to gemini).",
                },
                "planned_turns": {
                    "type": "integer",
                    "minimum": 0,
                    "description": "Optional estimated turns needed for an upcoming task to check affordability before reset.",
                    "default": 0,
                },
                "planned_subagents": {
                    "type": "integer",
                    "minimum": 0,
                    "description": "Optional number of subagents you plan to spawn to check affordability before reset.",
                    "default": 0,
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "tokscale_report",
        "description": (
            "Run a policy-safe local tokscale report (--offline --client antigravity-cli) for "
            "models, hourly, monthly, or time-metrics views. Never invokes `tokscale usage` or `antigravity sync`."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "view": {
                    "type": "string",
                    "enum": ["models", "hourly", "monthly", "time-metrics"],
                    "description": "Tokscale report view (default: models).",
                    "default": "models",
                },
                "period": {
                    "type": "string",
                    "enum": ["today", "yesterday", "week", "month"],
                    "description": "Date range filter (default: today).",
                    "default": "today",
                },
                "group_by": {
                    "type": "string",
                    "enum": sorted(ALLOWED_GROUP_BYS),
                    "description": "Grouping strategy for the `models` view (default: session,model).",
                },
                "format": {
                    "type": "string",
                    "enum": ["light", "json"],
                    "description": "Output format: human-readable table (`light`) or raw `json` (default: light).",
                    "default": "light",
                },
            },
            "additionalProperties": False,
        },
    },
]


def _format_session_report(
    summary: Dict[str, Any],
    all_today: Optional[List[Dict[str, Any]]] = None,
) -> str:
    lines = [
        f"## Current Session (tokscale local Antigravity CLI)",
        f"- **Session ID**: `{summary['session_id']}`",
        f"- **Messages / Generations**: {summary['message_count']}",
        f"- **Estimated Cost**: {budget_core.format_usd(summary['cost_usd'])} (${summary['cost_usd']:.4f})",
        f"- **Total Tokens**: {budget_core.format_tokens(summary['total_tokens'])} ({summary['total_tokens']:,})",
        f"  - Fresh (input + output + reasoning + cache write): {budget_core.format_tokens(summary['fresh_tokens'])} ({summary['fresh_tokens']:,})",
        f"  - Input (uncached): {summary['input']:,}",
        f"  - Cache Read: {summary['cache_read']:,} (**{summary['cache_hit_rate_pct']:.1f}%** cache hit rate)",
        f"  - Output: {summary['output']:,} | Reasoning: {summary['reasoning']:,}",
        "",
        "### Models Used",
    ]
    for m in summary.get("models") or []:
        lines.append(
            f"- `{m['model']}`: {m['message_count']} msgs, "
            f"in={m['input']:,}, cache_read={m['cache_read']:,}, out={m['output']:,}, "
            f"reasoning={m['reasoning']:,}, cost=${m['cost_usd']:.4f}"
        )

    if all_today is not None:
        today_cost = sum(float(e.get("cost") or 0.0) for e in all_today)
        today_sessions = len({str(e.get("sessionId") or "") for e in all_today if e.get("sessionId")})
        lines.extend(
            [
                "",
                f"### Today Across Antigravity CLI",
                f"- **Active Sessions Today**: {today_sessions}",
                f"- **Total Estimated Cost Today**: {budget_core.format_usd(today_cost)} (${today_cost:.4f})",
            ]
        )

    lines.append("")
    lines.append("```json")
    lines.append(json.dumps(summary, indent=2))
    lines.append("```")
    return "\n".join(lines)


def _format_forecast_report(
    forecasts: List[Dict[str, Any]],
    session: Optional[Dict[str, Any]],
    policy_note: str,
    snapshots: Optional[List[Dict[str, Any]]] = None,
    now_utc: Optional[datetime] = None,
    local_tz: Optional[tzinfo] = None,
) -> str:
    lines = ["## Antigravity `/usage+` Quota & Token Runout Forecast (Official `agy usage` + Local `tokscale`)"]
    if session:
        lines.append(
            f"- **Active Session** (`{session['session_id']}`): "
            f"{budget_core.format_tokens(session['total_tokens'])} total tok "
            f"({budget_core.format_tokens(session['fresh_tokens'])} fresh, "
            f"{session['cache_hit_rate_pct']:.1f}% cache hit), "
            f"{session['message_count']} msgs, {budget_core.format_usd(session['cost_usd'])}"
        )
    lines.append("")

    # Compact visual overview panel (similar to an upgraded /usage TUI)
    lines.append("```text")
    for fc in forecasts:
        bar = budget_core.render_progress_bar(fc["remaining_fraction"], width=20)
        rst_local = budget_core.format_local_reset_time(fc.get("reset_time"), now=now_utc, local_tz=local_tz)
        tag = "RUNOUT" if fc["will_run_out_before_reset"] else fc["risk"].upper()
        lines.append(
            f"{fc['id']:<14} [{bar}] {fc['remaining_pct']:5.1f}% left  "
            f"[{tag:<9}]  rst {rst_local} ({fc['reset_in_human']})"
        )
    lines.append("```")
    lines.append("")

    recommendations: List[str] = []
    what_if_blocks: List[Dict[str, Any]] = []
    for fc in forecasts:
        risk_badge = {
            "idle": "IDLE (100%)",
            "safe": "SAFE",
            "warning": "WARNING",
            "critical": "CRITICAL",
            "exhausted": "EXHAUSTED",
        }.get(fc["risk"], fc["risk"].upper())
        verdict = "YES — WILL RUN OUT BEFORE RESET" if fc["will_run_out_before_reset"] else "No (safe at current pace)"
        lines.append(f"### `{fc['id']}` — {fc['group_name']} ({fc['window']}) [{risk_badge}]")
        lines.append(f"- **Remaining**: **{fc['remaining_pct']:.1f}%** (used {fc['used_pct']:.1f}%)")
        if fc["reset_time"]:
            rst_local = budget_core.format_local_reset_time(fc.get("reset_time"), now=now_utc, local_tz=local_tz)
            lines.append(f"- **Resets in**: {fc['reset_in_human']} ({rst_local} / `{fc['reset_time']}`)")
        else:
            lines.append("- **Resets in**: starts on first use")

        if fc["risk"] not in ("idle", "exhausted"):
            spark = (
                budget_core.compute_burn_sparkline(snapshots, fc["id"], fc.get("reset_time"), bins=12)
                if snapshots
                else ""
            )
            spark_suffix = f", trend `{spark}`" if spark else ""
            lines.append(
                f"- **Burn Rate**: {fc['burn_rate_pct_per_hour']:.2f}%/hr "
                f"(source: `{fc['burn_rate_source']}`, safe max pace: {fc['safe_max_burn_pct_per_hour']}%/hr{spark_suffix})"
            )
            if fc.get("early_window"):
                lines.append(
                    f"- **Will Run Out Before Reset?**: **Too early in 7d window (<12h elapsed)** "
                    f"(~{fc['time_to_exhaustion_human']} of continuous active coding left at current pace)"
                )
            else:
                lines.append(f"- **Will Run Out Before Reset?**: **{verdict}**")
                if fc["time_to_exhaustion_human"]:
                    lines.append(
                        f"- **Predicted Exhaustion**: in ~{fc['time_to_exhaustion_human']} "
                        f"(projected remaining at reset: {fc['projected_remaining_at_reset_pct']:.1f}%)"
                    )
            if fc["estimated_total_tokens_remaining"] is not None:
                lines.append(
                    f"- **Estimated Tokens Left** *(empirical, {fc['confidence']} confidence via `{fc['calibration_source']}`)*: "
                    f"~**{budget_core.format_tokens(fc['estimated_total_tokens_remaining'])}** total "
                    f"(~**{budget_core.format_tokens(fc['estimated_fresh_tokens_remaining'])}** fresh non-cached tokens)"
                )
            if fc["estimated_usd_remaining"] is not None:
                lines.append(
                    f"- **Estimated Cost-Equivalent Left**: ~{budget_core.format_usd(fc['estimated_usd_remaining'])} "
                    f"(implied pool ~{budget_core.format_usd(fc['implied_pool_usd'])})"
                )
            if fc["estimated_turns_remaining"] is not None:
                lines.append(f"- **Estimated Similar Turns Left (current session pace)**: ~{fc['estimated_turns_remaining']:,}")

            if fc["window"] == "5h" and not what_if_blocks:
                what_if_blocks = budget_core.estimate_what_if_scenarios(fc, session)

        if fc["will_run_out_before_reset"] or fc["risk"] in ("warning", "critical"):
            recommendations.append(
                f"`{fc['id']}` is pacing to exhaust before reset — consider `/compact` to shrink context, "
                f"lowering `/effort`, or switching to a lighter model in the same group."
            )
        lines.append("")

    if what_if_blocks:
        lines.append("### What-If Quota Stretch (5h window)")
        for sc in what_if_blocks:
            lines.append(
                f"- **{sc['label']}**: ~**{sc['estimated_turns_remaining']:,}** turns "
                f"(+{sc['extra_turns_gained']:,}, {sc['note']})"
            )
        lines.append("")

    if recommendations:
        lines.append("### Recommendations")
        for rec in recommendations:
            lines.append(f"- {rec}")
        lines.append("")

    if policy_note:
        lines.append(f"> Note: {policy_note}")
        lines.append("")

    lines.append("```json")
    lines.append(json.dumps({"forecasts": forecasts, "session": session, "what_if": what_if_blocks}, indent=2))
    lines.append("```")
    return "\n".join(lines)


class TokscaleMcpServer:
    def __init__(
        self,
        data_dir: Optional[Path] = None,
        now_fn: Optional[Callable[[], datetime]] = None,
        local_tz: Optional[tzinfo] = None,
    ) -> None:
        self.data_dir = Path(data_dir) if data_dir else budget_core.get_data_dir()
        self.now_fn = now_fn or (lambda: datetime.now(timezone.utc))
        self.local_tz = local_tz

    def _tool_current_session(self, args: Dict[str, Any]) -> Dict[str, Any]:
        conv_id = str(args.get("conversation_id") or "").strip() or budget_core.detect_latest_conversation_id()
        include_today = bool(args.get("include_all_today", False))
        if not conv_id:
            return self._error_result("Could not determine active Antigravity CLI conversation ID.")

        week_data = budget_core.run_tokscale_safe(
            "models", ["--group-by", "session,model", "--json", "--week"], expect_json=True
        )
        entries = week_data.get("entries") if isinstance(week_data, dict) else []
        summary = budget_core.summarize_session_entries(entries or [], conv_id)

        if summary is None:
            all_data = budget_core.run_tokscale_safe(
                "models", ["--group-by", "session,model", "--json"], expect_json=True
            )
            all_entries = all_data.get("entries") if isinstance(all_data, dict) else []
            summary = budget_core.summarize_session_entries(all_entries or [], conv_id)

        if summary is None:
            return self._error_result(
                f"No tokscale entries found yet for session `{conv_id}`. "
                f"If this is a brand-new session, send at least one completed model turn first."
            )

        today_entries: Optional[List[Dict[str, Any]]] = None
        if include_today:
            today_data = budget_core.run_tokscale_safe(
                "models", ["--group-by", "session,model", "--json", "--today"], expect_json=True
            )
            today_entries = today_data.get("entries") if isinstance(today_data, dict) else []

        return self._ok_result(_format_session_report(summary, today_entries))

    def _collect_forecasts(
        self, conv_id: Optional[str], group_filter: str = "all"
    ) -> Dict[str, Any]:
        now_utc = self.now_fn().astimezone(timezone.utc)

        def _get_hourly() -> List[Dict[str, Any]]:
            try:
                hourly_data = budget_core.run_tokscale_safe("hourly", ["--json", "--week"], expect_json=True)
                if isinstance(hourly_data, dict) and isinstance(hourly_data.get("entries"), list):
                    return hourly_data["entries"]
            except Exception:  # noqa: BLE001
                pass
            return []

        def _get_session() -> Optional[Dict[str, Any]]:
            if not conv_id:
                return None
            try:
                models_data = budget_core.run_tokscale_safe(
                    "models", ["--group-by", "session,model", "--json", "--week"], expect_json=True
                )
                entries = models_data.get("entries") if isinstance(models_data, dict) else []
                return budget_core.summarize_session_entries(entries or [], conv_id)
            except Exception:  # noqa: BLE001
                return None

        with ThreadPoolExecutor(max_workers=3) as pool:
            f_usage = pool.submit(budget_core.fetch_agy_usage)
            f_hourly = pool.submit(_get_hourly)
            f_sess = pool.submit(_get_session)
            usage_payload = f_usage.result()
            hourly_entries = f_hourly.result()
            session_summary = f_sess.result()

        buckets, policy_note = budget_core.normalize_agy_usage_buckets(usage_payload)

        store = budget_core.SnapshotStore(self.data_dir)
        store.record(
            {
                "ts": now_utc.timestamp(),
                "source": "mcp",
                "conversation_id": conv_id or "",
                "model_group": (session_summary or {}).get("model_group") or "gemini",
                "session_cost_usd": (session_summary or {}).get("cost_usd"),
                "session_tokens": {
                    "input": (session_summary or {}).get("input", 0),
                    "output": (session_summary or {}).get("output", 0),
                    "cache_read": (session_summary or {}).get("cache_read", 0),
                    "cache_write": (session_summary or {}).get("cache_write", 0),
                    "reasoning": (session_summary or {}).get("reasoning", 0),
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

        # Also refresh shared cache for statusline/hook
        try:
            budget_core._atomic_write_json(
                self.data_dir / "tokscale_cache.json",
                {
                    "updated_ts": now_utc.timestamp(),
                    "conversation_id": conv_id,
                    "session": session_summary,
                    "hourly": hourly_entries,
                    "agy_usage": usage_payload,
                    "errors": [],
                },
            )
        except OSError:
            pass

        snapshots = store.load(limit=500)
        forecasts: List[Dict[str, Any]] = []
        for b in buckets:
            if group_filter != "all" and b.get("model_group") != group_filter:
                continue
            forecasts.append(
                budget_core.forecast_bucket(
                    bucket=b,
                    now=now_utc,
                    snapshots=snapshots,
                    tokscale_hourly=hourly_entries,
                    current_session=session_summary,
                    local_tz=self.local_tz,
                )
            )
        return {
            "now_utc": now_utc,
            "forecasts": forecasts,
            "session": session_summary,
            "policy_note": policy_note,
            "snapshots": snapshots,
        }

    def _tool_quota_forecast(self, args: Dict[str, Any]) -> Dict[str, Any]:
        conv_id = str(args.get("conversation_id") or "").strip() or budget_core.detect_latest_conversation_id()
        group_filter = str(args.get("model_group") or "all").lower()
        collected = self._collect_forecasts(conv_id=conv_id, group_filter=group_filter)
        return self._ok_result(
            _format_forecast_report(
                collected["forecasts"],
                collected["session"],
                collected["policy_note"],
                snapshots=collected["snapshots"],
                now_utc=collected["now_utc"],
                local_tz=self.local_tz,
            )
        )

    def _tool_agent_budget(self, args: Dict[str, Any]) -> Dict[str, Any]:
        conv_id = str(args.get("conversation_id") or "").strip() or budget_core.detect_latest_conversation_id()
        collected = self._collect_forecasts(conv_id=conv_id, group_filter="all")
        session = collected["session"]
        explicit_group = str(args.get("model_group") or "").strip().lower()
        active_group = explicit_group or (session or {}).get("model_group") or "gemini"
        planned_turns = int(args.get("planned_turns") or 0)
        planned_subagents = int(args.get("planned_subagents") or 0)
        payload = budget_core.build_agent_budget(
            forecasts=collected["forecasts"],
            active_group=active_group,
            current_session=session,
            planned_turns=planned_turns,
            planned_subagents=planned_subagents,
        )
        return self._ok_result(json.dumps(payload, indent=2))

    def _tool_report(self, args: Dict[str, Any]) -> Dict[str, Any]:
        view = str(args.get("view") or "models").strip().lower()
        if view not in ALLOWED_REPORT_VIEWS:
            return self._error_result(
                f"Policy block: view '{view}' is not permitted. Allowed local views: {sorted(ALLOWED_REPORT_VIEWS)}."
            )
        period = str(args.get("period") or "today").strip().lower()
        if period not in ALLOWED_PERIODS:
            return self._error_result(f"Invalid period '{period}'. Allowed: {sorted(ALLOWED_PERIODS)}.")
        fmt = str(args.get("format") or "light").strip().lower()
        if fmt not in ("light", "json"):
            return self._error_result("Invalid format. Allowed: 'light' or 'json'.")

        extra: List[str] = [f"--{period}"]
        if view == "models":
            group_by = str(args.get("group_by") or "session,model").strip()
            if group_by not in ALLOWED_GROUP_BYS:
                return self._error_result(f"Invalid group_by '{group_by}'.")
            extra.extend(["--group-by", group_by])

        if view == "time-metrics":
            extra.append("--json")
            data = budget_core.run_tokscale_safe(view, extra, expect_json=True)
            return self._ok_result("```json\n" + json.dumps(data, indent=2) + "\n```")

        if fmt == "json":
            extra.append("--json")
            data = budget_core.run_tokscale_safe(view, extra, expect_json=True)
            return self._ok_result("```json\n" + json.dumps(data, indent=2) + "\n```")

        extra.append("--light")
        text = budget_core.strip_ansi(budget_core.run_tokscale_safe(view, extra, expect_json=False))
        return self._ok_result("```text\n" + text + "\n```")

    @staticmethod
    def _ok_result(text: str) -> Dict[str, Any]:
        return {"content": [{"type": "text", "text": text}], "isError": False}

    @staticmethod
    def _error_result(message: str) -> Dict[str, Any]:
        return {"content": [{"type": "text", "text": message}], "isError": True}

    def handle_request(self, req: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        req_id = req.get("id")
        method = req.get("method")
        params = req.get("params") or {}

        # Notifications have no id and expect no response
        if req_id is None and str(method or "").startswith("notifications/"):
            return None

        if method == "initialize":
            client_proto = str(params.get("protocolVersion") or "2024-11-05")
            proto = client_proto if client_proto in SUPPORTED_PROTOCOL_VERSIONS else "2024-11-05"
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": proto,
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "tokscale-budget", "version": "1.0.0"},
                },
            }

        if method == "ping":
            return {"jsonrpc": "2.0", "id": req_id, "result": {}}

        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS_SCHEMA}}

        if method == "tools/call":
            tool_name = str(params.get("name") or "")
            tool_args = params.get("arguments") or {}
            if not isinstance(tool_args, dict):
                tool_args = {}
            try:
                if tool_name == "tokscale_current_session":
                    result = self._tool_current_session(tool_args)
                elif tool_name == "tokscale_quota_forecast":
                    result = self._tool_quota_forecast(tool_args)
                elif tool_name == "tokscale_agent_budget":
                    result = self._tool_agent_budget(tool_args)
                elif tool_name == "tokscale_report":
                    result = self._tool_report(tool_args)
                else:
                    return {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "error": {"code": -32601, "message": f"Unknown tool: {tool_name}"},
                    }
                return {"jsonrpc": "2.0", "id": req_id, "result": result}
            except Exception as exc:  # noqa: BLE001
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": self._error_result(f"Tool `{tool_name}` failed: {exc}"),
                }

        if req_id is None:
            return None

        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"},
        }


def run_stdio_loop() -> int:
    server = TokscaleMcpServer()
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError as exc:
            err = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": f"Parse error: {exc}"},
            }
            sys.stdout.write(json.dumps(err) + "\n")
            sys.stdout.flush()
            continue
        if not isinstance(req, dict):
            continue
        resp = server.handle_request(req)
        if resp is not None:
            sys.stdout.write(json.dumps(resp) + "\n")
            sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(run_stdio_loop())
