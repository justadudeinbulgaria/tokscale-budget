from __future__ import annotations

import re
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = PLUGIN_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import usage_dashboard  # noqa: E402

ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


def strip_ansi(text: str) -> str:
    return ANSI_RE.sub("", text)


class TestUsageDashboard(unittest.TestCase):
    def test_renders_visual_usage_panel_with_bars_sparkline_what_if_and_top_sessions(self) -> None:
        now = datetime(2026, 12, 7, 15, 40, 0, tzinfo=timezone.utc)
        reset_5h = "2026-12-07T19:19:16Z"
        reset_wk = "2026-12-14T14:19:16Z"
        usage_payload = {
            "status": "SUCCESS",
            "command": {
                "name": "usage",
                "data": {
                    "description": "Quota is consumed proportionally to token cost.",
                    "groups": [
                        {
                            "name": "Gemini Models",
                            "description": "Gemini 4 Neon, Carbon, Hydrogen",
                            "buckets": [
                                {
                                    "id": "gemini-5h",
                                    "name": "Five Hour Limit Remaining",
                                    "window": "5h",
                                    "remaining_fraction": 0.885,
                                    "reset_time": reset_5h,
                                },
                                {
                                    "id": "gemini-weekly",
                                    "name": "Weekly Limit Remaining",
                                    "window": "weekly",
                                    "remaining_fraction": 0.961,
                                    "reset_time": reset_wk,
                                },
                            ],
                        },
                        {
                            "name": "Claude and GPT models",
                            "description": "Claude Opus 5.5, Claude Sonnet 5.5",
                            "buckets": [
                                {
                                    "id": "3p-5h",
                                    "name": "Five Hour Limit Remaining",
                                    "window": "5h",
                                    "remaining_fraction": 1.0,
                                    "reset_time": "1970-01-01T00:00:00Z",
                                }
                            ],
                        },
                    ],
                },
            },
        }
        hourly = [
            {
                "hour": "2026-12-07 16:00",
                "models": ["gemini-4-neon"],
                "input": 1_500_000,
                "output": 40_000,
                "cacheRead": 20_000_000,
                "cacheWrite": 0,
                "cost": 12.0,
            },
            {
                "hour": "2026-12-07 17:00",
                "models": ["gemini-4-neon"],
                "input": 2_500_000,
                "output": 60_000,
                "cacheRead": 40_000_000,
                "cacheWrite": 0,
                "cost": 22.0,
            },
        ]
        today_entries = [
            {
                "sessionId": "conv-active",
                "model": "gemini-4-neon",
                "provider": "google",
                "input": 250_000,
                "output": 45_000,
                "cacheRead": 7_000_000,
                "cacheWrite": 0,
                "reasoning": 25_000,
                "messageCount": 50,
                "cost": 3.50,
            },
            {
                "sessionId": "conv-older",
                "model": "gemini-4-neon",
                "provider": "google",
                "input": 500_000,
                "output": 20_000,
                "cacheRead": 10_000_000,
                "cacheWrite": 0,
                "reasoning": 10_000,
                "messageCount": 40,
                "cost": 5.20,
            },
        ]
        snapshots = [
            {"ts": (now - timedelta(minutes=30)).timestamp(), "buckets": {"gemini-5h": {"remaining_fraction": 0.94, "reset_time": reset_5h}}},
            {"ts": (now - timedelta(minutes=20)).timestamp(), "buckets": {"gemini-5h": {"remaining_fraction": 0.92, "reset_time": reset_5h}}},
            {"ts": (now - timedelta(minutes=10)).timestamp(), "buckets": {"gemini-5h": {"remaining_fraction": 0.90, "reset_time": reset_5h}}},
            {"ts": now.timestamp(), "buckets": {"gemini-5h": {"remaining_fraction": 0.885, "reset_time": reset_5h}}},
        ]

        rendered = usage_dashboard.render_dashboard(
            usage_payload=usage_payload,
            hourly_entries=hourly,
            today_entries=today_entries,
            snapshots=snapshots,
            conversation_id="conv-active",
            now=now,
            local_tz=timezone(timedelta(hours=2)),
            color=False,
        )
        self.assertNotIn("\x1b[", rendered)
        self.assertIn("Gemini Models", rendered)
        self.assertIn("Claude and GPT models", rendered)
        self.assertIn("88.5%", rendered)
        self.assertIn("21:19 local", rendered)
        self.assertIn("█", rendered)
        self.assertIn("What-If", rendered)
        self.assertIn("/compact", rendered)
        self.assertIn("conv-active", rendered)
        self.assertIn("conv-older", rendered)
        self.assertIn("$3.50", rendered)

    def test_ascii_mode_avoids_unicode_box_and_block_characters(self) -> None:
        now = datetime(2026, 12, 7, 15, 40, 0, tzinfo=timezone.utc)
        usage_payload = {
            "status": "SUCCESS",
            "command": {
                "name": "usage",
                "data": {
                    "groups": [
                        {
                            "name": "Gemini Models",
                            "buckets": [
                                {
                                    "id": "gemini-5h",
                                    "window": "5h",
                                    "remaining_fraction": 0.50,
                                    "reset_time": "2026-12-07T19:00:00Z",
                                }
                            ],
                        }
                    ]
                },
            },
        }
        rendered = usage_dashboard.render_dashboard(
            usage_payload=usage_payload,
            hourly_entries=[],
            today_entries=[],
            snapshots=[],
            now=now,
            color=False,
            ascii_only=True,
        )
        self.assertIn("#####", rendered)
        self.assertNotIn("█", rendered)


if __name__ == "__main__":
    unittest.main()
