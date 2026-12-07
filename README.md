# Tokscale Budget for Antigravity CLI (`agy`)

Policy-compliant [`tokscale`](https://github.com/junhoyeo/tokscale) integration for **Google Antigravity CLI (`agy`)** with:

- **Live TUI Status Line** — shows current session tokens, cache-hit %, estimated cost, 5h & weekly quota remaining, reset countdown, runout-before-reset warning, and empirical tokens/turns left (~30ms render time, zero TUI lag).
- **Zero-Dependency Stdio MCP Server** — gives the Antigravity agent direct tools to inspect the active session, forecast quota exhaustion, and run local `tokscale` reports.
- **`/tokscale` Slash Skill** — one-command access to session analytics and quota forecasting inside `agy`.
- **Zero-Token Low-Quota Hook (`PostInvocation`)** — emits a user-only inline warning (`metadata.user_markdown` with empty `systemMessage`, costing **0 model tokens**) when your active burn rate is pacing to exhaust quota before reset.

```text
tokscale │ Sess 9.6M (97% cache, $3.50) │ 5h 88.5% (rst 3h 25m · SAFE ~64% · ~749.8M tok · ~5258t) │ Wk 96.1%
```

---

## Why This Integration Is Terms-of-Service Compliant

Google Antigravity's [Terms of Service](https://antigravity.google/terms) permit running the unmodified Antigravity CLI through its supported customization interfaces (`statusLine`, MCP servers, skills, hooks, plugins, and `agy usage --json`), while prohibiting third-party tools from extracting or reusing Antigravity OAuth credentials outside the official runtime.

Some built-in `tokscale` subcommands (`tokscale usage` and `tokscale antigravity sync`) probe internal loopback language-server RPCs or fall back to reading Antigravity's OAuth token to call Google endpoints directly.

**`tokscale-budget` enforces a strict code-level allowlist (`PolicyViolationError`)**:
- **Local analytics only**: invokes `npx --yes tokscale@latest` (or a global `tokscale` binary) strictly with `--offline --no-spinner --client antigravity-cli` on read-only local subcommands (`models`, `hourly`, `monthly`, `time-metrics`, `clients`), which read `~/.gemini/antigravity-cli/conversations/*.db` directly.
- **Official quota only**: reads quota and reset timestamps exclusively from Antigravity's official `agy usage --json` command and the JSON payload piped by `agy` into `statusLine`.
- **Never** runs `tokscale usage`, `tokscale antigravity sync`, or touches OAuth tokens / Keychain / loopback RPCs.

---

## Prerequisites

- **Antigravity CLI (`agy`)** `v1.5.22+` (for `agy usage --json` and `statusLine`)
- **Python** `3.9+` (stdlib only — no `pip install` needed)
- **Node.js / `npx`** (for `npx tokscale@latest`; optional `npm i -g tokscale` for even faster refreshes)

---

## Installation

### 1. Install the Antigravity Plugin

```bash
agy plugin install https://github.com/justadudeinbulgaria/tokscale-budget
```

Verify installation:

```bash
agy plugin list
```

You should see `tokscale-budget` enabled with **1 skill, 1 MCP server, 1 hook**.

### 2. Enable the Live Status Line (Recommended)

Run inside `agy`:

```text
/statusline ~/.gemini/config/plugins/tokscale-budget/scripts/statusline.sh
```

Or add it to `~/.gemini/antigravity-cli/settings.json` with `"stack_with_default": true` so it appears directly below Antigravity's built-in status bar:

```json
{
  "statusLine": {
    "type": "command",
    "command": "~/.gemini/config/plugins/tokscale-budget/scripts/statusline.sh",
    "stack_with_default": true
  }
}
```

Restart `agy` (or run `/skills reload`) to activate all components in your session.

---

## Usage

### Slash Commands (`/tokscale`)

Inside `agy`, invoke:
- `/tokscale` or `/tokscale forecast` — full quota & token runout forecast
- `/tokscale session` — current session token, cache-hit, reasoning, and cost breakdown
- `/tokscale today` / `/tokscale week` / `/tokscale hourly` — safe local `tokscale` reports

### MCP Tools (`tokscale-budget_tokscale`)

| Tool | Purpose |
| :--- | :--- |
| `tokscale_current_session` | Inspects the active Antigravity CLI session via `tokscale --offline --client antigravity-cli models --group-by session,model --json`. |
| `tokscale_quota_forecast` | Calls `agy usage --json`, joins with local snapshot history & `tokscale hourly`, predicts exhaustion vs. reset, and estimates remaining tokens, USD-equivalent pool, and turns left. |
| `tokscale_report` | Runs allowlisted local `tokscale` views (`models`, `hourly`, `monthly`, `time-metrics`) in `--light` or `--json`. |

### Interactive TUI (Side Terminal)

Because `agy` owns the active terminal TTY, run `tokscale`'s full Ratatui dashboard in a separate terminal or `tmux` pane:

```bash
npx tokscale@latest --offline --client antigravity-cli
```

*(Avoid the TUI's **Usage** tab to keep usage strictly off `tokscale`'s Antigravity RPC/OAuth path.)*

---

## How Forecasting Works

Antigravity meters `5h` and `weekly` quota **proportionally to token cost** per model group (`Gemini Models` vs. `Claude and GPT models`) rather than using a fixed token cap.

1. **Burn Rate & Runout Prediction**:
   - Records throttled local snapshots to `~/.gemini/antigravity-cli/tokscale-budget/snapshots.jsonl`.
   - Computes active burn rate (`%/hr`, excluding idle gaps `> 15m`) from recent live snapshots when available, falling back to window-average pace on cold start.
   - Compares predicted time-to-exhaustion against `reset_time` to report **SAFE**, **WARNING**, or **CRITICAL / RUNOUT**, plus your **safe max burn pace** (`remaining% / hours_until_reset`).
   - Applies an early-window guard on `weekly` buckets (`< 12h` elapsed and `< 15%` used) to show continuous active coding hours left instead of false-alarming on Day 1.
2. **Empirical Tokens & Turns Left**:
   - Calibrates implied pool USD and tokens-per-quota-fraction from account-wide `tokscale hourly` totals in the active window (capturing concurrent sessions and subagents sharing the same model-group quota), then projects **total tokens**, **fresh (non-cached) tokens**, and **similar turns left** at your current session's pace.
3. **Zero-Lag Status Line**:
   - `statusline.py` renders in ~30ms from `stdin` JSON + local cache, and spawns at most one lockfile-guarded detached background worker to refresh `tokscale_cache.json` when stale (`> 60s`).

### Configuration Environment Variables

| Variable | Description |
| :--- | :--- |
| `TOKSCALE_CMD` | Override the `tokscale` command (defaults to global `tokscale` if on `PATH`, else `npx --yes tokscale@latest`). |
| `TOKSCALE_BUDGET_DATA_DIR` | Override where `snapshots.jsonl`, `tokscale_cache.json`, and `alert_state.json` are stored (default: `~/.gemini/antigravity-cli/tokscale-budget`). |

---

## Development & Tests

```bash
# Run the full unit test suite (23 tests, Python stdlib only)
python3 -m unittest discover -s tests -v

# Validate the plugin manifest, MCP config, hooks, and skill
agy plugin validate --strict .
```

## License

[MIT](LICENSE)
