from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone, tzinfo
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

SAFE_TOKSCALE_SUBCOMMANDS = frozenset({"models", "hourly", "monthly", "time-metrics", "clients"})
EXTRA_PATH_DIRS = ("/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin")
WINDOW_SECONDS = {
    "5h": 5 * 3600,
    "weekly": 7 * 86400,
}
WIN_CREATE_NO_WINDOW = 0x08000000
WIN_DETACHED_PROCESS = 0x00000008
WIN_CREATE_NEW_PROCESS_GROUP = 0x00000200
SPARKLINE_CHARS = "▁▂▃▄▅▆▇█"
ASCII_SPARK_CHARS = "._-:=+*#"
ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")


def strip_ansi(text: str) -> str:
    return ANSI_ESCAPE_RE.sub("", text)


class PolicyViolationError(ValueError):
    """Raised if code attempts to invoke a policy-unsafe tokscale subcommand."""


def detached_popen_kwargs(os_name: Optional[str] = None) -> Dict[str, Any]:
    target_os = os_name if os_name is not None else os.name
    if target_os == "nt":
        return {
            "creationflags": (
                WIN_CREATE_NO_WINDOW | WIN_DETACHED_PROCESS | WIN_CREATE_NEW_PROCESS_GROUP
            )
        }
    return {"start_new_session": True}


def _run_subprocess_kwargs() -> Dict[str, Any]:
    if os.name == "nt":
        return {"creationflags": WIN_CREATE_NO_WINDOW}
    return {}


def get_augmented_path(env_path: Optional[str] = None) -> str:
    base = env_path if env_path is not None else os.environ.get("PATH", "")
    parts = [p for p in base.split(os.pathsep) if p]
    home = Path.home()
    candidates: List[str] = [str(home / ".gemini" / "antigravity-cli" / "bin")]
    if os.name == "nt":
        appdata = os.environ.get("APPDATA", "")
        localappdata = os.environ.get("LOCALAPPDATA", "")
        progfiles = os.environ.get("ProgramFiles", r"C:\Program Files")
        if appdata:
            candidates.append(str(Path(appdata) / "npm"))
        if localappdata:
            candidates.append(str(Path(localappdata) / "Programs" / "nodejs"))
            candidates.append(str(Path(localappdata) / "tokscale-budget" / "bin"))
        if progfiles:
            candidates.append(str(Path(progfiles) / "nodejs"))
    else:
        candidates.extend([str(home / ".local" / "bin"), *EXTRA_PATH_DIRS])
    for candidate in candidates:
        if candidate and candidate not in parts and Path(candidate).is_dir():
            parts.append(candidate)
    return os.pathsep.join(parts)


def resolve_executable(name: str) -> Optional[str]:
    return shutil.which(name, path=get_augmented_path())


def get_data_dir() -> Path:
    override = os.environ.get("TOKSCALE_BUDGET_DATA_DIR", "").strip()
    if override:
        path = Path(override).expanduser()
    else:
        app_dir = os.environ.get("ANTIGRAVITY_APP_DATA_DIR", "").strip()
        base = Path(app_dir).expanduser() if app_dir else (Path.home() / ".gemini" / "antigravity-cli")
        path = base / "tokscale-budget"
    path.mkdir(parents=True, exist_ok=True)
    return path


def get_conversations_dir() -> Path:
    app_dir = os.environ.get("ANTIGRAVITY_APP_DATA_DIR", "").strip()
    base = Path(app_dir).expanduser() if app_dir else (Path.home() / ".gemini" / "antigravity-cli")
    return base / "conversations"


def detect_latest_conversation_id() -> Optional[str]:
    conv_dir = get_conversations_dir()
    if not conv_dir.is_dir():
        return None
    latest_path: Optional[Path] = None
    latest_mtime = -1.0
    try:
        for entry in conv_dir.iterdir():
            if entry.suffix == ".db" and entry.is_file():
                mtime = entry.stat().st_mtime
                if mtime > latest_mtime:
                    latest_mtime = mtime
                    latest_path = entry
    except OSError:
        return None
    return latest_path.stem if latest_path else None


def find_cached_npx_tokscale(home_dir: Optional[Path] = None) -> Optional[str]:
    home = home_dir or Path.home()
    roots: List[Path] = [home / ".npm" / "_npx"]
    if os.name == "nt":
        localappdata = os.environ.get("LOCALAPPDATA", "")
        if localappdata:
            roots.insert(0, Path(localappdata) / "npm-cache" / "_npx")
    npm_cache = os.environ.get("npm_config_cache", "").strip()
    if npm_cache:
        roots.insert(0, Path(npm_cache) / "_npx")

    bin_names = ("tokscale.cmd", "tokscale.exe", "tokscale") if os.name == "nt" else ("tokscale",)
    best_path: Optional[Path] = None
    best_mtime = -1.0
    for root in roots:
        if not root.is_dir():
            continue
        try:
            for entry in root.iterdir():
                bin_dir = entry / "node_modules" / ".bin"
                if not bin_dir.is_dir():
                    continue
                for bname in bin_names:
                    cand = bin_dir / bname
                    if cand.is_file():
                        mtime = cand.stat().st_mtime
                        if mtime > best_mtime:
                            best_mtime = mtime
                            best_path = cand
        except OSError:
            continue
    return str(best_path) if best_path else None


def build_tokscale_base_cmd() -> List[str]:
    override = os.environ.get("TOKSCALE_CMD", "").strip()
    if override:
        return shlex.split(override)
    tokscale_bin = resolve_executable("tokscale")
    if tokscale_bin:
        return [tokscale_bin]
    if os.environ.get("TOKSCALE_FORCE_NPX", "").strip() != "1":
        cached = find_cached_npx_tokscale()
        if cached:
            return [cached]
    npx_bin = resolve_executable("npx") or "npx"
    return [npx_bin, "--yes", "tokscale@latest"]


def build_safe_tokscale_args(subcommand: str, extra_args: Sequence[str] = ()) -> List[str]:
    if subcommand not in SAFE_TOKSCALE_SUBCOMMANDS:
        raise PolicyViolationError(
            f"Subcommand '{subcommand}' is disallowed by policy; "
            f"only local read-only subcommands {sorted(SAFE_TOKSCALE_SUBCOMMANDS)} are permitted."
        )
    cleaned_extra = list(extra_args)
    args: List[str] = ["--offline", "--no-spinner", subcommand]
    if subcommand != "clients":
        args.extend(["--client", "antigravity-cli"])
    args.extend(cleaned_extra)
    return args


def parse_json_stdout(raw: str) -> Any:
    text = raw.strip()
    if not text:
        raise ValueError("Empty stdout when expecting JSON")
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    decoder = json.JSONDecoder()
    for idx, ch in enumerate(text):
        if ch in "{[":
            try:
                obj, _ = decoder.raw_decode(text, idx)
                return obj
            except json.JSONDecodeError:
                continue
    raise ValueError(f"Could not find valid JSON in output: {text[:200]!r}")


def run_tokscale_safe(
    subcommand: str,
    extra_args: Sequence[str] = (),
    expect_json: bool = True,
    timeout: float = 25.0,
) -> Any:
    cmd = build_tokscale_base_cmd() + build_safe_tokscale_args(subcommand, extra_args)
    env = dict(os.environ)
    env["PATH"] = get_augmented_path(env.get("PATH"))
    if not expect_json:
        env["NO_COLOR"] = "1"
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=timeout,
        env=env,
        check=False,
        **_run_subprocess_kwargs(),
    )
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout).strip()
        raise RuntimeError(f"tokscale exited with {proc.returncode}: {err[:300]}")
    if expect_json:
        return parse_json_stdout(proc.stdout)
    return proc.stdout.strip()


def fetch_agy_usage(timeout: float = 15.0) -> Dict[str, Any]:
    agy_bin = resolve_executable("agy") or "agy"
    env = dict(os.environ)
    env["PATH"] = get_augmented_path(env.get("PATH"))
    proc = subprocess.run(
        [agy_bin, "usage", "--json"],
        capture_output=True,
        text=True,
        timeout=timeout,
        env=env,
        check=False,
        **_run_subprocess_kwargs(),
    )
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout).strip()
        raise RuntimeError(f"agy usage --json exited with {proc.returncode}: {err[:300]}")
    data = parse_json_stdout(proc.stdout)
    if not isinstance(data, dict) or data.get("status") != "SUCCESS":
        raise RuntimeError(f"Unexpected agy usage response: {str(data)[:300]}")
    return data


def classify_model_group(model_name: Optional[str], provider: Optional[str] = None) -> Optional[str]:
    text = (model_name or "").lower()
    prov = (provider or "").lower()
    if any(k in text for k in ("gemini", "orchestrator", "neon", "carbon", "hydrogen", "argon", "flash")):
        return "gemini"
    if any(k in text for k in ("claude", "opus", "sonnet", "haiku", "gpt", "o1", "o3", "o4", "3p")):
        return "3p"
    if prov in ("google", "google-vertex", "vertex"):
        return "gemini"
    if prov in ("anthropic", "openai"):
        return "3p"
    return None


def classify_bucket_group(bucket_id: str, group_name: str = "") -> str:
    bid = bucket_id.lower()
    gname = group_name.lower()
    if bid.startswith("gemini") or "gemini" in gname:
        return "gemini"
    if bid.startswith("3p") or "claude" in gname or "gpt" in gname:
        return "3p"
    return bid.split("-")[0] if "-" in bid else "unknown"


def normalize_agy_usage_buckets(usage_payload: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], str]:
    cmd = usage_payload.get("command") or {}
    data = cmd.get("data") or {}
    policy_note = str(data.get("description") or "")
    buckets: List[Dict[str, Any]] = []
    for group in data.get("groups") or []:
        gname = str(group.get("name") or "")
        gdesc = str(group.get("description") or "")
        for b in group.get("buckets") or []:
            bid = str(b.get("id") or "")
            window = str(b.get("window") or ("5h" if "5h" in bid else "weekly"))
            rem = b.get("remaining_fraction")
            if rem is None:
                continue
            buckets.append(
                {
                    "id": bid,
                    "group_name": gname,
                    "group_description": gdesc,
                    "model_group": classify_bucket_group(bid, gname),
                    "name": str(b.get("name") or bid),
                    "window": window,
                    "remaining_fraction": max(0.0, min(1.0, float(rem))),
                    "reset_time": str(b.get("reset_time") or ""),
                    "description": str(b.get("description") or ""),
                }
            )
    return buckets, policy_note


def normalize_statusline_quota(quota_map: Dict[str, Any]) -> List[Dict[str, Any]]:
    buckets: List[Dict[str, Any]] = []
    for bid, info in (quota_map or {}).items():
        if not isinstance(info, dict):
            continue
        rem = info.get("remaining_fraction")
        if rem is None:
            continue
        window = "5h" if "5h" in bid.lower() else "weekly"
        model_group = classify_bucket_group(bid)
        buckets.append(
            {
                "id": bid,
                "group_name": "Gemini Models" if model_group == "gemini" else "Claude and GPT models",
                "model_group": model_group,
                "name": bid,
                "window": window,
                "remaining_fraction": max(0.0, min(1.0, float(rem))),
                "reset_time": str(info.get("reset_time") or ""),
                "reset_in_seconds_hint": info.get("reset_in_seconds"),
            }
        )
    return buckets


def parse_iso_utc(raw: str) -> Optional[datetime]:
    text = (raw or "").strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def parse_reset_time(reset_time_iso: str, now: Optional[datetime] = None) -> Dict[str, Any]:
    now_utc = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    dt = parse_iso_utc(reset_time_iso)
    if dt is None or dt.year < 2020:
        return {
            "is_active": False,
            "reset_dt": None,
            "reset_in_seconds": None,
        }
    delta = max(0, int(round((dt - now_utc).total_seconds())))
    return {
        "is_active": True,
        "reset_dt": dt,
        "reset_in_seconds": delta,
    }


def _atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".tmp.{os.getpid()}")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)
    if os.name != "nt":
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
    last_err: Optional[OSError] = None
    for attempt in range(4):
        try:
            os.replace(tmp, path)
            return
        except PermissionError as exc:
            last_err = exc
            time.sleep(0.05 * (attempt + 1))
    if last_err is not None:
        raise last_err


class SnapshotStore:
    def __init__(self, data_dir: Optional[Path] = None, max_rows: int = 2000) -> None:
        self.data_dir = Path(data_dir) if data_dir else get_data_dir()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.path = self.data_dir / "snapshots.jsonl"
        self.max_rows = max_rows

    def load(self, limit: Optional[int] = None) -> List[Dict[str, Any]]:
        if not self.path.is_file():
            return []
        rows: List[Dict[str, Any]] = []
        try:
            with open(self.path, "r", encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        obj = json.loads(line)
                        if isinstance(obj, dict):
                            rows.append(obj)
                    except json.JSONDecodeError:
                        continue
        except OSError:
            return []
        if limit is not None and len(rows) > limit:
            return rows[-limit:]
        return rows

    def _last_snapshot(self) -> Optional[Dict[str, Any]]:
        rows = self.load(limit=1)
        return rows[-1] if rows else None

    def _quota_changed_significantly(
        self, prev: Dict[str, Any], curr: Dict[str, Any], threshold: float = 0.0005
    ) -> bool:
        prev_b = prev.get("buckets") or {}
        curr_b = curr.get("buckets") or {}
        if set(prev_b.keys()) != set(curr_b.keys()):
            return True
        for bid, info in curr_b.items():
            pinfo = prev_b.get(bid) or {}
            if info.get("reset_time") != pinfo.get("reset_time"):
                return True
            prem = pinfo.get("remaining_fraction")
            crem = info.get("remaining_fraction")
            if prem is None or crem is None:
                return True
            if abs(float(crem) - float(prem)) >= threshold:
                return True
        return False

    def record(self, snapshot: Dict[str, Any], min_interval_s: float = 30.0) -> bool:
        prev = self._last_snapshot()
        ts = float(snapshot.get("ts") or time.time())
        snapshot = dict(snapshot, ts=ts)
        if prev is not None:
            dt = ts - float(prev.get("ts") or 0.0)
            same_conv = prev.get("conversation_id") == snapshot.get("conversation_id")
            if dt < min_interval_s and same_conv and not self._quota_changed_significantly(prev, snapshot):
                return False
        try:
            with open(self.path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(snapshot, separators=(",", ":")) + "\n")
        except OSError:
            return False
        self._compact_if_needed()
        return True

    def _compact_if_needed(self) -> None:
        try:
            if self.path.stat().st_size < 512 * 1024:
                return
            rows = self.load()
            if len(rows) <= self.max_rows:
                return
            keep = rows[-self.max_rows :]
            tmp = self.path.with_suffix(f".tmp.{os.getpid()}")
            with open(tmp, "w", encoding="utf-8") as fh:
                for row in keep:
                    fh.write(json.dumps(row, separators=(",", ":")) + "\n")
            os.replace(tmp, self.path)
        except OSError:
            pass


def summarize_session_entries(
    entries: Sequence[Dict[str, Any]], session_id: str
) -> Optional[Dict[str, Any]]:
    matched = [e for e in entries if str(e.get("sessionId") or "") == session_id]
    if not matched:
        return None
    total_input = 0
    total_output = 0
    total_cache_read = 0
    total_cache_write = 0
    total_reasoning = 0
    total_messages = 0
    total_cost = 0.0
    models: List[Dict[str, Any]] = []
    group_counts: Dict[str, float] = {}

    for e in matched:
        inp = int(e.get("input") or 0)
        out = int(e.get("output") or 0)
        cr = int(e.get("cacheRead") or 0)
        cw = int(e.get("cacheWrite") or 0)
        rs = int(e.get("reasoning") or 0)
        mc = int(e.get("messageCount") or 0)
        cost = float(e.get("cost") or 0.0)
        model = str(e.get("model") or "unknown")
        provider = str(e.get("provider") or "")

        total_input += inp
        total_output += out
        total_cache_read += cr
        total_cache_write += cw
        total_reasoning += rs
        total_messages += mc
        total_cost += cost

        mg = classify_model_group(model, provider)
        if mg:
            group_counts[mg] = group_counts.get(mg, 0.0) + max(cost, 0.0001)

        models.append(
            {
                "model": model,
                "provider": provider,
                "input": inp,
                "output": out,
                "cache_read": cr,
                "cache_write": cw,
                "reasoning": rs,
                "message_count": mc,
                "cost_usd": round(cost, 6),
            }
        )

    fresh_tokens = total_input + total_output + total_cache_write + total_reasoning
    total_tokens = fresh_tokens + total_cache_read
    input_denom = total_input + total_cache_read + total_cache_write
    cache_hit_rate_pct = round((total_cache_read / input_denom) * 100.0, 2) if input_denom > 0 else 0.0
    primary_group = max(group_counts.items(), key=lambda kv: kv[1])[0] if group_counts else None

    return {
        "session_id": session_id,
        "model_group": primary_group,
        "models": models,
        "input": total_input,
        "output": total_output,
        "cache_read": total_cache_read,
        "cache_write": total_cache_write,
        "reasoning": total_reasoning,
        "fresh_tokens": fresh_tokens,
        "total_tokens": total_tokens,
        "cache_hit_rate_pct": cache_hit_rate_pct,
        "message_count": total_messages,
        "cost_usd": round(total_cost, 6),
    }


def _parse_local_hour(hour_str: str, local_tz: tzinfo) -> Optional[datetime]:
    try:
        naive = datetime.strptime(hour_str.strip(), "%Y-%m-%d %H:%M")
        return naive.replace(tzinfo=local_tz).astimezone(timezone.utc)
    except ValueError:
        return None


def _aggregate_hourly_in_window(
    hourly_entries: Sequence[Dict[str, Any]],
    model_group: str,
    window_start: datetime,
    now_utc: datetime,
    local_tz: tzinfo,
) -> Dict[str, Any]:
    cost = 0.0
    total_tokens = 0
    fresh_tokens = 0
    messages = 0
    matched_hours = 0

    for entry in hourly_entries:
        hour_str = str(entry.get("hour") or "")
        h_start = _parse_local_hour(hour_str, local_tz)
        if h_start is None:
            continue
        h_end = h_start + timedelta(hours=1)
        if h_end <= window_start or h_start > now_utc:
            continue
        models = entry.get("models") or []
        if models:
            groups = {classify_model_group(str(m)) for m in models}
            groups.discard(None)
            if groups and model_group not in groups:
                continue
        inp = int(entry.get("input") or 0)
        out = int(entry.get("output") or 0)
        cr = int(entry.get("cacheRead") or 0)
        cw = int(entry.get("cacheWrite") or 0)
        rs = int(entry.get("reasoning") or 0)
        fresh = inp + out + cw + rs
        tot = fresh + cr
        cost += float(entry.get("cost") or 0.0)
        fresh_tokens += fresh
        total_tokens += tot
        messages += int(entry.get("messageCount") or 0)
        matched_hours += 1

    return {
        "cost_usd": cost,
        "fresh_tokens": fresh_tokens,
        "total_tokens": total_tokens,
        "message_count": messages,
        "matched_hours": matched_hours,
    }


def _snapshot_token_totals(snap: Dict[str, Any]) -> Tuple[int, int]:
    toks = snap.get("session_tokens") or {}
    if not isinstance(toks, dict):
        return 0, 0
    inp = int(toks.get("input") or 0)
    out = int(toks.get("output") or 0)
    cr = int(toks.get("cache_read") or 0)
    cw = int(toks.get("cache_write") or 0)
    rs = int(toks.get("reasoning") or 0)
    fresh = inp + out + cw + rs
    return fresh + cr, fresh


def _compute_snapshot_burn_and_calibration(
    snapshots: Sequence[Dict[str, Any]],
    bucket_id: str,
    reset_time: str,
    window: str,
    now_ts: float,
    live_remaining_fraction: Optional[float] = None,
) -> Dict[str, Any]:
    lookback_s = 3600.0 if window == "5h" else 24 * 3600.0
    relevant: List[Tuple[float, float, Dict[str, Any]]] = []
    for snap in snapshots:
        ts = float(snap.get("ts") or 0.0)
        if ts <= 0 or ts > now_ts + 5:
            continue
        binfo = (snap.get("buckets") or {}).get(bucket_id)
        if not isinstance(binfo, dict):
            continue
        if reset_time and binfo.get("reset_time") != reset_time:
            continue
        rem = binfo.get("remaining_fraction")
        if rem is None:
            continue
        relevant.append((ts, float(rem), snap))

    relevant.sort(key=lambda item: item[0])
    if live_remaining_fraction is not None and relevant:
        last_ts, _, _ = relevant[-1]
        if now_ts - last_ts >= 10.0:
            relevant.append((now_ts, float(live_remaining_fraction), {}))
    recent = [item for item in relevant if (now_ts - item[0]) <= lookback_s]

    burn_rate_per_hour: Optional[float] = None
    sample_count = len(recent)
    if len(recent) >= 2:
        t0, r0, _ = recent[0]
        t1, r1, _ = recent[-1]
        span_s = t1 - t0
        delta_used = r0 - r1
        # Active time excludes gaps > 15 minutes so idle sleep doesn't hide high active burn.
        active_s = 0.0
        for (ta, _, _), (tb, _, _) in zip(recent, recent[1:]):
            gap = tb - ta
            if 0 < gap <= 900.0:
                active_s += gap
        effective_s = active_s if active_s >= 300.0 else span_s
        if span_s >= 300.0 and effective_s >= 300.0 and delta_used >= 0.0005:
            burn_rate_per_hour = delta_used / (effective_s / 3600.0)

    # Calibrate cost and tokens per quota fraction across same-conversation snapshot pairs
    cal_delta_used = 0.0
    cal_delta_cost = 0.0
    cal_delta_total_tokens = 0
    cal_delta_fresh_tokens = 0
    cal_pairs = 0

    for (t_a, r_a, s_a), (t_b, r_b, s_b) in zip(relevant, relevant[1:]):
        if t_b <= t_a:
            continue
        du = r_a - r_b
        if du < 0.0002:
            continue
        if s_a.get("conversation_id") and s_a.get("conversation_id") == s_b.get("conversation_id"):
            c_a = s_a.get("session_cost_usd")
            c_b = s_b.get("session_cost_usd")
            if c_a is not None and c_b is not None:
                dc = float(c_b) - float(c_a)
                if dc > 0:
                    cal_delta_used += du
                    cal_delta_cost += dc
                    tot_a, fresh_a = _snapshot_token_totals(s_a)
                    tot_b, fresh_b = _snapshot_token_totals(s_b)
                    if tot_b > tot_a:
                        cal_delta_total_tokens += tot_b - tot_a
                        cal_delta_fresh_tokens += max(0, fresh_b - fresh_a)
                    cal_pairs += 1

    return {
        "burn_rate_per_hour": burn_rate_per_hour,
        "recent_samples": sample_count,
        "cal_delta_used": cal_delta_used,
        "cal_delta_cost": cal_delta_cost,
        "cal_delta_total_tokens": cal_delta_total_tokens,
        "cal_delta_fresh_tokens": cal_delta_fresh_tokens,
        "cal_pairs": cal_pairs,
    }


def format_duration(seconds: Optional[float]) -> str:
    if seconds is None:
        return "n/a"
    sec = max(0, int(round(seconds)))
    days, rem = divmod(sec, 86400)
    hours, rem = divmod(rem, 3600)
    mins, _ = divmod(rem, 60)
    if days > 0:
        return f"{days}d {hours}h"
    if hours > 0:
        return f"{hours}h {mins:02d}m"
    if mins > 0:
        return f"{mins}m"
    return f"{sec}s"


def format_tokens(count: Optional[int]) -> str:
    if count is None:
        return "n/a"
    n = float(count)
    if n >= 1_000_000_000:
        return f"{n / 1_000_000_000:.2f}B"
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    if n >= 1_000:
        return f"{n / 1_000:.1f}k"
    return str(int(round(n)))


def format_usd(amount: Optional[float]) -> str:
    if amount is None:
        return "n/a"
    if amount >= 100:
        return f"${amount:.0f}"
    if amount >= 10:
        return f"${amount:.1f}"
    return f"${amount:.2f}"


def render_progress_bar(fraction: float, width: int = 20, ascii_only: bool = False) -> str:
    clamped = max(0.0, min(1.0, float(fraction)))
    filled = int(round(clamped * width))
    empty = max(0, width - filled)
    fill_ch = "#" if ascii_only else "█"
    empty_ch = "-" if ascii_only else "░"
    return (fill_ch * filled) + (empty_ch * empty)


def format_local_reset_time(
    reset_time_iso: Optional[str],
    now: Optional[datetime] = None,
    local_tz: Optional[tzinfo] = None,
) -> str:
    if not reset_time_iso:
        return "starts on first use"
    dt = parse_iso_utc(reset_time_iso)
    if dt is None or dt.year < 2020:
        return "starts on first use"
    tz = local_tz or datetime.now().astimezone().tzinfo or timezone.utc
    local_dt = dt.astimezone(tz)
    now_local = (now or datetime.now(timezone.utc)).astimezone(tz)
    if local_dt.date() == now_local.date():
        return local_dt.strftime("%H:%M local")
    return local_dt.strftime("%b %d %H:%M")


def compute_burn_sparkline(
    snapshots: Sequence[Dict[str, Any]],
    bucket_id: str,
    reset_time: Optional[str],
    bins: int = 12,
    ascii_only: bool = False,
) -> str:
    if bins <= 0:
        return ""
    pts: List[Tuple[float, float]] = []
    for snap in snapshots:
        ts = float(snap.get("ts") or 0.0)
        binfo = (snap.get("buckets") or {}).get(bucket_id)
        if not isinstance(binfo, dict):
            continue
        if reset_time and binfo.get("reset_time") != reset_time:
            continue
        rem = binfo.get("remaining_fraction")
        if ts > 0 and rem is not None:
            pts.append((ts, float(rem)))
    pts.sort(key=lambda item: item[0])
    if len(pts) < 2:
        return ""

    rates: List[float] = []
    for (t0, r0), (t1, r1) in zip(pts, pts[1:]):
        dt_h = (t1 - t0) / 3600.0
        if dt_h <= 1e-6:
            continue
        du = max(0.0, r0 - r1)
        rates.append(du / dt_h)
    if not rates:
        return ""

    # Resample or slice into at most `bins` slots
    if len(rates) > bins:
        step = len(rates) / float(bins)
        binned: List[float] = []
        for i in range(bins):
            lo = int(i * step)
            hi = max(lo + 1, int((i + 1) * step))
            chunk = rates[lo:hi]
            binned.append(sum(chunk) / len(chunk))
    else:
        binned = rates

    peak = max(binned)
    chars = ASCII_SPARK_CHARS if ascii_only else SPARKLINE_CHARS
    if peak <= 1e-9:
        return chars[0] * len(binned)
    out = []
    scale = len(chars) - 1
    for val in binned:
        idx = int(round((val / peak) * scale))
        idx = max(0, min(scale, idx))
        out.append(chars[idx])
    return "".join(out)


def estimate_what_if_scenarios(
    forecast: Dict[str, Any],
    current_session: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    est_usd = forecast.get("estimated_usd_remaining")
    base_turns = forecast.get("estimated_turns_remaining")
    if est_usd is None or est_usd <= 0:
        return []
    avg_turn_cost: Optional[float] = None
    if (
        current_session
        and float(current_session.get("cost_usd") or 0.0) > 0
        and int(current_session.get("message_count") or 0) > 0
    ):
        avg_turn_cost = float(current_session["cost_usd"]) / int(current_session["message_count"])
    elif base_turns and base_turns > 0:
        avg_turn_cost = float(est_usd) / float(base_turns)

    if not avg_turn_cost or avg_turn_cost <= 0:
        return []

    base_t = int(est_usd / avg_turn_cost)
    is_gemini = forecast.get("model_group") == "gemini"
    lighter_label = (
        "Switch to lighter model (e.g., Carbon/Hydrogen)"
        if is_gemini
        else "Switch to lighter model (e.g., Sonnet)"
    )

    configs = [
        ("compact", "Run /compact to trim prompt context", 0.65, "~35% less input cost"),
        ("lower_effort", "Lower /effort (e.g., xhigh -> medium)", 0.55, "~45% less reasoning output"),
        ("lighter_model", lighter_label, 0.30, "~3.3x cheaper per turn"),
    ]
    results: List[Dict[str, Any]] = []
    for key, label, mult, note in configs:
        proj_turns = int(est_usd / (avg_turn_cost * mult))
        extra_turns = max(0, proj_turns - base_t)
        results.append(
            {
                "key": key,
                "label": label,
                "cost_multiplier": mult,
                "note": note,
                "estimated_turns_remaining": proj_turns,
                "extra_turns_gained": extra_turns,
            }
        )
    return results


def summarize_top_sessions(
    entries: Sequence[Dict[str, Any]], limit: int = 5
) -> List[Dict[str, Any]]:
    session_ids: List[str] = []
    seen = set()
    for e in entries:
        sid = str(e.get("sessionId") or "")
        if sid and sid not in seen:
            seen.add(sid)
            session_ids.append(sid)
    summaries: List[Dict[str, Any]] = []
    for sid in session_ids:
        s = summarize_session_entries(entries, sid)
        if s is not None:
            summaries.append(s)
    summaries.sort(key=lambda item: (float(item.get("cost_usd") or 0.0), int(item.get("total_tokens") or 0)), reverse=True)
    return summaries[:limit]


def _compact_bucket_for_agent(fc: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not fc:
        return None
    return {
        "id": fc.get("id"),
        "window": fc.get("window"),
        "risk": fc.get("risk"),
        "remaining_pct": fc.get("remaining_pct"),
        "reset_in_human": fc.get("reset_in_human"),
        "reset_in_seconds": fc.get("reset_in_seconds"),
        "reset_time": fc.get("reset_time"),
        "burn_rate_pct_per_hour": fc.get("burn_rate_pct_per_hour"),
        "safe_max_burn_pct_per_hour": fc.get("safe_max_burn_pct_per_hour"),
        "will_run_out_before_reset": fc.get("will_run_out_before_reset"),
        "early_window": fc.get("early_window", False),
        "time_to_exhaustion_human": fc.get("time_to_exhaustion_human"),
        "projected_remaining_at_reset_pct": fc.get("projected_remaining_at_reset_pct"),
        "estimated_total_tokens_remaining": fc.get("estimated_total_tokens_remaining"),
        "estimated_fresh_tokens_remaining": fc.get("estimated_fresh_tokens_remaining"),
        "estimated_turns_remaining": fc.get("estimated_turns_remaining"),
        "estimated_usd_remaining": fc.get("estimated_usd_remaining"),
        "confidence": fc.get("confidence"),
    }


def build_agent_budget(
    forecasts: Sequence[Dict[str, Any]],
    active_group: str = "gemini",
    current_session: Optional[Dict[str, Any]] = None,
    planned_turns: int = 0,
    planned_subagents: int = 0,
) -> Dict[str, Any]:
    group_forecasts = [f for f in forecasts if f.get("model_group") == active_group]
    if not group_forecasts:
        group_forecasts = list(forecasts)

    fc_5h = next((f for f in group_forecasts if f.get("window") == "5h"), None)
    fc_wk = next((f for f in group_forecasts if f.get("window") == "weekly"), None)

    rank_map = {"idle": 0, "safe": 0, "warning": 1, "critical": 2, "exhausted": 3}
    worst_risk = "safe"
    for f in (fc_5h, fc_wk):
        if f and rank_map.get(str(f.get("risk")), 0) > rank_map.get(worst_risk, 0):
            worst_risk = str(f.get("risk"))

    rem_5h = float(fc_5h.get("remaining_pct", 100.0)) if fc_5h else 100.0
    runout_5h = bool(fc_5h.get("will_run_out_before_reset")) if fc_5h else False
    runout_wk = bool(fc_wk.get("will_run_out_before_reset")) if fc_wk else False

    if worst_risk == "exhausted":
        budget_mode = "stop_and_notify"
        can_fan_out = False
        subagent_model = "flash_lite"
        recommend_compact = True
        action_summary = (
            "Active model-group quota is exhausted. Pause non-essential work, report reset time to the user, "
            "and offer to switch model groups or wait for reset."
        )
    elif worst_risk == "critical":
        budget_mode = "minimal"
        can_fan_out = False
        subagent_model = "flash_lite"
        recommend_compact = True
        tte = (fc_5h or fc_wk or {}).get("time_to_exhaustion_human") or "soon"
        rst = (fc_5h or fc_wk or {}).get("reset_in_human") or "later"
        action_summary = (
            f"Critical quota pressure (pacing to exhaust in ~{tte}, reset in {rst}). "
            f"Do not fan out subagents; keep tool calls minimal, checkpoint work, and recommend /compact or lower /effort."
        )
    elif worst_risk == "warning" or rem_5h < 30.0:
        budget_mode = "conserve"
        can_fan_out = (rem_5h >= 25.0) and (not runout_5h) and (not runout_wk)
        subagent_model = "flash"
        recommend_compact = True
        action_summary = (
            "Conserve quota: prefer flash/flash_lite for mechanical subagents, batch read/search calls, "
            "and suggest /compact at natural milestones."
        )
    else:
        budget_mode = "normal"
        can_fan_out = True
        subagent_model = "inherit"
        recommend_compact = False
        action_summary = "Quota is healthy; proceed normally."

    compact_session: Optional[Dict[str, Any]] = None
    avg_turn_cost: Optional[float] = None
    if current_session:
        msgs = int(current_session.get("message_count") or 0)
        cost = float(current_session.get("cost_usd") or 0.0)
        if msgs > 0 and cost > 0:
            avg_turn_cost = cost / msgs
        compact_session = {
            "session_id": current_session.get("session_id"),
            "total_tokens": current_session.get("total_tokens"),
            "fresh_tokens": current_session.get("fresh_tokens"),
            "cache_hit_rate_pct": current_session.get("cache_hit_rate_pct"),
            "message_count": msgs,
            "cost_usd": round(cost, 4),
            "avg_cost_per_turn": round(avg_turn_cost, 4) if avg_turn_cost is not None else None,
        }

    assessment: Optional[Dict[str, Any]] = None
    p_turns = max(0, int(planned_turns or 0))
    p_subs = max(0, int(planned_subagents or 0))
    if (p_turns > 0 or p_subs > 0) and fc_5h is not None:
        effective_turns = p_turns + (p_subs * 8)
        est_turns_rem = fc_5h.get("estimated_turns_remaining")
        pool_usd = fc_5h.get("implied_pool_usd")
        pct_needed: Optional[float] = None

        if est_turns_rem is not None and est_turns_rem > 0 and rem_5h > 0:
            pct_needed = (effective_turns / float(est_turns_rem)) * rem_5h
        elif pool_usd and pool_usd > 0 and avg_turn_cost and avg_turn_cost > 0:
            pct_needed = ((effective_turns * avg_turn_cost) / float(pool_usd)) * 100.0

        if pct_needed is not None:
            rem_after = max(0.0, rem_5h - pct_needed)
            fits = (pct_needed <= rem_5h * 0.85) and (worst_risk != "exhausted")
            if fits:
                rec = (
                    f"Fits in 5h budget (~{pct_needed:.1f}% needed, ~{rem_after:.1f}% left after)."
                )
            else:
                rec = (
                    f"Likely exceeds safe 5h margin (~{pct_needed:.1f}% needed vs {rem_5h:.1f}% remaining). "
                    f"Reduce subagent count, use '{subagent_model}', or checkpoint before starting."
                )
            assessment = {
                "planned_turns": p_turns,
                "planned_subagents": p_subs,
                "effective_turns_estimated": effective_turns,
                "estimated_quota_pct_needed": round(pct_needed, 2),
                "estimated_remaining_after_pct": round(rem_after, 2),
                "fits_in_remaining_5h": fits,
                "recommendation": rec,
            }
        else:
            assessment = {
                "planned_turns": p_turns,
                "planned_subagents": p_subs,
                "effective_turns_estimated": effective_turns,
                "estimated_quota_pct_needed": None,
                "estimated_remaining_after_pct": None,
                "fits_in_remaining_5h": budget_mode == "normal",
                "recommendation": "Not enough local spend calibrated yet for turn-cost math; follow budget_mode guidance.",
            }

    return {
        "active_model_group": active_group,
        "budget_mode": budget_mode,
        "active_5h": _compact_bucket_for_agent(fc_5h),
        "active_weekly": _compact_bucket_for_agent(fc_wk),
        "current_session": compact_session,
        "guidance": {
            "can_fan_out_subagents": can_fan_out,
            "recommended_subagent_model": subagent_model,
            "recommend_compact": recommend_compact,
            "action_summary": action_summary,
        },
        "planned_task_assessment": assessment,
    }


def forecast_bucket(
    bucket: Dict[str, Any],
    now: Optional[datetime] = None,
    snapshots: Sequence[Dict[str, Any]] = (),
    tokscale_hourly: Sequence[Dict[str, Any]] = (),
    current_session: Optional[Dict[str, Any]] = None,
    local_tz: Optional[tzinfo] = None,
) -> Dict[str, Any]:
    now_utc = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    tz: tzinfo = local_tz or datetime.now().astimezone().tzinfo or timezone.utc

    bid = str(bucket.get("id") or "")
    window = str(bucket.get("window") or ("5h" if "5h" in bid else "weekly"))
    model_group = str(bucket.get("model_group") or classify_bucket_group(bid))
    rem_frac = max(0.0, min(1.0, float(bucket.get("remaining_fraction") or 0.0)))
    used_frac = max(0.0, 1.0 - rem_frac)
    reset_iso = str(bucket.get("reset_time") or "")
    reset_info = parse_reset_time(reset_iso, now_utc)
    reset_in_s: Optional[int] = reset_info["reset_in_seconds"]
    reset_dt: Optional[datetime] = reset_info["reset_dt"]

    base: Dict[str, Any] = {
        "id": bid,
        "group_name": str(bucket.get("group_name") or model_group),
        "model_group": model_group,
        "window": window,
        "remaining_fraction": rem_frac,
        "remaining_pct": round(rem_frac * 100.0, 2),
        "used_pct": round(used_frac * 100.0, 2),
        "reset_time": reset_iso if reset_info["is_active"] else None,
        "reset_in_seconds": reset_in_s,
        "reset_in_human": format_duration(reset_in_s) if reset_in_s is not None else "starts on first use",
        "burn_rate_pct_per_hour": 0.0,
        "burn_rate_source": "none",
        "safe_max_burn_pct_per_hour": None,
        "time_to_exhaustion_seconds": None,
        "time_to_exhaustion_human": None,
        "exhaustion_time": None,
        "will_run_out_before_reset": False,
        "early_window": False,
        "margin_seconds": None,
        "projected_remaining_at_reset_pct": round(rem_frac * 100.0, 2),
        "risk": "idle",
        "implied_pool_usd": None,
        "estimated_usd_remaining": None,
        "estimated_total_tokens_remaining": None,
        "estimated_fresh_tokens_remaining": None,
        "estimated_turns_remaining": None,
        "calibration_source": "uncalibrated",
        "confidence": "low",
    }

    if rem_frac <= 0.0001:
        base["risk"] = "exhausted"
        base["will_run_out_before_reset"] = True
        base["time_to_exhaustion_seconds"] = 0
        base["time_to_exhaustion_human"] = "0s"
        base["projected_remaining_at_reset_pct"] = 0.0
        base["estimated_usd_remaining"] = 0.0
        base["estimated_total_tokens_remaining"] = 0
        base["estimated_fresh_tokens_remaining"] = 0
        base["estimated_turns_remaining"] = 0
        return base

    if not reset_info["is_active"] or reset_in_s is None or reset_dt is None:
        base["risk"] = "idle"
        return base

    if reset_in_s > 0:
        base["safe_max_burn_pct_per_hour"] = round((rem_frac * 100.0) / (reset_in_s / 3600.0), 2)

    if used_frac < 0.0001:
        base["risk"] = "idle"
        return base

    window_dur_s = WINDOW_SECONDS.get(window, 5 * 3600)
    window_start = reset_dt - timedelta(seconds=window_dur_s)
    elapsed_s = max(60.0, (now_utc - window_start).total_seconds())

    snap_stats = _compute_snapshot_burn_and_calibration(
        snapshots=snapshots,
        bucket_id=bid,
        reset_time=reset_iso,
        window=window,
        now_ts=now_utc.timestamp(),
        live_remaining_fraction=rem_frac,
    )

    if snap_stats["burn_rate_per_hour"] is not None:
        burn_frac_per_hr = float(snap_stats["burn_rate_per_hour"])
        base["burn_rate_source"] = "live_snapshots"
    else:
        burn_frac_per_hr = used_frac / (elapsed_s / 3600.0)
        base["burn_rate_source"] = "window_average"

    base["burn_rate_pct_per_hour"] = round(burn_frac_per_hr * 100.0, 2)

    if burn_frac_per_hr > 1e-9:
        tte_s = (rem_frac / burn_frac_per_hr) * 3600.0
        base["time_to_exhaustion_seconds"] = int(round(tte_s))
        base["time_to_exhaustion_human"] = format_duration(tte_s)
        if tte_s < 30 * 86400:
            base["exhaustion_time"] = (now_utc + timedelta(seconds=tte_s)).strftime("%Y-%m-%dT%H:%M:%SZ")
        margin_s = tte_s - reset_in_s
        base["margin_seconds"] = int(round(margin_s))
        early_weekly = window == "weekly" and elapsed_s < (12 * 3600) and used_frac < 0.15
        base["early_window"] = early_weekly
        proj_rem = max(0.0, rem_frac - burn_frac_per_hr * (reset_in_s / 3600.0))
        base["projected_remaining_at_reset_pct"] = round(proj_rem * 100.0, 2)

        if early_weekly:
            base["will_run_out_before_reset"] = False
            base["risk"] = "safe"
        else:
            will_run_out = tte_s < reset_in_s
            base["will_run_out_before_reset"] = will_run_out
            if will_run_out and (tte_s < 3600.0 or rem_frac < 0.15):
                base["risk"] = "critical"
            elif will_run_out or rem_frac < 0.20 or proj_rem < 0.05:
                base["risk"] = "warning"
            else:
                base["risk"] = "safe"
    else:
        base["risk"] = "safe"

    # Calibrate USD pool and tokens left.
    # Prefer account-wide tokscale hourly totals in the active window (covers all concurrent
    # sessions/subagents sharing the model-group quota), falling back to single-session snapshot deltas.
    implied_pool_usd: Optional[float] = None
    tokens_per_frac_total: Optional[float] = None
    tokens_per_frac_fresh: Optional[float] = None
    cal_source = "uncalibrated"
    confidence = "low"

    if tokscale_hourly and used_frac >= 0.005:
        win_agg = _aggregate_hourly_in_window(
            hourly_entries=tokscale_hourly,
            model_group=model_group,
            window_start=window_start,
            now_utc=now_utc,
            local_tz=tz,
        )
        if win_agg["cost_usd"] > 0:
            implied_pool_usd = win_agg["cost_usd"] / used_frac
            if win_agg["total_tokens"] > 0:
                tokens_per_frac_total = win_agg["total_tokens"] / used_frac
                tokens_per_frac_fresh = win_agg["fresh_tokens"] / used_frac
            cal_source = "window_tokscale_hourly"
            confidence = "high" if used_frac >= 0.05 else ("medium" if used_frac >= 0.02 else "low")

    if implied_pool_usd is None and snap_stats["cal_delta_used"] >= 0.001 and snap_stats["cal_delta_cost"] > 0:
        implied_pool_usd = snap_stats["cal_delta_cost"] / snap_stats["cal_delta_used"]
        if snap_stats["cal_delta_total_tokens"] > 0:
            tokens_per_frac_total = snap_stats["cal_delta_total_tokens"] / snap_stats["cal_delta_used"]
            tokens_per_frac_fresh = snap_stats["cal_delta_fresh_tokens"] / snap_stats["cal_delta_used"]
        cal_source = "snapshot_deltas"
        confidence = "high" if snap_stats["cal_pairs"] >= 3 else "medium"

    if implied_pool_usd is not None and implied_pool_usd > 0:
        est_usd_rem = rem_frac * implied_pool_usd
        base["implied_pool_usd"] = round(implied_pool_usd, 2)
        base["estimated_usd_remaining"] = round(est_usd_rem, 2)
        base["calibration_source"] = cal_source
        base["confidence"] = confidence

        if tokens_per_frac_total is not None:
            base["estimated_total_tokens_remaining"] = int(round(rem_frac * tokens_per_frac_total))
        if tokens_per_frac_fresh is not None:
            base["estimated_fresh_tokens_remaining"] = int(round(rem_frac * tokens_per_frac_fresh))

        # Adapt token/turn projection to active session if it belongs to this model group
        if (
            current_session
            and current_session.get("model_group") == model_group
            and float(current_session.get("cost_usd") or 0.0) > 0
            and int(current_session.get("message_count") or 0) > 0
        ):
            scost = float(current_session["cost_usd"])
            smsgs = int(current_session["message_count"])
            avg_cost_per_turn = scost / smsgs
            if avg_cost_per_turn > 0:
                base["estimated_turns_remaining"] = int(est_usd_rem / avg_cost_per_turn)
            if base["estimated_total_tokens_remaining"] is None and int(current_session.get("total_tokens") or 0) > 0:
                base["estimated_total_tokens_remaining"] = int(
                    round(est_usd_rem * (int(current_session["total_tokens"]) / scost))
                )
            if base["estimated_fresh_tokens_remaining"] is None and int(current_session.get("fresh_tokens") or 0) > 0:
                base["estimated_fresh_tokens_remaining"] = int(
                    round(est_usd_rem * (int(current_session["fresh_tokens"]) / scost))
                )

    return base


class TokscaleCache:
    def __init__(self, data_dir: Optional[Path] = None) -> None:
        self.data_dir = Path(data_dir) if data_dir else get_data_dir()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.cache_path = self.data_dir / "tokscale_cache.json"
        self.lock_path = self.data_dir / "refresh.lock"

    def read(self) -> Dict[str, Any]:
        if not self.cache_path.is_file():
            return {}
        try:
            with open(self.cache_path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            return data if isinstance(data, dict) else {}
        except (OSError, json.JSONDecodeError):
            return {}

    def is_stale(self, max_age_s: float = 60.0, conversation_id: Optional[str] = None) -> bool:
        data = self.read()
        if not data:
            return True
        ts = float(data.get("updated_ts") or 0.0)
        age = time.time() - ts
        if age >= max_age_s:
            return True
        if conversation_id and data.get("conversation_id") != conversation_id and age >= 15.0:
            return True
        return False

    def refresh_sync(
        self,
        conversation_id: Optional[str] = None,
        include_agy_usage: bool = False,
    ) -> Dict[str, Any]:
        conv_id = conversation_id or detect_latest_conversation_id()
        result: Dict[str, Any] = {
            "updated_ts": time.time(),
            "conversation_id": conv_id,
            "session": None,
            "hourly": [],
            "agy_usage": None,
            "errors": [],
        }

        try:
            models_data = run_tokscale_safe(
                "models", ["--group-by", "session,model", "--json", "--week"], expect_json=True
            )
            entries = models_data.get("entries") if isinstance(models_data, dict) else []
            if conv_id and isinstance(entries, list):
                sess = summarize_session_entries(entries, conv_id)
                if sess is None:
                    # Fallback without date window for older resumed sessions
                    all_models = run_tokscale_safe(
                        "models", ["--group-by", "session,model", "--json"], expect_json=True
                    )
                    all_entries = all_models.get("entries") if isinstance(all_models, dict) else []
                    if isinstance(all_entries, list):
                        sess = summarize_session_entries(all_entries, conv_id)
                result["session"] = sess
        except Exception as exc:  # noqa: BLE001
            result["errors"].append(f"tokscale_session: {exc}")

        try:
            hourly_data = run_tokscale_safe("hourly", ["--json", "--week"], expect_json=True)
            hourly_entries = hourly_data.get("entries") if isinstance(hourly_data, dict) else []
            if isinstance(hourly_entries, list):
                result["hourly"] = hourly_entries
        except Exception as exc:  # noqa: BLE001
            result["errors"].append(f"tokscale_hourly: {exc}")

        if include_agy_usage:
            try:
                result["agy_usage"] = fetch_agy_usage()
            except Exception as exc:  # noqa: BLE001
                result["errors"].append(f"agy_usage: {exc}")

        _atomic_write_json(self.cache_path, result)
        return result

    def spawn_background_refresh(
        self,
        conversation_id: Optional[str] = None,
        include_agy_usage: bool = False,
    ) -> bool:
        # Guard with a simple lockfile so we never stack background tokscale processes.
        if self.lock_path.exists():
            try:
                age = time.time() - self.lock_path.stat().st_mtime
                if age < 90.0:
                    return False
                self.lock_path.unlink(missing_ok=True)
            except OSError:
                return False
        try:
            fd = os.open(str(self.lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            os.write(fd, str(os.getpid()).encode("ascii"))
            os.close(fd)
        except OSError:
            return False

        script = Path(__file__).resolve()
        cmd = [sys.executable, str(script), "--refresh-cache"]
        if conversation_id:
            cmd.extend(["--conversation-id", conversation_id])
        if include_agy_usage:
            cmd.append("--include-agy-usage")
        env = dict(os.environ)
        env["TOKSCALE_BUDGET_DATA_DIR"] = str(self.data_dir)
        env["PATH"] = get_augmented_path(env.get("PATH"))
        try:
            subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                env=env,
                **detached_popen_kwargs(),
            )
            return True
        except OSError:
            self.lock_path.unlink(missing_ok=True)
            return False


def _cli_main() -> int:
    import argparse

    parser = argparse.ArgumentParser(description="tokscale-budget core cache worker")
    parser.add_argument("--refresh-cache", action="store_true")
    parser.add_argument("--conversation-id", default=None)
    parser.add_argument("--include-agy-usage", action="store_true")
    args = parser.parse_args()

    if args.refresh_cache:
        cache = TokscaleCache()
        try:
            res = cache.refresh_sync(
                conversation_id=args.conversation_id,
                include_agy_usage=args.include_agy_usage,
            )
            if args.include_agy_usage and isinstance(res.get("agy_usage"), dict):
                buckets, _ = normalize_agy_usage_buckets(res["agy_usage"])
                sess = res.get("session") or {}
                store = SnapshotStore(cache.data_dir)
                store.record(
                    {
                        "ts": time.time(),
                        "source": "background_refresh",
                        "conversation_id": res.get("conversation_id") or "",
                        "model_group": sess.get("model_group") or "gemini",
                        "session_cost_usd": sess.get("cost_usd"),
                        "session_tokens": {
                            "input": sess.get("input", 0),
                            "output": sess.get("output", 0),
                            "cache_read": sess.get("cache_read", 0),
                            "cache_write": sess.get("cache_write", 0),
                            "reasoning": sess.get("reasoning", 0),
                        },
                        "buckets": {
                            b["id"]: {
                                "remaining_fraction": b["remaining_fraction"],
                                "reset_time": b["reset_time"],
                                "window": b["window"],
                            }
                            for b in buckets
                        },
                    },
                    min_interval_s=30.0,
                )
        finally:
            cache.lock_path.unlink(missing_ok=True)
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli_main())
