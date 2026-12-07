from __future__ import annotations

import json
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
import quota_hook  # noqa: E402


class TestQuotaHook(unittest.TestCase):
    def test_returns_empty_object_when_quota_is_safe(self) -> None:
        now = datetime(2026, 12, 7, 15, 40, 0, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            store = budget_core.SnapshotStore(data_dir)
            store.record(
                {
                    "ts": (now - timedelta(minutes=20)).timestamp(),
                    "conversation_id": "conv-1",
                    "model_group": "gemini",
                    "buckets": {
                        "gemini-5h": {
                            "remaining_fraction": 0.95,
                            "reset_time": "2026-12-07T19:00:00Z",
                            "window": "5h",
                        }
                    },
                },
                min_interval_s=0,
            )
            store.record(
                {
                    "ts": now.timestamp(),
                    "conversation_id": "conv-1",
                    "model_group": "gemini",
                    "buckets": {
                        "gemini-5h": {
                            "remaining_fraction": 0.94,
                            "reset_time": "2026-12-07T19:00:00Z",
                            "window": "5h",
                        }
                    },
                },
                min_interval_s=0,
            )
            out = quota_hook.evaluate_post_invocation(
                {"conversationId": "conv-1", "modelName": "Gemini 4 Neon (XHigh)"},
                data_dir=data_dir,
                now=now,
                spawn_refresh=False,
            )
            self.assertEqual(out, {})

    def test_emits_zero_token_user_markdown_warning_and_respects_cooldown(self) -> None:
        now = datetime(2026, 12, 7, 16, 0, 0, tzinfo=timezone.utc)
        reset = "2026-12-07T19:00:00Z"
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            store = budget_core.SnapshotStore(data_dir)
            store.record(
                {
                    "ts": (now - timedelta(minutes=20)).timestamp(),
                    "conversation_id": "conv-1",
                    "model_group": "gemini",
                    "buckets": {"gemini-5h": {"remaining_fraction": 0.40, "reset_time": reset, "window": "5h"}},
                },
                min_interval_s=0,
            )
            store.record(
                {
                    "ts": now.timestamp(),
                    "conversation_id": "conv-1",
                    "model_group": "gemini",
                    "buckets": {"gemini-5h": {"remaining_fraction": 0.20, "reset_time": reset, "window": "5h"}},
                },
                min_interval_s=0,
            )
            first = quota_hook.evaluate_post_invocation(
                {"conversationId": "conv-1", "modelName": "Gemini 4 Neon (XHigh)"},
                data_dir=data_dir,
                now=now,
                spawn_refresh=False,
            )
            self.assertIn("injectSteps", first)
            step = first["injectSteps"][0]["systemMessage"]
            # By default, model also receives compact predictive runout notice during warning/critical
            self.assertIn("gemini-5h", step["systemMessage"])
            self.assertIn("run out", step["systemMessage"].lower())
            md = step["metadata"]["user_markdown"]
            self.assertIn("run out", md.lower())
            self.assertIn("gemini-5h", md)

            # Calling again 5 minutes later at the same severity should be suppressed by cooldown
            second = quota_hook.evaluate_post_invocation(
                {"conversationId": "conv-1", "modelName": "Gemini 4 Neon (XHigh)"},
                data_dir=data_dir,
                now=now + timedelta(minutes=5),
                spawn_refresh=False,
            )
            self.assertEqual(second, {})

    def test_can_mute_model_system_message_when_notify_model_disabled(self) -> None:
        now = datetime(2026, 12, 7, 16, 0, 0, tzinfo=timezone.utc)
        reset = "2026-12-07T19:00:00Z"
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            store = budget_core.SnapshotStore(data_dir)
            store.record(
                {
                    "ts": (now - timedelta(minutes=20)).timestamp(),
                    "conversation_id": "conv-1",
                    "model_group": "gemini",
                    "buckets": {"gemini-5h": {"remaining_fraction": 0.40, "reset_time": reset, "window": "5h"}},
                },
                min_interval_s=0,
            )
            store.record(
                {
                    "ts": now.timestamp(),
                    "conversation_id": "conv-1",
                    "model_group": "gemini",
                    "buckets": {"gemini-5h": {"remaining_fraction": 0.20, "reset_time": reset, "window": "5h"}},
                },
                min_interval_s=0,
            )
            out = quota_hook.evaluate_post_invocation(
                {"conversationId": "conv-1", "modelName": "Gemini 4 Neon (XHigh)"},
                data_dir=data_dir,
                now=now,
                spawn_refresh=False,
                notify_model=False,
            )
            step = out["injectSteps"][0]["systemMessage"]
            self.assertEqual(step["systemMessage"], "")
            self.assertIn("gemini-5h", step["metadata"]["user_markdown"])


if __name__ == "__main__":
    unittest.main()
