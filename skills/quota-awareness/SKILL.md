---
name: quota-awareness
description: >-
  Use before starting expensive multi-step refactors, fanning out multiple
  subagents or workflows, running long autonomous loops, or whenever the
  agent needs to query remaining 5h or weekly quota, check predicted token
  exhaustion before reset, or decide whether to conserve budget.
---

# Quota Awareness (Model Self-Query & Budget Pacing)

Enables the agent to inspect its own remaining Antigravity quota, burn rate, predicted runout ETA, and estimated tokens/turns left before committing to expensive work.

## Policy Rule

Never invoke `tokscale usage` or `tokscale antigravity sync`. Always use the bundled `tokscale_agent_budget` MCP tool (or the local JSON CLI fallback below).

## How to Query Your Remaining Budget

### 1. Preferred — Call `tokscale_agent_budget` (`tokscale-budget_tokscale` MCP server)

Call `tokscale_agent_budget` once (compact, low-token JSON; no need to also call `tokscale_current_session` or `tokscale_quota_forecast`):

```json
{
  "planned_turns": 40,
  "planned_subagents": 4
}
```

Pass `planned_turns` and `planned_subagents` whenever you are about to start a multi-step plan or fan out subagents. The response includes:
- `budget_mode`: `"normal"` | `"conserve"` | `"minimal"` | `"stop_and_notify"`
- `active_5h` & `active_weekly`: `remaining_pct`, `reset_in_human`, `burn_rate_pct_per_hour`, `safe_max_burn_pct_per_hour`, `will_run_out_before_reset`, `time_to_exhaustion_human`, `estimated_total_tokens_remaining`, `estimated_fresh_tokens_remaining`, `estimated_turns_remaining`, `confidence`
- `guidance`: `can_fan_out_subagents`, `recommended_subagent_model`, `recommend_compact`, `action_summary`
- `planned_task_assessment`: `estimated_quota_pct_needed`, `estimated_remaining_after_pct`, `fits_in_remaining_5h`, `recommendation`

### 2. Fallback CLI Command (If MCP Is Unavailable)

```sh
python3 ~/.gemini/config/plugins/tokscale-budget/scripts/usage_dashboard.py --json
```

## Budget-Mode Execution Matrix

Adapt your execution plan directly from `budget_mode`, `guidance`, and `planned_task_assessment`:

| `budget_mode` | Subagent Policy | Execution & Token Strategy |
| :--- | :--- | :--- |
| **`normal`** | Follow `planned_task_assessment.fits_in_remaining_5h`; `inherit` model is fine | Proceed normally. |
| **`conserve`** | Avoid wide fan-outs; pass `Model: "flash"` (or `"flash_lite"`) for research/mechanical subagents | Batch file reads and shell checks; skip speculative exploration; suggest `/compact` at natural milestones. |
| **`minimal`** | **Do NOT fan out parallel subagents** (`can_fan_out_subagents: false`); if one helper is unavoidable, use `"flash_lite"` | Work sequentially inline to reuse prompt cache; scope to the highest-priority batch; checkpoint cleanly after each milestone; inform the user of predicted runout ETA vs. reset time and suggest `/compact` or lower `/effort`. |
| **`stop_and_notify`** | Spawn no subagents | Pause non-essential work immediately, report exact reset time, and ask the user whether to wait or switch model group. |

## Responding to `[tokscale-budget predictive alert]` System Messages

If a `PostInvocation` hook injects a `[tokscale-budget predictive alert]` system message mid-turn, treat it as an active transition to `conserve` or `minimal` mode immediately: halt further subagent fan-out, finish or checkpoint the current atomic step cleanly, and surface the predicted runout ETA and reset time to the user.
