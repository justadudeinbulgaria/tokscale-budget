---
name: tokscale
description: >-
  Use when the user runs /tokscale or asks about current Antigravity CLI
  session tokens, cache hit rate, estimated cost, remaining 5h or weekly
  quota, reset countdown, burn rate, or whether they will run out of tokens
  before reset.
---

# Tokscale Budget & Quota Forecast

Policy-compliant local `tokscale` analytics and Antigravity CLI quota runout prediction.

## Core Policy Rule (Non-Negotiable)

Never use `tokscale` commands that probe Antigravity's internal RPCs or read Antigravity OAuth tokens.

| Forbidden Command | Why It Violates Policy / Breaks CLI | Safe Replacement |
| :--- | :--- | :--- |
| `tokscale usage` (or TUI **Usage** tab) | Probes loopback Connect-RPC ports and falls back to reading `antigravity-oauth-token` / Keychain to call internal Google Code Assist endpoints directly | `tokscale_quota_forecast` MCP tool or official `agy usage --json` |
| `tokscale antigravity sync` / `status` | Scans running Antigravity processes for `--csrf_token` and calls internal language server RPCs; unnecessary for CLI | `tokscale --offline --no-spinner ... --client antigravity-cli` (reads local SQLite directly) |
| Bare `npx tokscale@latest` inside `agy` | Launches an interactive full-screen Ratatui TUI that conflicts with `agy`'s TTY | Use `--light` or `--json --no-spinner`, or tell the user to run it in a separate terminal |

## Preferred Workflow (Use Bundled MCP Tools First)

When the `tokscale-budget` MCP server is active, call its tools directly instead of assembling shell pipelines:

| User Request | MCP Tool | Key Arguments |
| :--- | :--- | :--- |
| Current session tokens / cost / cache hit (`/tokscale session`) | `tokscale_current_session` | `conversation_id` (pass current conversation ID if known; auto-detects latest if omitted), `include_all_today: true` |
| Remaining quota, burn rate, tokens left, runout before reset (`/tokscale` or `/tokscale forecast`) | `tokscale_quota_forecast` | `conversation_id`, `model_group: "all"` (`"gemini"` or `"3p"`) |
| Daily/weekly/hourly/model breakdown (`/tokscale today`, `/tokscale week`, `/tokscale hourly`) | `tokscale_report` | `view: "models" \| "hourly" \| "monthly" \| "time-metrics"`, `period: "today" \| "yesterday" \| "week" \| "month"`, `format: "light" \| "json"` |

## Fallback CLI Commands (If MCP Server Is Not Connected)

Only run these exact policy-safe commands:

```sh
# 1. Official Antigravity quota and reset timestamps (v1.5.22+)
agy usage --json

# 2. Current session breakdown from local Antigravity CLI SQLite DBs
npx --yes tokscale@latest --offline --no-spinner models --client antigravity-cli --group-by session,model --json --today

# 3. Hourly local usage for cold-start window calibration
npx --yes tokscale@latest --offline --no-spinner hourly --client antigravity-cli --json --week

# 4. Human-readable table (non-interactive)
npx --yes tokscale@latest --offline --no-spinner models --client antigravity-cli --light --today
```

## Response Shape

When answering `/tokscale` or quota questions, present:
1. **Current Session**: total tokens, fresh (non-cached) tokens, cache hit %, message count, and estimated USD cost.
2. **Quota & Reset Status**: `5h` and `weekly` remaining `%` and time until reset for the active model group.
3. **Runout Prediction**: explicit **SAFE** vs. **WILL RUN OUT BEFORE RESET** verdict, active burn rate (`%/hr`) vs. safe max pace, and predicted exhaustion ETA.
4. **Estimated Tokens & Turns Left**: empirical total & fresh tokens remaining plus estimated similar turns left (note confidence level and that Antigravity meters quota proportionally to token cost).
5. **Actionable Levers (when warning/critical)**: suggest `/compact`, lowering `/effort`, or switching to a lighter model in the same group.
6. **Interactive TUI Tip (if requested)**: tell the user to run `npx tokscale@latest --offline --client antigravity-cli` in a separate terminal pane (avoiding the **Usage** tab).

## Red Flags — STOP

- Running `tokscale usage` "just to compare" → **STOP**. Use `agy usage --json`.
- Running `tokscale antigravity sync` "to get fresher data" → **STOP**. Antigravity CLI databases are read directly via `--client antigravity-cli`.
- Running bare `npx tokscale@latest` in `run_command` → **STOP**. Always pass `--offline --no-spinner` plus `--json` or `--light`.
