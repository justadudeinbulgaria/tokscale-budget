from __future__ import annotations

import json
import re
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = PLUGIN_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import budget_core  # noqa: E402
import statusline  # noqa: E402

ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


def strip_ansi(text: str) -> str:
    return ANSI_RE.sub("", text)


class TestStatusLine(unittest.TestCase):
    def test_renders_safe_session_and_quota_forecast_with_tokscale_cache(self) -> None:
        now = datetime(2026, 12, 7, 15, 40, 0, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            cache = {
                "updated_ts": now.timestamp(),
                "conversation_id": "conv-123",
                "session": {
                    "session_id": "conv-123",
                    "model_group": "gemini",
                    "input": 157_318,
                    "output": 8_123,
                    "cache_read": 1_850_722,
                    "cache_write": 0,
                    "reasoning": 12_407,
                    "fresh_tokens": 177_848,
                    "total_tokens": 2_028_570,
                    "cache_hit_rate_pct": 92.17,
                    "message_count": 21,
                    "cost_usd": 1.06,
                },
                "hourly": [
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
                ],
            }
            (data_dir / "tokscale_cache.json").write_text(json.dumps(cache), encoding="utf-8")

            payload = {
                "conversation_id": "conv-123",
                "model": {"id": "Gemini 4 Neon (XHigh)", "display_name": "Gemini 4 Neon (XHigh)"},
                "context_window": {
                    "total_input_tokens": 200_000,
                    "total_output_tokens": 20_000,
                    "context_window_size": 1_048_576,
                    "used_percentage": 14.2,
                },
                "quota": {
                    "gemini-5h": {
                        "remaining_fraction": 0.94,
                        "reset_time": "2026-12-07T19:19:16Z",
                        "reset_in_seconds": 13156,
                    },
                    "gemini-weekly": {
                        "remaining_fraction": 0.978,
                        "reset_time": "2026-12-14T14:19:16Z",
                        "reset_in_seconds": 600000,
                    },
                },
                "cost": {"total_usd": 1.06},
                "terminal_width": 140,
            }

            line = statusline.render_statusline(
                payload=payload,
                data_dir=data_dir,
                now=now,
                local_tz=timezone(timedelta(hours=2)),
                spawn_refresh=False,
            )
            plain = strip_ansi(line)
            self.assertIn("tokscale", plain)
            self.assertIn("2.0M", plain)
            self.assertIn("92%", plain)
            self.assertIn("$1.06", plain)
            self.assertIn("5h", plain)
            self.assertIn("94.0%", plain)
            self.assertIn("█", plain)
            self.assertIn("SAFE", plain)
            self.assertIn("Wk 97.8%", plain)

            # Should have recorded a snapshot
            rows = budget_core.SnapshotStore(data_dir).load()
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["conversation_id"], "conv-123")

    def test_renders_runout_warning_when_burn_exceeds_reset_budget(self) -> None:
        now = datetime(2026, 12, 7, 16, 0, 0, tzinfo=timezone.utc)
        reset = "2026-12-07T19:00:00Z"
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            store = budget_core.SnapshotStore(data_dir)
            store.record(
                {
                    "ts": (now - timedelta(minutes=20)).timestamp(),
                    "conversation_id": "conv-fast",
                    "model_group": "gemini",
                    "session_cost_usd": 5.0,
                    "buckets": {"gemini-5h": {"remaining_fraction": 0.40, "reset_time": reset, "window": "5h"}},
                },
                min_interval_s=0,
            )
            payload = {
                "conversation_id": "conv-fast",
                "model": {"id": "Gemini 4 Neon (XHigh)"},
                "quota": {
                    "gemini-5h": {"remaining_fraction": 0.20, "reset_time": reset, "reset_in_seconds": 10800},
                },
                "cost": {"total_usd": 15.0},
                "terminal_width": 130,
            }
            line = statusline.render_statusline(
                payload=payload,
                data_dir=data_dir,
                now=now,
                spawn_refresh=False,
            )
            plain = strip_ansi(line)
            self.assertIn("RUNOUT", plain)
            self.assertIn("20.0%", plain)

    def test_handles_narrow_terminal_and_missing_quota_gracefully(self) -> None:
        now = datetime(2026, 12, 7, 16, 0, 0, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as tmp:
            line = statusline.render_statusline(
                payload={
                    "conversation_id": "",
                    "context_window": {"total_input_tokens": 12_000, "total_output_tokens": 3_000},
                    "terminal_width": 65,
                },
                data_dir=Path(tmp),
                now=now,
                spawn_refresh=False,
            )
            plain = strip_ansi(line)
            self.assertIn("15.0k", plain)
            self.assertLessEqual(len(plain), 75)

    def test_invalid_json_never_crashes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = statusline.handle_raw_stdin("not-json", data_dir=Path(tmp), spawn_refresh=False)
            self.assertIsInstance(out, str)


if __name__ == "__main__":
    unittest.main()
