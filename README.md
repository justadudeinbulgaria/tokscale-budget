# Tokscale Budget for Antigravity CLI (`agy`)

Policy-compliant [`tokscale`](https://github.com/junhoyeo/tokscale) integration and upgraded `/usage` dashboard for **Google Antigravity CLI (`agy`)** across **macOS, Linux, WSL, and Windows**:

- **Upgraded `/usage` Experience (`/usage-pro` & `agy-usage --watch`)** — visual progress bars for `5h` and `weekly` quotas per model group, local-timezone reset clocks, burn-rate trend sparklines (`▂▁▂▃█`), active-pace runout prediction, empirical remaining tokens/USD/turns, **What-If Quota Stretch** (`/compact`, `/effort`, lighter model), active session card, and top sessions today.
- **Live TUI Status Line (`statusLine`)** — ~30ms footer stacked directly below `agy`'s built-in status bar with mini quota progress bar, cache-hit %, session cost, and runout warnings.
- **Optional Dynamic Terminal Window Title (`title`)** — shows live agent state, project name, `5h` quota/runout status, and cost in your terminal tab even when unfocused.
- **Zero-Dependency Stdio MCP Server** — exposes `tokscale_current_session`, `tokscale_quota_forecast`, `tokscale_agent_budget` (compact model self-query + task affordability check), and `tokscale_report` directly to the agent.
- **Model Quota-Awareness Skill (`quota-awareness`) & Predictive Hook (`PostInvocation`)** — lets the agent self-check remaining quota and predicted runout ETA before fanning out subagents or long loops, and stays silent (0 tokens) while safe while injecting a compact ~35-token predictive alert to both user and model if pacing to run out before reset (`TOKSCALE_HOOK_NOTIFY_MODEL=0` to keep user-only).
- **Root / Administrator-Aware Automated Installers** — one-command installers for macOS, Linux, WSL (`install.sh`), and Windows (`install.ps1`).

```text
tokscale │ Sess 9.6M (97% cache, $3.50) │ 5h [███████░] 88.5% (rst 3h 25m · SAFE ~64% · ~749.8M tok · ~5258t) │ Wk 96.1%
```

```text
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
  ANTIGRAVITY /usage+  ·  Tokscale Budget & Runout Forecast   (2026-12-07 22:13:48)
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

 Gemini Models  (Gemini 4 Neon, Carbon, Hydrogen, Orchestrator)
──────────────────────────────────────────────────────────────────────────────────────
  5h     [███████████████████░░░]  87.0% left  [SAFE]  resets Dec 08 02:19 (4h 05m)
         Pace: 9.23%/hr (safe max 21.27%/hr)  trend ▂▁▁▁▂▁▂▃▂▂▁█  |  SAFE (~49% projected at reset)
         Est Left (high conf): ~269.8M total (~16.3M fresh) tok  ·  ~$111 eq (pool ~$128)  ·  ~1,454 similar turns
  weekly [███████████████████░░░]  86.3% left  [SAFE]  resets Dec 14 16:19 (6d 18h)
         Pace: 2.86%/hr (safe max 0.53%/hr)  trend ▅▄▂▃█▂▁▁▁▁▂▂  |  Early 7d window (~1d 6h active coding left)
```

---

## Automated Installation (macOS / Linux / WSL / Windows)

### Prerequisites
- **Antigravity CLI (`agy`)** `v1.5.22+`
- **Python** `3.9+` (stdlib only — no `pip install` needed)
- **Node.js / `npx`** (for `npx tokscale@latest`, or optional `npm i -g tokscale`)

### macOS, Linux & WSL

```bash
curl -fsSL https://raw.githubusercontent.com/justadudeinbulgaria/tokscale-budget/main/install.sh | bash
```

Or from a local clone with options:

```bash
git clone https://github.com/justadudeinbulgaria/tokscale-budget.git
cd tokscale-budget
./install.sh --with-title        # also enable dynamic terminal window/tab title
./install.sh --dry-run           # preview detected profile & actions without writing
```

**Uninstall (macOS / Linux / WSL):**
```bash
./uninstall.sh                   # keeps snapshot history
./uninstall.sh --purge-data      # also deletes local snapshots & cache
```

### Windows (PowerShell 5.1 & 7+)

```powershell
irm https://raw.githubusercontent.com/justadudeinbulgaria/tokscale-budget/main/install.ps1 | iex
```

Or from a local clone with options:

```powershell
.\install.ps1 -WithTitle
.\install.ps1 -DryRun
```

**Uninstall (Windows):**
```powershell
.\uninstall.ps1
.\uninstall.ps1 -PurgeData
```

### Root / Administrator Privilege Handling

The automated installers actively detect whether `agy` is installed and running as **normal user**, **`sudo`**, **direct `root`**, or **Windows Administrator / UAC** and take specific safety measures:

| Environment | Automatic Behavior & Safety Measures |
| :--- | :--- |
| **macOS / Linux normal user** | Installs into `~/.gemini/config/plugins/tokscale-budget`, backs up & updates `~/.gemini/antigravity-cli/settings.json` (`0600`), installs `agy-usage` shim to `~/.local/bin/agy-usage`. |
| **macOS / Linux via `sudo`** | Detects whether `agy` is configured in `$SUDO_USER`'s home vs root's home. If `$SUDO_USER` owns the active `agy` profile (`--scope auto`), targets `$SUDO_USER` and runs `chown -R` so `~/.gemini` is never locked out by root-owned files. Pass `--scope root` to force root. |
| **macOS / Linux direct `root`** (`/var/root` or `/root`) | Isolates all files strictly inside root's `.gemini/` (`0600` on `settings.json`, `0700` on data dir), never touches normal users' profiles, augments `/opt/homebrew/bin` & `/usr/local/bin` in scripts so `npx`/`node`/`python3` resolve cleanly, and installs `agy-usage` to `/usr/local/bin/agy-usage`. |
| **Windows Standard User** | Installs into `%USERPROFILE%\.gemini\config\plugins\tokscale-budget`, skips the broken `WindowsApps\python3.exe` Store stub, wires `scripts\statusline.cmd` (UTF-8 no-BOM `settings.json`), and installs `agy-usage.cmd` to `%LOCALAPPDATA%\tokscale-budget\bin` (User `PATH`, no UAC required). |
| **Windows Administrator (UAC)** | Detects UAC account switching (e.g. `C:\Users\Administrator` vs `C:\Users\<dev>` where `.gemini\antigravity-cli` lives), grants explicit NTFS access via `icacls` when targeting another user (`-TargetUser <name>`), and can install `agy-usage.cmd` machine-wide into `%ProgramFiles%\tokscale-budget\bin` (`-Scope AllUsers`). |

---

## Why This Integration Is Terms-of-Service Compliant

Google Antigravity's [Terms of Service](https://antigravity.google/terms) permit running the unmodified Antigravity CLI through its supported customization interfaces (`statusLine`, `title`, MCP servers, skills, hooks, plugins, and `agy usage --json`), while prohibiting:
1. Extracting or reusing Antigravity OAuth tokens in third-party software outside the official runtime.
2. Modifying or patching the Antigravity runtime binary (which is why built-in `/usage` is complemented by `/usage-pro` and `agy-usage --watch` instead of patching `agy`).

**`tokscale-budget` enforces a strict code-level allowlist (`PolicyViolationError`)**:
- **Local analytics only**: calls `tokscale` strictly with `--offline --no-spinner --client antigravity-cli` on read-only local subcommands (`models`, `hourly`, `monthly`, `time-metrics`, `clients`), reading `~/.gemini/antigravity-cli/conversations/*.db` directly. Reuses the cached local `npx` binary when available (~200ms) instead of repeating slow npm registry checks.
- **Official quota only**: reads quota and reset timestamps exclusively from Antigravity's official `agy usage --json` command and `statusLine` JSON `stdin`.
- **Never** runs `tokscale usage`, `tokscale antigravity sync`, or touches OAuth tokens, Keychain, or loopback RPCs.

---

## Usage

### Inside Antigravity CLI (`agy`)
- `/usage-pro` — renders the full visual quota panel (progress bars, local reset clocks, burn-rate sparkline, tokens/turns left, What-If Quota Stretch, active session, top sessions today)
- `/quota-awareness` *(also auto-triggered by the agent before expensive fan-outs)* — queries compact remaining quota + runout prediction via `tokscale_agent_budget` and adapts subagent/token pacing (`normal` / `conserve` / `minimal` / `stop_and_notify`)
- `/tokscale` or `/tokscale forecast` — structured quota & token runout forecast
- `/tokscale session` — current session tokens, cache hit %, reasoning tokens, and cost
- `/tokscale today` / `/tokscale week` / `/tokscale hourly` — safe local `tokscale` tables
- `/statusline` / `/title` — toggle the live footer or dynamic window title

### Live Auto-Refreshing `/usage` Dashboard (Side Terminal / `tmux` Pane)

```bash
agy-usage --watch                # live auto-refreshing panel (r = refresh, q = quit)
agy-usage                        # single snapshot
agy-usage --group gemini --ascii # filter model group / ASCII-only bars
agy-usage --json                 # machine-readable JSON forecast
```

### Interactive `tokscale` TUI (Side Terminal)

```bash
npx tokscale@latest --offline --client antigravity-cli
```

*(Avoid the TUI's **Usage** tab to keep usage strictly off `tokscale`'s Antigravity RPC/OAuth path.)*

### MCP Tools (`tokscale-budget_tokscale`)

| Tool | Purpose |
| :--- | :--- |
| `tokscale_current_session` | Current Antigravity CLI session tokens, fresh tokens, cache hit %, reasoning, and cost. |
| `tokscale_quota_forecast` | Official `agy usage --json` + local snapshot burn rate + visual bars + local reset clocks + burn sparkline + What-If Quota Stretch. |
| `tokscale_agent_budget` | Compact low-token JSON for the agent itself: remaining quota, burn rate, predicted runout ETA, `budget_mode` directives, and `planned_turns` / `planned_subagents` affordability assessment. |
| `tokscale_report` | Allowlisted local `tokscale` views (`models`, `hourly`, `monthly`, `time-metrics`) in `--light` or `--json`. |

### Configuration Environment Variables

| Variable | Description |
| :--- | :--- |
| `TOKSCALE_CMD` | Override the `tokscale` executable (auto-detects global `tokscale`, then cached `npx` binary, else `npx --yes tokscale@latest`). |
| `TOKSCALE_FORCE_NPX` | Set to `1` to bypass cached `_npx` binary resolution and always invoke `npx --yes tokscale@latest`. |
| `TOKSCALE_STATUSLINE_BAR` | Set to `0` to hide the mini quota progress bar in `statusLine`. |
| `TOKSCALE_HOOK_NOTIFY_MODEL` | Set to `0` to mute model-visible predictive runout messages in `PostInvocation` (keeps user-only `user_markdown` banner at 0 model tokens). |
| `TOKSCALE_BUDGET_DATA_DIR` | Override local snapshot/cache directory (default: `~/.gemini/antigravity-cli/tokscale-budget`). |

---

## Development & Tests

```bash
# Run the full unit + installer test suite (Python stdlib only)
python3 -m unittest discover -s tests -v

# Validate the plugin manifest, MCP config, hooks, and skills
agy plugin validate --strict .
```

## License

[MIT](LICENSE)
