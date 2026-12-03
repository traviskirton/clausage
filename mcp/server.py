#!/usr/bin/env python3
"""clausage MCP: Claude plan usage for Claude Code. Stdio JSON-RPC, stdlib only.

Sources, first fresh one wins:
  app        ~/.clausage-mcp/app-usage.json, written by the Clausage Mac app on every refresh. The app is the one
             poller; this file is a plain file, so background programs read it without a macOS access prompt
  oauth      GET api.anthropic.com/api/oauth/usage with Claude Code's own login (read locally, never logged), only
             when the app isn't running, isn't signed in, or its file is older than two of its refreshes
  statusline ~/.clausage-mcp/usage-latest.json, written by the optional statusline shim
Why a source was passed over goes to ~/.clausage-mcp/sources.log.
History (get_history) comes from the Clausage app's hourly weekly readings: ~/.clausage-mcp/app-history.json.
`python3 server.py --check` prints the source used and the percentages, for people.
`python3 server.py --json` prints exactly what get_usage returns, as JSON (exit 1 if no source worked). It's the
supported way for scripts and background jobs to read usage: don't import this file or set CLAUSAGE_* overrides.
"""
import json, os, subprocess, sys, time, urllib.error, urllib.request
from datetime import datetime

VERSION = "0.3.0"
HOME = os.path.expanduser(os.environ.get("CLAUSAGE_HOME", "~/.clausage-mcp"))
STATUSLINE_CACHE = os.path.expanduser(os.environ.get("CLAUSAGE_CACHE", os.path.join(HOME, "usage-latest.json")))
OAUTH_CACHE = os.path.join(HOME, "oauth-cache.json")
JOBS_LOG = os.path.join(HOME, "jobs.jsonl")  # one line per check_job, to calibrate job sizes later
SOURCES_LOG = os.path.join(HOME, "sources.log")  # why a source was passed over (no tokens, no response bodies)
# Written by the Mac app (App/UsageFile.swift) at this fixed place, whatever CLAUSAGE_HOME says.
APP_FILE_DEFAULT = "~/.clausage-mcp/app-usage.json"
APP_FILE = os.path.expanduser(os.environ.get("CLAUSAGE_APP_FILE", APP_FILE_DEFAULT))
API_BASE = os.environ.get("CLAUSAGE_API_BASE", "https://api.anthropic.com")
# The Mac app's history file (App/UsageFile.swift): the active account's weekly history, archive included, plus
# keepWeeks. Like app-usage.json it's a plain file, never the App Group (see src_app). The names and JSON fields are
# the app's; MCPContractTests (Swift) and TestAppContract (here) check both sides against mcp/tests/fixtures/.
APP_HISTORY_FILE_DEFAULT = "~/.clausage-mcp/app-history.json"
APP_HISTORY_FILE = os.path.expanduser(os.environ.get("CLAUSAGE_APP_HISTORY_FILE", APP_HISTORY_FILE_DEFAULT))
TTL, BACKOFF_429, FRESH, STALE = 60, 300, 15 * 60, 10 * 60

# window key -> (display name, length in seconds)
WINDOWS = {"five_hour": ("session", 5 * 3600), "seven_day": ("week", 7 * 86400),
           "seven_day_opus": ("week_opus", 7 * 86400), "seven_day_sonnet": ("week_sonnet", 7 * 86400)}
SIZES = {"small": 2, "medium": 10, "large": 30, "overnight": 60}  # % of a 5h session
WEEK_PER_SESSION = float(os.environ.get("CLAUSAGE_WEEK_PER_SESSION", "0.2"))  # 1% session ~ 0.2% week
WARN, STOP = 85, 95


class SourceError(Exception):
    """Message must never contain a token."""


# ---------- helpers ----------

def _ts(v):
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return v / 1000 if v > 1e12 else float(v)
    try:
        return datetime.fromisoformat(str(v).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _clock(t):
    return datetime.fromtimestamp(t).strftime("%a %-I:%M %p")


def _dur(s):
    s = max(0, int(s)); h, m = divmod(s // 60, 60)
    return f"{h}h{m:02d}m" if h < 48 else f"{h // 24}d{h % 24}h"


def _write_private(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(obj, f)
    os.replace(tmp, path)


def _load(path):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


# ---------- source: oauth ----------

def read_credentials():
    """Claude Code's OAuth login -> access token, or raise SourceError (no secrets in messages)."""
    raw = None
    path = os.environ.get("CLAUSAGE_CREDENTIALS_FILE")
    if not path and sys.platform == "darwin":
        try:
            r = subprocess.run(["security", "find-generic-password", "-s", "Claude Code-credentials", "-w"],
                               capture_output=True, text=True, timeout=3)
            raw = r.stdout if r.returncode == 0 else None
        except (OSError, subprocess.TimeoutExpired):
            raw = None
    if raw is None:
        base = os.environ.get("CLAUDE_CONFIG_DIR", os.path.expanduser("~/.claude"))
        try:
            with open(path or os.path.join(base, ".credentials.json")) as f:
                raw = f.read()
        except OSError:
            raise SourceError("no Claude Code login found (sign in to Claude Code with a subscription)")
    try:
        o = json.loads(raw).get("claudeAiOauth") or {}
    except (ValueError, AttributeError):
        raise SourceError("Claude Code login is unreadable")
    tok = o.get("accessToken")
    if not tok:
        raise SourceError("Claude Code login has no OAuth token (API-key users have no plan limits)")
    if "user:profile" not in (o.get("scopes") or []):
        raise SourceError("Claude Code login lacks the user:profile scope; run /login again")
    exp = _ts(o.get("expiresAt"))
    if exp and exp - time.time() < 60:
        raise SourceError("Claude Code login token expired; it refreshes when Claude Code is next used")
    return tok


def fetch_oauth():
    tok = read_credentials()
    req = urllib.request.Request(API_BASE + "/api/oauth/usage", headers={
        "Authorization": "Bearer " + tok, "anthropic-beta": "oauth-2025-04-20",
        "Content-Type": "application/json", "User-Agent": f"clausage-mcp/{VERSION}"})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            body = json.loads(r.read())
    except urllib.error.HTTPError as e:
        raise SourceError(f"usage endpoint returned HTTP {e.code}") from None
    except (urllib.error.URLError, OSError, TimeoutError):
        raise SourceError("usage endpoint unreachable") from None
    except ValueError:
        raise SourceError("usage endpoint returned an unreadable body") from None
    if not isinstance(body, dict):
        raise SourceError("usage endpoint returned an unexpected body")
    return parse_usage(body)


def _scoped_key(model):
    return "seven_day_" + ("".join(c if c.isalnum() else "_" for c in (model or "scoped").lower()).strip("_") or "scoped")


def parse_usage(body):
    """Both response shapes: the newer `limits` array (kind/percent/scope.model) and the `five_hour`/`seven_day*` keys."""
    limits = {}
    for l in body.get("limits") or []:
        if not isinstance(l, dict) or l.get("percent") is None:
            continue
        kind = l.get("kind")
        model = ((l.get("scope") or {}).get("model") or {}).get("display_name") if isinstance(l.get("scope"), dict) else None
        key = {"session": "five_hour", "weekly_all": "seven_day"}.get(kind) or (_scoped_key(model) if kind == "weekly_scoped" else None)
        if key and key not in limits:
            limits[key] = {"used_percentage": float(l["percent"]), "resets_at": l.get("resets_at")}
    for key, w in body.items():
        if (key == "five_hour" or key.startswith("seven_day")) and key not in limits and isinstance(w, dict) \
                and w.get("utilization") is not None and "breakdown" not in key:
            limits[key] = {"used_percentage": float(w["utilization"]), "resets_at": w.get("resets_at")}
    return limits


def src_oauth():
    c = _load(OAUTH_CACHE) or {}
    now = time.time()
    if c.get("backoff_until", 0) > now:
        if c.get("rate_limits") and now - c.get("at", 0) < FRESH:
            return c
        raise SourceError("usage endpoint rate-limited; backing off")
    if c.get("rate_limits") and now - c.get("at", 0) < TTL:
        return c
    try:
        limits = fetch_oauth()
    except SourceError as e:
        if "HTTP 429" in str(e):
            _write_private(OAUTH_CACHE, {**c, "backoff_until": now + BACKOFF_429})
        raise
    if not limits:
        raise SourceError("no plan limits on this account")
    c = {"at": now, "source": "oauth", "rate_limits": limits}
    _write_private(OAUTH_CACHE, c)
    return c


# ---------- source: Clausage app ----------

APP_KINDS = {"session": "five_hour", "weekly_all": "seven_day"}


def src_app():
    """The app's plain file. Never the App Group plist: a background program opening that gets a macOS access
    prompt and waits until someone clicks (2026-12-03, a launchd job sat there from 00:30 to 06:47)."""
    try:
        with open(APP_FILE, "rb") as f:
            s = json.load(f)
        if not isinstance(s, dict):
            raise ValueError
    except FileNotFoundError:
        raise SourceError("Clausage app not running or not installed (no app-usage.json)")
    except Exception:
        raise SourceError("Clausage app file unreadable")
    if s.get("sample") or s.get("cleared") or not s.get("connected"):
        raise SourceError("Clausage app is not signed in")
    at = _ts(s.get("updated")) or 0
    try:
        every = max(1, int(s.get("refreshMinutes") or 0)) * 60
    except (TypeError, ValueError):
        every = 0
    max_age = 2 * every + 120 if every else FRESH  # two missed refreshes: the app has stopped or can't reach claude.ai
    if time.time() - at > max_age:
        raise SourceError(f"Clausage app numbers are {_dur(time.time() - at)} old (app quit, asleep or offline)")
    limits = {}
    for l in s.get("limits") or []:
        k = APP_KINDS.get(l.get("kind"))
        if l.get("kind") == "weekly_scoped":
            title = (l.get("shortTitle") or l.get("title") or "").split("·")[-1].strip().lower()
            k = "seven_day_" + (title or "scoped")
        if k and l.get("percent") is not None and k not in limits:
            limits[k] = {"used_percentage": float(l["percent"]), "resets_at": l.get("resetsAt")}
    if not limits:
        raise SourceError("Clausage app snapshot has no limits")
    return {"at": at, "source": "app", "rate_limits": limits}


# ---------- source: statusline ----------

def src_statusline():
    c = _load(STATUSLINE_CACHE)
    if not c:
        raise SourceError("no statusline cache (statusline shim not installed, or not run yet)")
    rl = c.get("rate_limits") or {}
    if not rl:
        raise SourceError("statusline cache has no rate limits")
    if time.time() - c.get("at", 0) > FRESH:
        raise SourceError("statusline cache is older than 15 minutes")
    return {"at": c.get("at", 0), "source": "statusline", "rate_limits": rl}


# ---------- history: Clausage app ----------

def _history_weeks(raw):
    """Weeks from a WeeklyHistory JSON blob (dates are seconds since 1970)."""
    try:
        h = json.loads(raw)
        return [w for w in h.get("weeks") or [] if isinstance(w, dict) and w.get("resetsAt")]
    except Exception:
        return []


def load_history():
    """(weeks oldest first, kept-weeks setting), from the app's history file."""
    try:
        with open(APP_HISTORY_FILE, "rb") as f:
            raw = f.read()
        keep = json.loads(raw).get("keepWeeks")
    except Exception:
        return [], None
    weeks = {}
    for w in _history_weeks(raw):
        weeks[round(w["resetsAt"] / 3600)] = w
    return [weeks[k] for k in sorted(weeks)], keep if isinstance(keep, int) else None


def _day(t):
    return datetime.fromtimestamp(t).strftime("%a %b %-d")


def history(args):
    try:
        n = max(1, min(520, int(args.get("weeks") or 4)))
    except (TypeError, ValueError):
        n = 4
    weeks, keep = load_history()
    if not weeks:
        return {"error": "No usage history. The Clausage Mac app records it (hourly, All models weekly %) once it's "
                         "installed and signed in."}
    now, out = time.time(), []
    for w in reversed(weeks[-n:]):
        start, reset = float(w.get("start") or 0), float(w["resetsAt"])
        rs = sorted((r for r in w.get("readings") or [] if "t" in r and "pct" in r), key=lambda r: r["t"])
        e = {"week": f"{_day(start)} to {_day(reset)}", "current": start <= now < reset, "readings": len(rs)}
        if e["current"]:
            e.update(resets_at=_clock(reset), resets_in=_dur(reset - now))
        if rs:
            last = rs[-1]["pct"]
            e["so_far_percent" if e["current"] else "final_percent"] = round(last, 1)
            e["peak_percent"] = round(max(r["pct"] for r in rs), 1)
            days, prev = {}, 0.0
            for r in rs:
                k = datetime.fromtimestamp(r["t"]).date()
                days.setdefault(k, []).append(r["pct"])
            e["days"] = []
            for k in sorted(days):
                seq = [prev] + days[k]
                day = {"date": k.strftime("%a %b %-d"), "end_percent": round(seq[-1], 1),
                       "used_percent": round(sum(max(0.0, b - a) for a, b in zip(seq, seq[1:])), 1)}
                if any(b < a for a, b in zip(seq, seq[1:])):
                    day["early_reset"] = True  # the % dropped: claude.ai reset the week early
                e["days"].append(day)
                prev = seq[-1]
            if rs[0]["t"] - start > 86400:
                e["note"] = f"recording started {_clock(rs[0]['t'])}; earlier days not seen by Clausage"
        out.append(e)
    res = {"source": "app history", "weeks": out, "weeks_available": len(weeks)}
    if keep is not None or len(weeks) <= 2:
        res["kept_weeks"] = "forever" if keep == 0 else (keep or 2)
        res["kept_weeks_note"] = "Clausage keeps this many weeks (Settings > Keep history)."
    return res


SOURCES = [("app", src_app), ("oauth", src_oauth), ("statusline", src_statusline)]


def log_sources(used, errors):
    """One line per change in which sources failed and why, so a bad night can be explained later. Repeats of the
    same line are written at most every 10 minutes; the file is trimmed to its last 500 lines."""
    if not errors:
        return
    line = f"used={used or 'none'} " + "; ".join(f"{k}: {v}" for k, v in errors.items())
    try:
        os.makedirs(HOME, exist_ok=True)
        lines = open(SOURCES_LOG).read().splitlines() if os.path.exists(SOURCES_LOG) else []
        if lines:
            last_at, _, last = lines[-1].partition(" ")
            if last == line and time.time() - (_ts(last_at) or 0) < 600:
                return
        lines = (lines + [f"{datetime.now().astimezone().isoformat(timespec='seconds')} {line}"])[-500:]
        with open(SOURCES_LOG + ".tmp", "w") as f:
            f.write("\n".join(lines) + "\n")
        os.replace(SOURCES_LOG + ".tmp", SOURCES_LOG)
    except OSError:
        pass


# ---------- tools ----------

def snapshot():
    errors = {}
    for name, fn in SOURCES:
        try:
            data = fn()
            break
        except SourceError as e:
            errors[name] = str(e)
        except Exception as e:  # never let a source crash the server; type name only, no message
            errors[name] = f"failed ({type(e).__name__})"
    else:
        log_sources(None, errors)
        return {"error": "No usage source worked.", "sources": errors}
    log_sources(name, errors)
    now = time.time(); at = data.get("at", now)
    out = {"source": data["source"], "as_of": _clock(at), "age_seconds": int(now - at), "limits": {}}
    if now - at > STALE:
        out["stale"] = True
    for key, w in data["rate_limits"].items():
        if not isinstance(w, dict) or w.get("used_percentage") is None:
            continue
        name, length = WINDOWS.get(key, (key.replace("seven_day_", "week_"), 7 * 86400))
        used = float(w["used_percentage"]); reset = _ts(w.get("resets_at"))
        lim = {"used_percent": round(used, 1), "left_percent": round(max(0, 100 - used), 1)}
        if reset and reset > now:
            elapsed = max(60, length - (reset - now))
            pace = used / elapsed
            lim.update(resets_at=_clock(reset), resets_in=_dur(reset - now), resets_at_unix=int(reset),
                       even_pace_percent=round(min(100, 100 * elapsed / length), 1))
            if 0 < pace and used < 100:
                runout = now + (100 - used) / pace
                if runout < reset:
                    lim["runs_out_at"] = f"~{_clock(runout)} (before reset)"
        lim["status"] = "stop" if used >= STOP else "warn" if used >= WARN else "ok"
        out["limits"][name] = lim
    if not out["limits"]:
        return {"error": "Usage source had no limits.", "sources": errors}
    if errors:
        out["skipped_sources"] = errors
    return out


RANK = ["go", "caution", "wait", "stop"]
ADVICE = {"go": "Fits in every limit.",
          "caution": "Fits, but leaves little headroom. Consider a smaller model or splitting the job.",
          "wait": "Won't fit this session. Start after the session reset, or split it.",
          "stop": "Won't fit this week. Shrink it, use a cheaper model, or wait for the weekly reset."}


def check_job(args):
    snap = snapshot()
    if "error" in snap:
        return snap
    est = args.get("estimate_session_percent")
    if est is None:
        est = SIZES.get(args.get("size") or "medium", 10)
    est = float(est)
    verdict, notes, costs = "go", [], {}
    for name, lim in snap["limits"].items():
        cost = est if name == "session" else est * WEEK_PER_SESSION
        costs[name] = round(cost, 1)
        after = lim["used_percent"] + cost
        lim["after_job_percent"] = round(after, 1)
        if after >= 100:
            v = "wait" if name == "session" else "stop"
            notes.append(f"{name}: job (~{cost:.0f}%) won't fit in {lim['left_percent']:.0f}% left"
                         + (f"; resets {lim['resets_at']} (in {lim['resets_in']})" if lim.get("resets_at") else ""))
        elif after >= WARN:
            v = "caution"
            notes.append(f"{name}: would end at ~{after:.0f}%")
        else:
            continue
        verdict = max(verdict, v, key=RANK.index)
    log_job(args, est, verdict, snap)
    return {"verdict": verdict, "advice": ADVICE[verdict], "notes": notes, "assumed_cost": costs, **snap}


def log_job(args, est, verdict, snap):
    """Append the check to jobs.jsonl (mode 600). Percentages and ids only; never fails the call."""
    try:
        rec = {"at": round(time.time()), "session_id": os.environ.get("CLAUDE_CODE_SESSION_ID"),
               "project": os.environ.get("CLAUDE_PROJECT_DIR"), "size": args.get("size"),
               "estimate_session_percent": est, "description": str(args.get("description") or "")[:300],
               "verdict": verdict, "source": snap["source"], "age_seconds": snap["age_seconds"],
               "used": {k: v["used_percent"] for k, v in snap["limits"].items()},
               "resets_in": {k: v.get("resets_in") for k, v in snap["limits"].items()}}
        os.makedirs(HOME, exist_ok=True)
        fd = os.open(JOBS_LOG, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a") as f:
            f.write(json.dumps(rec) + "\n")
    except Exception:
        pass


TOOLS = [
    {"name": "get_usage",
     "description": "Current Claude plan usage: 5-hour session, weekly, and per-model weekly limits: percent used/left, reset time, even-pace mark, projected runout. Call before planning long work.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "get_history",
     "description": "Past weekly usage (All models) recorded by the Clausage Mac app: per week the final % (or so far), peak, and % used each day. Newest week first. Use for 'how much did I use last week', comparing weeks, or which days were heavy.",
     "inputSchema": {"type": "object", "properties": {
         "weeks": {"type": "integer", "description": "How many weeks back, the current one included (default 4)."}}}},
    {"name": "check_job",
     "description": "Before starting a big job, check it fits in the remaining session and weekly limits. Returns verdict go/caution/wait/stop with reasons. Give estimate_session_percent (share of a 5h session the job will use) or size small(2%)/medium(10%)/large(30%)/overnight(60%).",
     "inputSchema": {"type": "object", "properties": {
         "estimate_session_percent": {"type": "number"},
         "size": {"type": "string", "enum": list(SIZES)},
         "description": {"type": "string", "description": "What the job is (for the record)."}}}},
]

INSTRUCTIONS = ("clausage reports the user's Claude plan limits (5-hour session and weekly). "
                "Before starting big work (subagents, workflows, /loop, long renders or builds, overnight runs, "
                "multi-file refactors) call check_job with a size or estimate and tell the user the verdict if it is "
                "not 'go'. Call get_usage when the user asks how much is left or what fits before a reset. "
                "Call get_history for past weeks (last week's total, heavy days, week-to-week comparisons). "
                "Scripts and background jobs (launchd, cron, loops, headless claude -p) read usage by running "
                "`python3 ~/.clausage-mcp/server.py --json`, which prints what get_usage returns. Don't import "
                "server.py, set its CLAUSAGE_* overrides, skip its sources, or call Anthropic's usage endpoint "
                "yourself. If clausage fails, hangs or returns something odd, tell the user what happened (what, "
                "when, the error) instead of working around it; it gets fixed in clausage.")


def handle(msg):
    m, p = msg.get("method"), msg.get("params") or {}
    if m == "initialize":
        return {"protocolVersion": p.get("protocolVersion", "2025-06-18"), "capabilities": {"tools": {}},
                "serverInfo": {"name": "clausage", "version": VERSION}, "instructions": INSTRUCTIONS}
    if m == "tools/list":
        return {"tools": TOOLS}
    if m == "tools/call":
        name, args = p.get("name"), p.get("arguments") or {}
        tools = {"get_usage": lambda: snapshot(), "check_job": lambda: check_job(args), "get_history": lambda: history(args)}
        res = tools[name]() if name in tools else {"error": f"unknown tool {name}"}
        return {"content": [{"type": "text", "text": json.dumps(res, indent=1)}], "isError": "error" in res}
    if m == "ping":
        return {}
    raise KeyError(m)


def main():
    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}) + "\n")
            sys.stdout.flush(); continue
        if "id" not in msg:
            continue  # notification
        try:
            reply = {"jsonrpc": "2.0", "id": msg["id"], "result": handle(msg)}
        except KeyError as e:
            reply = {"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32601, "message": f"Method not found: {e}"}}
        sys.stdout.write(json.dumps(reply) + "\n"); sys.stdout.flush()


if __name__ == "__main__":
    if "--json" in sys.argv:
        s = snapshot()
        print(json.dumps(s, indent=1))
        sys.exit(1 if "error" in s else 0)
    if "--check" in sys.argv:
        s = snapshot()
        if "error" in s:
            print("clausage: " + s["error"]); [print(f"  {k}: {v}") for k, v in s["sources"].items()]; sys.exit(1)
        print(f"clausage: OK via {s['source']}: " + ", ".join(f"{k} {v['used_percent']:.0f}%" for k, v in s["limits"].items()))
    else:
        main()
