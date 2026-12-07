from __future__ import annotations

import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = PLUGIN_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import title  # noqa: E402


class TestTitleScript(unittest.TestCase):
    def test_renders_plain_text_title_without_ansi_codes(self) -> None:
        now = datetime(2026, 12, 7, 15, 40, 0, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as tmp:
            payload = {
                "conversation_id": "conv-1",
                "agent_state": "working",
                "model": {"id": "Gemini 4 Neon (XHigh)"},
                "workspace": {"project_dir": "/Users/dev/my-app"},
                "quota": {
                    "gemini-5h": {
                        "remaining_fraction": 0.885,
                        "reset_time": "2026-12-07T19:19:16Z",
                    }
                },
                "cost": {"total_usd": 2.45},
            }
            out = title.render_title(payload, data_dir=Path(tmp), now=now)
            self.assertNotIn("\x1b[", out)
            self.assertNotIn("\n", out)
            self.assertIn("my-app", out)
            self.assertIn("5h 88%", out)
            self.assertIn("$2.45", out)

    def test_invalid_json_returns_empty_string_safely(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(title.handle_raw_stdin("bad json", data_dir=Path(tmp)), "")


if __name__ == "__main__":
    unittest.main()
