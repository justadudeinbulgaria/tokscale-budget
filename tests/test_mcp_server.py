from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = PLUGIN_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import mcp_server  # noqa: E402


class TestMcpServer(unittest.TestCase):
    def test_initialize_and_list_tools(self) -> None:
        server = mcp_server.TokscaleMcpServer()
        init_resp = server.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "test-client", "version": "1.0.0"},
                },
            }
        )
        assert init_resp is not None
        self.assertEqual(init_resp["id"], 1)
        self.assertEqual(init_resp["result"]["serverInfo"]["name"], "tokscale-budget")
        self.assertIn("tools", init_resp["result"]["capabilities"])

        list_resp = server.handle_request(
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}
        )
        assert list_resp is not None
        names = [t["name"] for t in list_resp["result"]["tools"]]
        self.assertEqual(
            names,
            [
                "tokscale_current_session",
                "tokscale_quota_forecast",
                "tokscale_agent_budget",
                "tokscale_report",
            ],
        )

    def test_current_session_tool_returns_structured_breakdown(self) -> None:
        fake_models = {
            "groupBy": "session,model",
            "entries": [
                {
                    "client": "antigravity-cli",
                    "sessionId": "sess-abc",
                    "model": "gemini-4-neon",
                    "provider": "google",
                    "input": 100_000,
                    "output": 4_000,
                    "cacheRead": 900_000,
                    "cacheWrite": 0,
                    "reasoning": 6_000,
                    "messageCount": 12,
                    "cost": 0.85,
                }
            ],
        }
        with tempfile.TemporaryDirectory() as tmp:
            server = mcp_server.TokscaleMcpServer(data_dir=Path(tmp))
            with mock.patch("budget_core.run_tokscale_safe", return_value=fake_models):
                resp = server.handle_request(
                    {
                        "jsonrpc": "2.0",
                        "id": 3,
                        "method": "tools/call",
                        "params": {
                            "name": "tokscale_current_session",
                            "arguments": {"conversation_id": "sess-abc"},
                        },
                    }
                )
        assert resp is not None
        self.assertFalse(resp["result"].get("isError", False))
        text = resp["result"]["content"][0]["text"]
        self.assertIn("sess-abc", text)
        self.assertIn("gemini-4-neon", text)
        self.assertIn("$0.85", text)
        self.assertIn("90.0%", text)

    def test_quota_forecast_tool_combines_agy_usage_and_tokscale_hourly(self) -> None:
        fake_usage = {
            "status": "SUCCESS",
            "command": {
                "name": "usage",
                "data": {
                    "description": "Quota is proportional to token cost.",
                    "groups": [
                        {
                            "name": "Gemini Models",
                            "description": "Gemini 4 Neon",
                            "buckets": [
                                {
                                    "id": "gemini-5h",
                                    "name": "Five Hour Limit Remaining",
                                    "window": "5h",
                                    "remaining_fraction": 0.80,
                                    "reset_time": "2026-12-07T19:00:00Z",
                                },
                                {
                                    "id": "gemini-weekly",
                                    "name": "Weekly Limit Remaining",
                                    "window": "weekly",
                                    "remaining_fraction": 0.95,
                                    "reset_time": "2026-12-14T14:00:00Z",
                                },
                            ],
                        }
                    ],
                },
            },
        }
        fake_hourly = {
            "entries": [
                {
                    "hour": "2026-12-07 15:00",
                    "models": ["gemini-4-neon"],
                    "input": 2_000_000,
                    "output": 50_000,
                    "cacheRead": 20_000_000,
                    "cacheWrite": 0,
                    "cost": 20.0,
                }
            ]
        }
        fake_models = {
            "entries": [
                {
                    "client": "antigravity-cli",
                    "sessionId": "sess-abc",
                    "model": "gemini-4-neon",
                    "provider": "google",
                    "input": 200_000,
                    "output": 5_000,
                    "cacheRead": 2_000_000,
                    "cacheWrite": 0,
                    "reasoning": 5_000,
                    "messageCount": 10,
                    "cost": 2.0,
                }
            ]
        }

        def fake_tokscale(subcommand: str, extra_args=(), expect_json=True, timeout=25.0):
            if subcommand == "hourly":
                return fake_hourly
            return fake_models

        with tempfile.TemporaryDirectory() as tmp:
            server = mcp_server.TokscaleMcpServer(
                data_dir=Path(tmp),
                now_fn=lambda: datetime(2026, 12, 7, 15, 30, 0, tzinfo=timezone.utc),
                local_tz=timezone.utc,
            )
            with mock.patch("budget_core.fetch_agy_usage", return_value=fake_usage), mock.patch(
                "budget_core.run_tokscale_safe", side_effect=fake_tokscale
            ):
                resp = server.handle_request(
                    {
                        "jsonrpc": "2.0",
                        "id": 4,
                        "method": "tools/call",
                        "params": {
                            "name": "tokscale_quota_forecast",
                            "arguments": {"conversation_id": "sess-abc", "model_group": "gemini"},
                        },
                    }
                )
        assert resp is not None
        self.assertFalse(resp["result"].get("isError", False))
        text = resp["result"]["content"][0]["text"]
        self.assertIn("gemini-5h", text)
        self.assertIn("80.0%", text)
        self.assertIn("█", text)
        self.assertIn("What-If", text)
        self.assertIn("will_run_out_before_reset", text)
        self.assertIn("estimated_total_tokens_remaining", text)

    def test_report_tool_rejects_disallowed_views(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            server = mcp_server.TokscaleMcpServer(data_dir=Path(tmp))
            resp = server.handle_request(
                {
                    "jsonrpc": "2.0",
                    "id": 5,
                    "method": "tools/call",
                    "params": {
                        "name": "tokscale_report",
                        "arguments": {"view": "usage"},
                    },
                }
            )
        assert resp is not None
        self.assertTrue(resp["result"]["isError"])
        self.assertIn("policy", resp["result"]["content"][0]["text"].lower())

    def test_agent_budget_tool_returns_compact_json_and_planned_assessment(self) -> None:
        fake_usage = {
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
                                    "remaining_fraction": 0.80,
                                    "reset_time": "2026-12-07T19:00:00Z",
                                }
                            ],
                        }
                    ]
                },
            },
        }
        fake_hourly = {
            "entries": [
                {
                    "hour": "2026-12-07 15:00",
                    "models": ["gemini-4-neon"],
                    "input": 2_000_000,
                    "output": 50_000,
                    "cacheRead": 20_000_000,
                    "cacheWrite": 0,
                    "cost": 20.0,
                }
            ]
        }
        fake_models = {
            "entries": [
                {
                    "client": "antigravity-cli",
                    "sessionId": "sess-abc",
                    "model": "gemini-4-neon",
                    "provider": "google",
                    "input": 200_000,
                    "output": 5_000,
                    "cacheRead": 2_000_000,
                    "cacheWrite": 0,
                    "reasoning": 5_000,
                    "messageCount": 10,
                    "cost": 2.0,
                }
            ]
        }

        def fake_tokscale(subcommand: str, extra_args=(), expect_json=True, timeout=25.0):
            return fake_hourly if subcommand == "hourly" else fake_models

        with tempfile.TemporaryDirectory() as tmp:
            server = mcp_server.TokscaleMcpServer(
                data_dir=Path(tmp),
                now_fn=lambda: datetime(2026, 12, 7, 15, 30, 0, tzinfo=timezone.utc),
                local_tz=timezone.utc,
            )
            with mock.patch("budget_core.fetch_agy_usage", return_value=fake_usage), mock.patch(
                "budget_core.run_tokscale_safe", side_effect=fake_tokscale
            ):
                resp = server.handle_request(
                    {
                        "jsonrpc": "2.0",
                        "id": 6,
                        "method": "tools/call",
                        "params": {
                            "name": "tokscale_agent_budget",
                            "arguments": {
                                "conversation_id": "sess-abc",
                                "model_group": "gemini",
                                "planned_turns": 20,
                                "planned_subagents": 2,
                            },
                        },
                    }
                )
        assert resp is not None
        self.assertFalse(resp["result"]["isError"])
        data = json.loads(resp["result"]["content"][0]["text"])
        self.assertEqual(data["active_model_group"], "gemini")
        self.assertEqual(data["budget_mode"], "normal")
        self.assertTrue(data["guidance"]["can_fan_out_subagents"])
        self.assertIsNotNone(data["planned_task_assessment"])
        self.assertTrue(data["planned_task_assessment"]["fits_in_remaining_5h"])

    def test_report_tool_light_format_strips_ansi_escape_codes(self) -> None:
        ansi_table = "\x1b[36mToken Usage Report\x1b[0m\n\x1b[90m┌──┐\x1b[0m\n\x1b[32m$12.34\x1b[0m"
        with tempfile.TemporaryDirectory() as tmp:
            server = mcp_server.TokscaleMcpServer(data_dir=Path(tmp))
            with mock.patch("budget_core.run_tokscale_safe", return_value=ansi_table):
                resp = server.handle_request(
                    {
                        "jsonrpc": "2.0",
                        "id": 7,
                        "method": "tools/call",
                        "params": {
                            "name": "tokscale_report",
                            "arguments": {"view": "models", "period": "today", "format": "light"},
                        },
                    }
                )
        assert resp is not None
        self.assertFalse(resp["result"]["isError"])
        text = resp["result"]["content"][0]["text"]
        self.assertNotIn("\x1b[", text)
        self.assertIn("Token Usage Report", text)
        self.assertIn("$12.34", text)


if __name__ == "__main__":
    unittest.main()
