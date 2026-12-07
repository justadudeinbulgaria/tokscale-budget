from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timezone, timedelta
from pathlib import Path
from unittest import mock

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = PLUGIN_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import budget_core  # noqa: E402


class TestPolicySafety(unittest.TestCase):
    def test_rejects_disallowed_tokscale_subcommands(self) -> None:
        for forbidden in ["usage", "antigravity", "submit", "login", "cursor", "trae"]:
            with self.assertRaises(budget_core.PolicyViolationError):
                budget_core.build_safe_tokscale_args(forbidden, ["--json"])

    def test_allows_safe_local_tokscale_subcommands_with_offline_and_client(self) -> None:
        args = budget_core.build_safe_tokscale_args(
            "models", ["--group-by", "session,model", "--json", "--today"]
        )
        self.assertIn("--offline", args)
        self.assertIn("--no-spinner", args)
        self.assertIn("--client", args)
        self.assertIn("antigravity-cli", args)
        self.assertIn("models", args)

    def test_extract_json_ignores_leading_warning_and_spinner_noise(self) -> None:
        noisy = (
            "tokscale: some usage is partial, unpriced, or has stale pricing.\n"
            "\r  ∙◦◦◦ Computing...\r{\n"
            '  "entries": [{"sessionId": "abc", "cost": 1.25}]\n'
            "}\n"
        )
        parsed = budget_core.parse_json_stdout(noisy)
        self.assertEqual(parsed["entries"][0]["sessionId"], "abc")
        self.assertEqual(parsed["entries"][0]["cost"], 1.25)


class TestModelClassificationAndResetParsing(unittest.TestCase):
    def test_classifies_gemini_and_3p_models(self) -> None:
        self.assertEqual(budget_core.classify_model_group("Gemini 4 Neon (XHigh)"), "gemini")
        self.assertEqual(budget_core.classify_model_group("gemini-4-neon"), "gemini")
        self.assertEqual(budget_core.classify_model_group("Orchestrator (Carbon)"), "gemini")
        self.assertEqual(budget_core.classify_model_group("Claude Opus 5.5"), "3p")
        self.assertEqual(budget_core.classify_model_group("gpt-5.4"), "3p")
        self.assertEqual(budget_core.classify_model_group("unknown-model", provider="google"), "gemini")
        self.assertEqual(budget_core.classify_model_group("unknown-model", provider="anthropic"), "3p")

    def test_parses_active_and_unstarted_epoch_reset_times(self) -> None:
        now = datetime(2026, 12, 7, 15, 35, 0, tzinfo=timezone.utc)
        active = budget_core.parse_reset_time("2026-12-07T19:19:16Z", now)
        self.assertTrue(active["is_active"])
        self.assertEqual(active["reset_in_seconds"], 13456)

        epoch = budget_core.parse_reset_time("1970-01-01T00:00:00Z", now)
        self.assertFalse(epoch["is_active"])
        self.assertIsNone(epoch["reset_in_seconds"])


class TestSnapshotStore(unittest.TestCase):
    def test_records_and_throttles_snapshots_until_quota_changes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = budget_core.SnapshotStore(Path(tmp))
            snap1 = {
                "ts": 1000.0,
                "source": "statusline",
                "conversation_id": "conv-1",
                "model": "Gemini 4 Neon (XHigh)",
                "model_group": "gemini",
                "session_cost_usd": 0.50,
                "buckets": {
                    "gemini-5h": {
                        "remaining_fraction": 0.95,
                        "reset_time": "2026-12-07T19:19:16Z",
                        "window": "5h",
                    }
                },
            }
            self.assertTrue(store.record(snap1, min_interval_s=30))
            # 10 seconds later with unchanged quota -> throttled
            snap2 = dict(snap1, ts=1010.0)
            self.assertFalse(store.record(snap2, min_interval_s=30))
            # 12 seconds later with significant quota drop -> recorded immediately
            snap3 = dict(
                snap1,
                ts=1012.0,
                session_cost_usd=1.20,
                buckets={
                    "gemini-5h": {
                        "remaining_fraction": 0.94,
                        "reset_time": "2026-12-07T19:19:16Z",
                        "window": "5h",
                    }
                },
            )
            self.assertTrue(store.record(snap3, min_interval_s=30))
            rows = store.load()
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[-1]["buckets"]["gemini-5h"]["remaining_fraction"], 0.94)


class TestForecastingEngine(unittest.TestCase):
    def test_cold_start_window_forecast_safe_scenario(self) -> None:
        # 2026-12-07 15:40:00 UTC (17:40+02:00)
        now = datetime(2026, 12, 7, 15, 40, 0, tzinfo=timezone.utc)
        bucket = {
            "id": "gemini-5h",
            "name": "Five Hour Limit Remaining",
            "window": "5h",
            "model_group": "gemini",
            "remaining_fraction": 0.94,
            "reset_time": "2026-12-07T19:19:16Z",
        }
        # Window started at 14:19:16Z (~1.345h ago). Spent $24 and 60M total (3.8M fresh) tokens.
        hourly = [
            {
                "hour": "2026-12-07 16:00",
                "models": ["gemini-4-neon"],
                "input": 1_080_000,
                "output": 20_000,
                "cacheRead": 15_550_000,
                "cacheWrite": 0,
                "cost": 6.35,
            },
            {
                "hour": "2026-12-07 17:00",
                "models": ["gemini-4-neon"],
                "input": 2_640_000,
                "output": 60_000,
                "cacheRead": 40_900_000,
                "cacheWrite": 0,
                "cost": 17.65,
            },
        ]
        session = {
            "session_id": "conv-1",
            "model_group": "gemini",
            "cost_usd": 1.0,
            "message_count": 20,
            "total_tokens": 2_000_000,
            "fresh_tokens": 180_000,
        }
        fc = budget_core.forecast_bucket(
            bucket=bucket,
            now=now,
            snapshots=[],
            tokscale_hourly=hourly,
            current_session=session,
            local_tz=timezone(timedelta(hours=2)),
        )
        self.assertEqual(fc["risk"], "safe")
        self.assertFalse(fc["will_run_out_before_reset"])
        self.assertGreater(fc["projected_remaining_at_reset_pct"], 70.0)
        # Used 6% for $24 -> implied pool ~$400 -> ~$376 left
        self.assertAlmostEqual(fc["estimated_usd_remaining"], 376.0, delta=5.0)
        self.assertIsNotNone(fc["estimated_total_tokens_remaining"])
        self.assertIsNotNone(fc["estimated_fresh_tokens_remaining"])
        self.assertGreater(fc["estimated_turns_remaining"], 5000)

    def test_live_snapshots_detect_imminent_runout_before_reset(self) -> None:
        now = datetime(2026, 12, 7, 16, 0, 0, tzinfo=timezone.utc)
        reset = "2026-12-07T19:00:00Z"  # 3 hours left until reset
        # Burned 20% in the last 30 minutes (40%/hr) -> only 20% left -> exhausts in 30m!
        snapshots = [
            {
                "ts": (now - timedelta(minutes=30)).timestamp(),
                "conversation_id": "conv-1",
                "model_group": "gemini",
                "session_cost_usd": 10.0,
                "session_tokens": {"input": 500_000, "output": 50_000, "cache_read": 5_000_000, "cache_write": 0, "reasoning": 20_000},
                "buckets": {"gemini-5h": {"remaining_fraction": 0.40, "reset_time": reset, "window": "5h"}},
            },
            {
                "ts": (now - timedelta(minutes=15)).timestamp(),
                "conversation_id": "conv-1",
                "model_group": "gemini",
                "session_cost_usd": 20.0,
                "session_tokens": {"input": 1_000_000, "output": 100_000, "cache_read": 10_000_000, "cache_write": 0, "reasoning": 40_000},
                "buckets": {"gemini-5h": {"remaining_fraction": 0.30, "reset_time": reset, "window": "5h"}},
            },
            {
                "ts": now.timestamp(),
                "conversation_id": "conv-1",
                "model_group": "gemini",
                "session_cost_usd": 30.0,
                "session_tokens": {"input": 1_500_000, "output": 150_000, "cache_read": 15_000_000, "cache_write": 0, "reasoning": 60_000},
                "buckets": {"gemini-5h": {"remaining_fraction": 0.20, "reset_time": reset, "window": "5h"}},
            },
        ]
        bucket = {
            "id": "gemini-5h",
            "name": "Five Hour Limit Remaining",
            "window": "5h",
            "model_group": "gemini",
            "remaining_fraction": 0.20,
            "reset_time": reset,
        }
        fc = budget_core.forecast_bucket(bucket=bucket, now=now, snapshots=snapshots)
        self.assertTrue(fc["will_run_out_before_reset"])
        self.assertEqual(fc["risk"], "critical")
        self.assertAlmostEqual(fc["burn_rate_pct_per_hour"], 40.0, delta=0.5)
        self.assertAlmostEqual(fc["time_to_exhaustion_seconds"], 1800, delta=60)
        self.assertEqual(fc["projected_remaining_at_reset_pct"], 0.0)
        # Delta cost $20 for 0.20 fraction -> $100 pool -> $20 left at 0.20 remaining
        self.assertAlmostEqual(fc["estimated_usd_remaining"], 20.0, delta=1.0)
        # Delta total tokens 11.14M for 0.20 fraction -> ~11.14M total tokens left
        self.assertAlmostEqual(fc["estimated_total_tokens_remaining"], 11_140_000, delta=50_000)

    def test_single_prior_snapshot_plus_live_reading_computes_live_burn_rate(self) -> None:
        now = datetime(2026, 12, 7, 16, 0, 0, tzinfo=timezone.utc)
        reset = "2026-12-07T19:00:00Z"
        # Only 1 prior snapshot 10 minutes ago at 0.50; live reading is now 0.40 -> 60%/hr burn!
        prior = [
            {
                "ts": (now - timedelta(minutes=10)).timestamp(),
                "conversation_id": "conv-1",
                "model_group": "gemini",
                "buckets": {"gemini-5h": {"remaining_fraction": 0.50, "reset_time": reset, "window": "5h"}},
            }
        ]
        bucket = {
            "id": "gemini-5h",
            "window": "5h",
            "model_group": "gemini",
            "remaining_fraction": 0.40,
            "reset_time": reset,
        }
        fc = budget_core.forecast_bucket(bucket=bucket, now=now, snapshots=prior)
        self.assertEqual(fc["burn_rate_source"], "live_snapshots")
        self.assertAlmostEqual(fc["burn_rate_pct_per_hour"], 60.0, delta=1.0)
        self.assertTrue(fc["will_run_out_before_reset"])

    def test_unstarted_epoch_bucket_is_full_and_not_running_out(self) -> None:
        now = datetime(2026, 12, 7, 16, 0, 0, tzinfo=timezone.utc)
        bucket = {
            "id": "3p-5h",
            "name": "Five Hour Limit Remaining",
            "window": "5h",
            "model_group": "3p",
            "remaining_fraction": 1.0,
            "reset_time": "1970-01-01T00:00:00Z",
        }
        fc = budget_core.forecast_bucket(bucket=bucket, now=now, snapshots=[])
        self.assertEqual(fc["risk"], "idle")
        self.assertFalse(fc["will_run_out_before_reset"])
        self.assertIsNone(fc["reset_in_seconds"])

    def test_early_weekly_window_does_not_false_alarm_at_high_remaining_quota(self) -> None:
        # Weekly window started only 1.5 hours ago and 96.7% remains -> shouldn't cry WARNING
        now = datetime(2026, 12, 7, 15, 50, 0, tzinfo=timezone.utc)
        bucket = {
            "id": "gemini-weekly",
            "name": "Weekly Limit Remaining",
            "window": "weekly",
            "model_group": "gemini",
            "remaining_fraction": 0.967,
            "reset_time": "2026-12-14T14:19:16Z",
        }
        fc = budget_core.forecast_bucket(bucket=bucket, now=now, snapshots=[])
        self.assertEqual(fc["risk"], "safe")
        self.assertFalse(fc["will_run_out_before_reset"])
        self.assertTrue(fc["early_window"])
        self.assertIsNotNone(fc["time_to_exhaustion_seconds"])

    def test_prefers_account_wide_hourly_calibration_over_partial_single_session_delta(self) -> None:
        # Another concurrent session burned quota, so this single conversation's cost delta ($0.25)
        # is much smaller than the real account-wide spend ($30 across all sessions for 10% used).
        now = datetime(2026, 12, 7, 15, 45, 0, tzinfo=timezone.utc)
        reset = "2026-12-07T19:19:16Z"
        snapshots = [
            {
                "ts": (now - timedelta(minutes=10)).timestamp(),
                "conversation_id": "conv-1",
                "model_group": "gemini",
                "session_cost_usd": 3.00,
                "buckets": {"gemini-5h": {"remaining_fraction": 0.91, "reset_time": reset, "window": "5h"}},
            },
            {
                "ts": now.timestamp(),
                "conversation_id": "conv-1",
                "model_group": "gemini",
                "session_cost_usd": 3.25,
                "buckets": {"gemini-5h": {"remaining_fraction": 0.90, "reset_time": reset, "window": "5h"}},
            },
        ]
        hourly = [
            {
                "hour": "2026-12-07 16:00",
                "models": ["gemini-4-neon"],
                "input": 1_500_000,
                "output": 50_000,
                "cacheRead": 20_000_000,
                "cacheWrite": 0,
                "cost": 10.0,
            },
            {
                "hour": "2026-12-07 17:00",
                "models": ["gemini-4-neon"],
                "input": 3_000_000,
                "output": 100_000,
                "cacheRead": 40_000_000,
                "cacheWrite": 0,
                "cost": 20.0,
            },
        ]
        bucket = {
            "id": "gemini-5h",
            "window": "5h",
            "model_group": "gemini",
            "remaining_fraction": 0.90,
            "reset_time": reset,
        }
        fc = budget_core.forecast_bucket(
            bucket=bucket,
            now=now,
            snapshots=snapshots,
            tokscale_hourly=hourly,
            local_tz=timezone(timedelta(hours=2)),
        )
        self.assertEqual(fc["calibration_source"], "window_tokscale_hourly")
        # Account-wide $30 for 10% used -> $300 pool -> ~$270 remaining (NOT $22.5 from single-session $0.25/1%)
        self.assertAlmostEqual(fc["estimated_usd_remaining"], 270.0, delta=5.0)

    def test_aggregates_current_session_across_multiple_models(self) -> None:
        entries = [
            {
                "client": "antigravity-cli",
                "sessionId": "sess-1",
                "model": "gemini-4-neon",
                "provider": "google",
                "input": 100_000,
                "output": 5_000,
                "cacheRead": 900_000,
                "cacheWrite": 0,
                "reasoning": 10_000,
                "messageCount": 10,
                "cost": 0.75,
            },
            {
                "client": "antigravity-cli",
                "sessionId": "sess-1",
                "model": "gemini-4-hydrogen",
                "provider": "google",
                "input": 50_000,
                "output": 2_000,
                "cacheRead": 100_000,
                "cacheWrite": 0,
                "reasoning": 0,
                "messageCount": 5,
                "cost": 0.15,
            },
            {
                "client": "antigravity-cli",
                "sessionId": "other-sess",
                "model": "gemini-4-neon",
                "provider": "google",
                "input": 999_999,
                "output": 999,
                "cacheRead": 0,
                "cacheWrite": 0,
                "reasoning": 0,
                "messageCount": 99,
                "cost": 9.99,
            },
        ]
        summary = budget_core.summarize_session_entries(entries, "sess-1")
        self.assertIsNotNone(summary)
        assert summary is not None
        self.assertEqual(summary["session_id"], "sess-1")
        self.assertEqual(summary["input"], 150_000)
        self.assertEqual(summary["output"], 7_000)
        self.assertEqual(summary["cache_read"], 1_000_000)
        self.assertEqual(summary["reasoning"], 10_000)
        self.assertEqual(summary["fresh_tokens"], 167_000)
        self.assertEqual(summary["total_tokens"], 1_167_000)
        self.assertEqual(summary["message_count"], 15)
        self.assertAlmostEqual(summary["cost_usd"], 0.90, places=4)
        self.assertAlmostEqual(summary["cache_hit_rate_pct"], 86.96, places=1)
        self.assertEqual(len(summary["models"]), 2)


class TestVisualAndWhatIfHelpers(unittest.TestCase):
    def test_progress_bar_renders_expected_fill(self) -> None:
        self.assertEqual(budget_core.render_progress_bar(1.0, width=10), "██████████")
        self.assertEqual(budget_core.render_progress_bar(0.0, width=10), "░░░░░░░░░░")
        self.assertEqual(budget_core.render_progress_bar(0.5, width=10), "█████░░░░░")
        self.assertEqual(budget_core.render_progress_bar(0.5, width=10, ascii_only=True), "#####-----")

    def test_burn_sparkline_reflects_increasing_burn_rates(self) -> None:
        base = datetime(2026, 12, 7, 15, 0, 0, tzinfo=timezone.utc)
        reset = "2026-12-07T19:00:00Z"
        snaps = [
            {"ts": (base + timedelta(minutes=0)).timestamp(), "buckets": {"gemini-5h": {"remaining_fraction": 0.90, "reset_time": reset}}},
            {"ts": (base + timedelta(minutes=10)).timestamp(), "buckets": {"gemini-5h": {"remaining_fraction": 0.89, "reset_time": reset}}},
            {"ts": (base + timedelta(minutes=20)).timestamp(), "buckets": {"gemini-5h": {"remaining_fraction": 0.87, "reset_time": reset}}},
            {"ts": (base + timedelta(minutes=30)).timestamp(), "buckets": {"gemini-5h": {"remaining_fraction": 0.82, "reset_time": reset}}},
            {"ts": (base + timedelta(minutes=40)).timestamp(), "buckets": {"gemini-5h": {"remaining_fraction": 0.72, "reset_time": reset}}},
        ]
        spark = budget_core.compute_burn_sparkline(snaps, "gemini-5h", reset, bins=4)
        self.assertEqual(len(spark), 4)
        self.assertEqual(spark[-1], "█")
        self.assertNotEqual(spark[0], "█")

    def test_what_if_scenarios_project_more_turns_for_compact_and_lighter_model(self) -> None:
        fc = {
            "id": "gemini-5h",
            "model_group": "gemini",
            "remaining_fraction": 0.50,
            "estimated_usd_remaining": 100.0,
            "estimated_turns_remaining": 100,
            "burn_rate_pct_per_hour": 25.0,
        }
        sess = {"cost_usd": 10.0, "message_count": 10, "cache_hit_rate_pct": 60.0}
        scenarios = budget_core.estimate_what_if_scenarios(fc, sess)
        self.assertGreaterEqual(len(scenarios), 3)
        by_key = {s["key"]: s for s in scenarios}
        self.assertGreater(by_key["compact"]["estimated_turns_remaining"], 100)
        self.assertGreater(by_key["lower_effort"]["estimated_turns_remaining"], 100)
        self.assertGreater(
            by_key["lighter_model"]["estimated_turns_remaining"],
            by_key["compact"]["estimated_turns_remaining"],
        )

    def test_format_local_reset_time_formats_same_day_and_multi_day(self) -> None:
        tz = timezone(timedelta(hours=2))
        now = datetime(2026, 12, 7, 15, 0, 0, tzinfo=timezone.utc)
        same_day = budget_core.format_local_reset_time("2026-12-07T19:19:16Z", now=now, local_tz=tz)
        self.assertIn("21:19", same_day)
        next_week = budget_core.format_local_reset_time("2026-12-14T14:19:16Z", now=now, local_tz=tz)
        self.assertIn("Dec 14", next_week)
        self.assertIn("16:19", next_week)

    def test_summarize_top_sessions_sorts_by_cost_and_aggregates_models(self) -> None:
        entries = [
            {"sessionId": "s1", "model": "gemini-4-neon", "input": 100, "output": 10, "cacheRead": 900, "cacheWrite": 0, "reasoning": 5, "messageCount": 2, "cost": 1.0},
            {"sessionId": "s1", "model": "gemini-4-hydrogen", "input": 50, "output": 5, "cacheRead": 100, "cacheWrite": 0, "reasoning": 0, "messageCount": 1, "cost": 0.5},
            {"sessionId": "s2", "model": "gemini-4-neon", "input": 500, "output": 50, "cacheRead": 5000, "cacheWrite": 0, "reasoning": 20, "messageCount": 10, "cost": 4.2},
        ]
        top = budget_core.summarize_top_sessions(entries, limit=5)
        self.assertEqual(len(top), 2)
        self.assertEqual(top[0]["session_id"], "s2")
        self.assertEqual(top[1]["session_id"], "s1")
        self.assertAlmostEqual(top[1]["cost_usd"], 1.5, places=4)

    def test_detached_popen_kwargs_uses_creationflags_on_windows(self) -> None:
        win_kwargs = budget_core.detached_popen_kwargs(os_name="nt")
        self.assertNotIn("start_new_session", win_kwargs)
        self.assertIn("creationflags", win_kwargs)
        self.assertTrue(win_kwargs["creationflags"] & 0x08000000)  # CREATE_NO_WINDOW

        posix_kwargs = budget_core.detached_popen_kwargs(os_name="posix")
        self.assertTrue(posix_kwargs.get("start_new_session"))
        self.assertNotIn("creationflags", posix_kwargs)

    def test_resolves_cached_npx_tokscale_binary_before_slow_npx_network_check(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fake_bin = Path(tmp) / ".npm" / "_npx" / "abc123" / "node_modules" / ".bin" / "tokscale"
            fake_bin.parent.mkdir(parents=True, exist_ok=True)
            fake_bin.write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
            fake_bin.chmod(0o755)
            found = budget_core.find_cached_npx_tokscale(home_dir=Path(tmp))
            self.assertEqual(found, str(fake_bin))


class TestAgentBudgetDecisionEngine(unittest.TestCase):
    def test_normal_budget_mode_and_affordable_planned_task(self) -> None:
        fc_5h = {
            "id": "gemini-5h",
            "model_group": "gemini",
            "window": "5h",
            "remaining_fraction": 0.85,
            "remaining_pct": 85.0,
            "used_pct": 15.0,
            "reset_time": "2026-12-07T23:00:00Z",
            "reset_in_seconds": 12000,
            "reset_in_human": "3h 20m",
            "burn_rate_pct_per_hour": 6.0,
            "safe_max_burn_pct_per_hour": 25.5,
            "will_run_out_before_reset": False,
            "early_window": False,
            "time_to_exhaustion_human": "14h 10m",
            "projected_remaining_at_reset_pct": 65.0,
            "risk": "safe",
            "implied_pool_usd": 200.0,
            "estimated_usd_remaining": 170.0,
            "estimated_total_tokens_remaining": 400_000_000,
            "estimated_fresh_tokens_remaining": 20_000_000,
            "estimated_turns_remaining": 1700,
            "confidence": "high",
        }
        sess = {"session_id": "s1", "model_group": "gemini", "cost_usd": 2.0, "message_count": 20, "total_tokens": 5_000_000, "fresh_tokens": 250_000, "cache_hit_rate_pct": 95.0}
        budget = budget_core.build_agent_budget(
            forecasts=[fc_5h],
            active_group="gemini",
            current_session=sess,
            planned_turns=30,
            planned_subagents=2,
        )
        self.assertEqual(budget["budget_mode"], "normal")
        self.assertTrue(budget["guidance"]["can_fan_out_subagents"])
        self.assertEqual(budget["guidance"]["recommended_subagent_model"], "inherit")
        self.assertFalse(budget["guidance"]["recommend_compact"])
        self.assertTrue(budget["planned_task_assessment"]["fits_in_remaining_5h"])
        self.assertGreater(budget["planned_task_assessment"]["estimated_quota_pct_needed"], 0.0)

    def test_critical_runout_switches_to_minimal_mode_and_blocks_fanout(self) -> None:
        fc_5h = {
            "id": "gemini-5h",
            "model_group": "gemini",
            "window": "5h",
            "remaining_fraction": 0.12,
            "remaining_pct": 12.0,
            "used_pct": 88.0,
            "reset_time": "2026-12-07T23:00:00Z",
            "reset_in_seconds": 9000,
            "reset_in_human": "2h 30m",
            "burn_rate_pct_per_hour": 24.0,
            "safe_max_burn_pct_per_hour": 4.8,
            "will_run_out_before_reset": True,
            "early_window": False,
            "time_to_exhaustion_human": "30m",
            "projected_remaining_at_reset_pct": 0.0,
            "risk": "critical",
            "implied_pool_usd": 100.0,
            "estimated_usd_remaining": 12.0,
            "estimated_total_tokens_remaining": 20_000_000,
            "estimated_fresh_tokens_remaining": 1_000_000,
            "estimated_turns_remaining": 40,
            "confidence": "high",
        }
        sess = {"session_id": "s1", "model_group": "gemini", "cost_usd": 6.0, "message_count": 20, "total_tokens": 10_000_000, "fresh_tokens": 500_000, "cache_hit_rate_pct": 90.0}
        budget = budget_core.build_agent_budget(
            forecasts=[fc_5h],
            active_group="gemini",
            current_session=sess,
            planned_turns=50,
            planned_subagents=3,
        )
        self.assertEqual(budget["budget_mode"], "minimal")
        self.assertFalse(budget["guidance"]["can_fan_out_subagents"])
        self.assertEqual(budget["guidance"]["recommended_subagent_model"], "flash_lite")
        self.assertTrue(budget["guidance"]["recommend_compact"])
        self.assertFalse(budget["planned_task_assessment"]["fits_in_remaining_5h"])


if __name__ == "__main__":
    unittest.main()
