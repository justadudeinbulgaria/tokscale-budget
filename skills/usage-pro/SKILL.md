---
name: usage-pro
description: >-
  Use when the user runs /usage-pro or asks for an enhanced /usage panel,
  visual quota bars, burn-rate sparkline, what-if savings, top sessions
  today, or asks to customize or patch the built-in /usage window.
---

# Usage Pro (`/usage-pro`) — Visual Quota & Budget Dashboard

Policy-compliant enhanced `/usage` panel powered by official `agy usage --json` and local `tokscale`.

## Policy Boundary (Non-Negotiable)

Never attempt to inspect, patch, or modify the `agy` binary to alter the built-in `/usage` overlay. Modifying the Antigravity runtime violates the Google Antigravity Terms of Service. Instead, provide this `/usage-pro` panel inside chat and point the user to `agy-usage --watch` for a live auto-refreshing terminal panel.

Never invoke `tokscale usage` or `tokscale antigravity sync`.

## Fast Execution Recipe

1. **Preferred — Run the bundled dashboard script directly (one shot, exact visual layout):**
   ```sh
   python3 ~/.gemini/config/plugins/tokscale-budget/scripts/usage_dashboard.py --no-color
   ```
   *(Pass `--conversation-id <id>` if the active conversation ID is known, or `--group gemini|3p` to filter.)*
   Present the rendered panel verbatim inside a fenced `text` code block so progress bars, sparklines, and alignment render cleanly.

2. **Alternative — Call MCP tools (`tokscale-budget_tokscale`):**
   - Call `tokscale_quota_forecast` (includes progress bars, local reset clocks, burn-rate sparkline, tokens/turns left, and What-If Quota Stretch scenarios).
   - Optionally call `tokscale_current_session` with `include_all_today: true` for deeper session metrics.

3. **Always mention the live auto-refresh option when the user wants a persistent `/usage` window:**
   ```sh
   agy-usage --watch
   ```
   *(Supports `r` to refresh, `q` to quit, `--interval 15`, and `--ascii` on minimal terminals.)*
