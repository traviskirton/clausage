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
`python3 server.py --diagnose` prints diagnostics that are safe to paste into a public bug report (report_bug uses it).
"""
import json, os, platform, re, subprocess, sys, time, urllib.error, urllib.parse, urllib.request, uuid
from datetime import datetime

VERSION = "0.4.1"  # the clausage MCP's own version (not the Clausage app's 0.0.x); bump on every deploy that changes mcp/
REPO = "traviskirton/clausage"  # where bugs go: report_bug drafts an issue here
HOME = os.path.expanduser(os.environ.get("CLAUSAGE_HOME", "~/.clausage-mcp"))
STATUSLINE_CACHE = os.path.expanduser(os.environ.get("CLAUSAGE_CACHE", os.path.join(HOME, "usage-latest.json")))
OAUTH_CACHE = os.path.join(HOME, "oauth-cache.json")
JOBS_LOG = os.path.join(HOME, "jobs.jsonl")  # one line per check_job, to calibrate job sizes later
SOURCES_LOG = os.path.join(HOME, "sources.log")
WORK_DIR = os.path.join(HOME, "work")      # the work registry: one JSON file per entry
ALARM_LABEL = "ai.clausage.alarms"         # the launchd job that runs `server.py alarm-tick` every minute
ALARM_PLIST = os.path.expanduser(os.environ.get("CLAUSAGE_ALARM_PLIST", f"~/Library/LaunchAgents/{ALARM_LABEL}.plist"))  # why a source was passed over (no tokens, no response bodies)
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


RESUME_STOP_AT = 95.0      # a resumable job pauses when the session reaches this %, leaving headroom to save progress
RESUME_WEEK_STOP_AT = 98.0
RESUME_MIN_USEFUL = 2.0    # less session than this left: not worth starting before the reset
SESSION_SECONDS = 5 * 3600


def check_resumable(snap, est, args):
    """For a job that can stop and pick up again: can it make progress now, how far will it get, when will it end?
    The verdict is about starting, not fitting: go if there's room in the session and the week."""
    lims = snap["limits"]
    sess = lims.get("session") or {}
    now = time.time()
    used = sess.get("used_percent", 0.0)
    usable_now = max(0.0, RESUME_STOP_AT - used)
    week_cap, week_limit = None, None              # how much of the job (in session %) the week still allows
    for name, lim in lims.items():
        if name == "session":
            continue
        cap = max(0.0, RESUME_WEEK_STOP_AT - lim["used_percent"]) / WEEK_PER_SESSION
        if week_cap is None or cap < week_cap:
            week_cap, week_limit = cap, (name, lim)
    notes = []
    if week_cap is not None and week_cap < RESUME_MIN_USEFUL:
        name, lim = week_limit
        verdict = "stop"
        notes.append(f"{name} is at {lim['used_percent']:.0f}%: nothing more until it resets"
                     + (f" {lim['resets_at']} (in {lim['resets_in']})" if lim.get("resets_at") else ""))
    elif usable_now < RESUME_MIN_USEFUL:
        verdict = "wait"
        notes.append(f"session is at {used:.0f}%: start after it resets"
                     + (f" {sess['resets_at']} (in {sess['resets_in']})" if sess.get("resets_at") else ""))
    else:
        verdict = "go"
    now_part = 0.0 if verdict != "go" else min(usable_now, week_cap if week_cap is not None else usable_now, est)
    remaining = max(0.0, est - now_part)
    per_session = RESUME_STOP_AT                    # a fresh session gives about this much before pausing
    later = int(-(-remaining // per_session)) if remaining > 0 else 0
    week_left_after = None if week_cap is None else max(0.0, week_cap - now_part)
    if week_cap is not None and remaining > (week_left_after or 0):
        name, lim = week_limit
        fits = now_part + (week_left_after or 0)
        notes.append(f"{name}: about {100 * fits / est:.0f}% of the job fits before the weekly reset"
                     + (f" {lim['resets_at']} (in {lim['resets_in']})" if lim.get("resets_at") else "")
                     + "; the rest continues after it")
    reset = sess.get("resets_at_unix")
    if remaining <= 0:
        finish = "this session" if verdict == "go" else "the next session"
    elif reset:
        finish = f"the session starting {_clock(reset + (later - 1) * SESSION_SECONDS)}, at the earliest"
    else:
        finish = f"after about {later} more session{'s' if later != 1 else ''}"
    others, live = committed()
    if live:
        notes.append(_others_note(others, live) + ": you share the same limits, so expect to pause sooner")
    advice = {"go": f"Start now. Pause when the session reaches ~{RESUME_STOP_AT:.0f}% (stop_at_session_percent), save "
                    "progress, and carry on after the reset: register_work with alarm_at='reset' and alarm_repeat=true.",
              "wait": "Don't start yet: register_work with status='planned' and alarm_at='reset' to begin after the reset.",
              "stop": "The week is used up: register_work with an alarm at the weekly reset, or wait for it."}[verdict]
    res = {"verdict": verdict, "advice": advice, "notes": notes, "resumable": True,
           "job_size_percent": round(est, 1), "usable_now_percent": round(usable_now, 1),
           "stop_at_session_percent": RESUME_STOP_AT,
           "covers_percent_of_job": round(min(100.0, 100 * now_part / est), 1) if est > 0 else 100.0,
           "sessions_needed": (1 if now_part > 0 else 0) + later, "est_finish": finish, **snap}
    log_job(args, est, verdict, snap)
    return res


def check_job(args):
    snap = snapshot()
    if "error" in snap:
        return snap
    if args.get("resumable"):
        return check_resumable(snap, _size(args), args)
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
    others, live = committed()
    sess = snap["limits"].get("session")
    if live and sess:
        fill = [w for w in live if w.get("resumable")]
        total = sess["used_percent"] + est + others
        sess["with_running_work_percent"] = round(total, 1)
        if fill:
            sess["resumable_jobs_running"] = len(fill)
            notes.append(_others_note(others, live) + ": they'll take the rest of the session, so yours competes "
                         "with them; it may run short")
        else:
            notes.append(_others_note(others, live) + f"; with them the session would reach ~{total:.0f}%")
        if total >= 100 or fill:
            verdict = max(verdict, "caution", key=RANK.index)
    log_job(args, est, verdict, snap)
    return {"verdict": verdict, "advice": ADVICE[verdict], "notes": notes, "assumed_cost": costs, **snap}


def log_job(args, est, verdict, snap):
    """Append the check to jobs.jsonl (mode 600). Percentages and ids only; never fails the call."""
    try:
        rec = {"at": round(time.time()), "session_id": os.environ.get("CLAUDE_CODE_SESSION_ID"),
               "project": os.environ.get("CLAUDE_PROJECT_DIR"), "size": args.get("size"),
               "estimate_session_percent": est, "description": str(args.get("description") or "")[:300],
               "resumable": bool(args.get("resumable")),
               "verdict": verdict, "source": snap["source"], "age_seconds": snap["age_seconds"],
               "used": {k: v["used_percent"] for k, v in snap["limits"].items()},
               "resets_in": {k: v.get("resets_in") for k, v in snap["limits"].items()}}
        os.makedirs(HOME, exist_ok=True)
        fd = os.open(JOBS_LOG, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a") as f:
            f.write(json.dumps(rec) + "\n")
    except Exception:
        pass


# ---------- work registry + alarm clock ----------
#
# Agents tell clausage what work they're doing or planning, so every agent can see what's committed against the limits
# (check_job counts it). clausage never runs, orders or limits anyone's work. The one exception is the alarm clock: an
# entry can carry a command the agent chose, which clausage runs at a time (or at the session reset) if the work isn't
# finished and nobody has checked in recently. What that command does is the agent's business.

QUIET_AFTER = 45 * 60          # a running entry with no check-in for this long shows as "quiet" and isn't counted
KEEP_FINISHED = 7 * 86400      # finished entries are deleted after a week
ALARM_GRACE = 120              # an alarm "at the reset" fires this long after it, so the new window has opened
REPEAT_FOR = 7 * 86400         # a repeating alarm stops this long after it was set, unless the work finishes first
STATUSES = ("running", "planned")


def _work_path(wid):
    if not re.fullmatch(r"[a-z0-9-]{1,40}", str(wid or "")):
        raise ValueError("bad work id")
    return os.path.join(WORK_DIR, f"{wid}.json")


def _work_load(wid):
    try:
        with open(_work_path(wid)) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _work_save(w):
    os.makedirs(WORK_DIR, exist_ok=True)
    _write_private(_work_path(w["id"]), w)


def _work_all():
    out = []
    try:
        names = os.listdir(WORK_DIR)
    except OSError:
        return out
    for n in names:
        if n.endswith(".json"):
            w = _work_load(n[:-5])
            if isinstance(w, dict) and w.get("id"):
                out.append(w)
    return sorted(out, key=lambda w: w.get("created", 0))


def _session_reset():
    lim = (snapshot().get("limits") or {}).get("session") or {}
    return lim.get("resets_at_unix")


def _when(v, now=None):
    """'reset' | 'HH:MM' (next one, local) | ISO time | unix seconds -> unix seconds."""
    now = now or time.time()
    if v in (None, ""):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    v = str(v).strip()
    if v == "reset":
        r = _session_reset()
        return (r or now + 5 * 3600) + ALARM_GRACE
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", v)
    if m:
        t = datetime.now().replace(hour=int(m[1]), minute=int(m[2]), second=0, microsecond=0).timestamp()
        return t if t > now else t + 86400
    t = _ts(v)
    if t is None:
        raise ValueError(f"can't read time {v!r}: use 'reset', HH:MM or an ISO time")
    return t


def _size(args):
    est = args.get("estimate_session_percent")
    if est is None:
        est = SIZES.get(args.get("size") or "medium", 10)
    return float(est)


def _work_view(w, now):
    v = {k: w.get(k) for k in ("id", "title", "project", "status", "size_percent", "note") if w.get(k) is not None}
    if w.get("resumable"):
        v["resumable"] = True     # size_percent is the whole job; it pauses at the limit and continues after the reset
    v["registered"] = _clock(w["created"])
    if w["status"] == "running":
        age = now - w.get("heartbeat", w["created"])
        v["last_check_in"] = _dur(age) + " ago"
        if age > QUIET_AFTER:
            v["status"] = "quiet"
    if w.get("start_at"):
        v["start_at"] = _clock(w["start_at"])
    a = w.get("alarm")
    if a:
        v["alarm"] = {"at": _clock(a["at"]) if a.get("at") else None, "command": a["command"],
                      "repeat": a.get("repeat", False), "state": a.get("state", "set")}
        if a.get("fired_at"):
            v["alarm"]["last_fired"] = _clock(a["fired_at"])
    return v


def _alive(w, now):
    return w["status"] == "running" and now - w.get("heartbeat", w["created"]) <= QUIET_AFTER


def committed(exclude=None, now=None):
    """(session % committed by running work that has checked in recently, those entries). Resumable entries aren't
    in the % (they have no fixed share: they use whatever is left); callers count them separately."""
    now = now or time.time()
    live = [w for w in _work_all() if w.get("finished") is None and w["id"] != exclude and _alive(w, now)]
    return round(sum(w.get("size_percent") or 0 for w in live if not w.get("resumable")), 1), live


def _others_note(pct, live):
    """One sentence on the other running work: fixed-size jobs as a %, resumable ones as 'use what's left'."""
    fixed = [w for w in live if not w.get("resumable")]
    fill = [w for w in live if w.get("resumable")]
    parts = []
    if fixed:
        parts.append(f"{len(fixed)} other registered job{'s' if len(fixed) != 1 else ''} running (~{pct:.0f}% of a session)")
    if fill:
        parts.append(f"{len(fill)} resumable job{'s' if len(fill) != 1 else ''} using whatever is left of the session")
    return " and ".join(parts)


def alarms_enabled():
    return os.path.exists(ALARM_PLIST)


def register_work(args):
    title = str(args.get("title") or "").strip()
    if not title:
        return {"error": "title is required (what the work is)."}
    status = args.get("status") or "running"
    if status not in STATUSES:
        return {"error": f"status must be one of {', '.join(STATUSES)}."}
    now = time.time()
    project = args.get("project_dir") or os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()
    slug = re.sub(r"[^a-z0-9]+", "-", os.path.basename(project.rstrip("/")).lower()).strip("-")[:24] or "work"
    w = {"id": f"{slug}-{uuid.uuid4().hex[:6]}", "title": title[:200], "project": project, "status": status,
         "size_percent": _size(args), "created": now, "heartbeat": now, "finished": None,
         "session_id": os.environ.get("CLAUDE_CODE_SESSION_ID"), "resumable": bool(args.get("resumable"))}
    try:
        if args.get("start_at"):
            w["start_at"] = _when(args["start_at"], now)
        if args.get("alarm_command") or args.get("alarm_at"):
            if not (args.get("alarm_command") and args.get("alarm_at")):
                return {"error": "an alarm needs both alarm_at and alarm_command."}
            w["alarm"] = {"at": _when(args["alarm_at"], now), "at_spec": str(args["alarm_at"]),
                          "command": str(args["alarm_command"]), "cwd": args.get("alarm_cwd") or project,
                          "repeat": bool(args.get("alarm_repeat")), "state": "set"}
    except ValueError as e:
        return {"error": str(e)}
    _work_save(w)
    res = {"registered": w["id"], "entry": _work_view(w, now), **work_picture(exclude=w["id"])}
    if w.get("alarm") and not alarms_enabled():
        res["warning"] = ("Alarms aren't switched on, so this alarm won't fire. Run "
                          "`curl -fsSL https://clausage.ai/mcp/install.sh | sh -s -- --alarms` (or `sh install.sh --alarms`).")
    return res


def update_work(args):
    w = _work_load(args.get("id"))
    if not w:
        return {"error": f"no work entry {args.get('id')!r}"}
    if w.get("finished"):
        return {"error": f"{w['id']} is already finished ({w['finished']})."}
    now = time.time()
    w["heartbeat"] = now
    if args.get("status") in STATUSES:
        w["status"] = args["status"]
    if args.get("note"):
        w["note"] = str(args["note"])[:300]
    if args.get("resumable") is not None:
        w["resumable"] = bool(args["resumable"])
    if args.get("estimate_session_percent") is not None or args.get("size"):
        w["size_percent"] = _size(args)
    _work_save(w)
    return {"updated": w["id"], "entry": _work_view(w, now)}


def finish_work(args):
    w = _work_load(args.get("id"))
    if not w:
        return {"error": f"no work entry {args.get('id')!r}"}
    outcome = args.get("outcome") or "done"
    if outcome not in ("done", "abandoned"):
        return {"error": "outcome must be done or abandoned."}
    w["finished"], w["finished_at"] = outcome, time.time()
    if args.get("note"):
        w["note"] = str(args["note"])[:300]
    _work_save(w)
    return {"finished": w["id"], "outcome": outcome}


def work_picture(exclude=None):
    now = time.time()
    entries, finished = [], []
    for w in _work_all():
        if w.get("finished"):
            if now - w.get("finished_at", now) > KEEP_FINISHED:
                try:
                    os.remove(_work_path(w["id"]))
                except OSError:
                    pass
            continue
        if w["id"] != exclude:
            entries.append(_work_view(w, now))
    pct, live = committed(exclude, now)
    projects = {w["project"] for w in live}
    pic = {"other_work" if exclude else "work": entries,
           "running_now": f"{len(live)} running in {len(projects)} project{'s' if len(projects) != 1 else ''}, "
                          f"about {pct:.0f}% of a session committed"
                          + (f", plus {n} resumable using whatever is left" if (n := sum(1 for w in live if w.get("resumable"))) else ""),
           "alarms_enabled": alarms_enabled()}
    return pic


def list_work(args):
    snap = snapshot()
    res = work_picture()
    if "error" not in snap:
        lim = snap["limits"].get("session") or {}
        res["session"] = {k: lim.get(k) for k in ("used_percent", "left_percent", "resets_at", "resets_in")}
    return res


def _notify(title, text):
    if os.environ.get("CLAUSAGE_NO_NOTIFY"):
        return
    t, x = title.replace('"', "'"), text.replace('"', "'")[:200]
    try:
        subprocess.run(["osascript", "-e", f'display notification "{x}" with title "{t}"'],
                       capture_output=True, timeout=10)
    except Exception:
        pass


def alarm_tick():
    """Run by launchd every minute. Fires due alarms: work that isn't finished and hasn't checked in recently gets its
    own command run, once (or at every session reset with repeat). Never runs anything else."""
    now = time.time()
    fired = []
    for w in _work_all():
        a = w.get("alarm")
        if not a or w.get("finished") or a.get("state") == "done" or not a.get("at") or a["at"] > now:
            continue
        snap = snapshot()
        sess = (snap.get("limits") or {}).get("session") or {}
        if sess.get("left_percent") is not None and sess["left_percent"] < 2 and sess.get("resets_at_unix"):
            a["at"] = sess["resets_at_unix"] + ALARM_GRACE          # still at the limit: try again after the reset
            a["state"] = "waiting for reset"
            _work_save(w)
            continue
        if _alive(w, now):
            note = "skipped: the work checked in recently, so it's still going"
        else:
            logdir = os.path.join(WORK_DIR, "logs")
            os.makedirs(logdir, exist_ok=True)
            log = os.path.join(logdir, f"{w['id']}-{datetime.now():%Y%m%d-%H%M}.log")
            env = dict(os.environ, CLAUSAGE_WORK_ID=w["id"])
            try:
                with open(log, "ab") as f:
                    p = subprocess.Popen(["/bin/zsh", "-lc", a["command"]], cwd=a.get("cwd") or w["project"], env=env,
                                         stdin=subprocess.DEVNULL, stdout=f, stderr=subprocess.STDOUT,
                                         start_new_session=True)
                note = f"fired (pid {p.pid}, log {log})"
                w["status"], w["heartbeat"] = "running", now   # give the woken work time to check in
                a["fired_at"], a["pid"], a["log"] = now, p.pid, log
                fired.append(w["id"])
                _notify("clausage: alarm fired", w["title"])
            except OSError as e:
                note = f"failed to start: {e}"
                _notify("clausage: alarm failed", f"{w['title']}: {e}")
        a.setdefault("history", []).append(f"{_clock(now)} {note}")
        a["history"] = a["history"][-20:]
        if a.get("repeat") and now - w["created"] < REPEAT_FOR:
            r = _session_reset()
            a["at"] = (r + ALARM_GRACE) if r and r + ALARM_GRACE > now else now + 5 * 3600
            a["state"] = "set"
        else:
            a["state"] = "done"
        _work_save(w)
    return fired


# ---------- bug reports ----------
#
# Anyone's agent can report a clausage problem to the project's GitHub issues. clausage only drafts: the agent shows
# the user, and the user files it (the issue is public, under their own GitHub account). The diagnostics are built to
# be safe to post: versions, ages, which sources worked and why not; never tokens, usage numbers, emails, project
# names or the user's paths.

AGENT_MARK = "Drafted by an AI agent with clausage report_bug."
APP_INFO = "/Applications/Clausage.app/Contents/Info.plist"


def _scrub(text):
    home = os.path.expanduser("~")
    text = str(text).replace(home, "~")
    user = os.path.basename(home)
    if len(user) > 2:
        text = re.sub(rf"\b{re.escape(user)}\b", "<user>", text)
    text = re.sub(r"[\w.+-]+@[\w-]+\.[\w.]+", "<email>", text)
    return re.sub(r"(sk-ant-[\w-]+|Bearer\s+\S+|sessionKey=\S+)", "<redacted>", text)


def _age(path):
    try:
        return _dur(time.time() - os.path.getmtime(path)) + " old"
    except OSError:
        return "missing"


def diagnose():
    """A report that's safe to paste into a public issue."""
    d = {"clausage_mcp": VERSION, "python": platform.python_version(), "macos": platform.mac_ver()[0] or platform.platform()}
    try:
        r = subprocess.run(["/usr/bin/defaults", "read", APP_INFO, "CFBundleShortVersionString"],
                           capture_output=True, text=True, timeout=5)
        d["clausage_app"] = r.stdout.strip() or "not installed"
    except Exception:
        d["clausage_app"] = "unknown"
    app = {"usage file": _age(APP_FILE), "history file": _age(APP_HISTORY_FILE)}
    try:
        with open(APP_FILE) as f:
            a = json.load(f)
        app.update(signed_in=bool(a.get("connected")) and not a.get("cleared"), sample_mode=bool(a.get("sample")),
                   refresh_minutes=a.get("refreshMinutes"), limits=[l.get("kind") for l in a.get("limits") or []])
    except Exception:
        pass
    d["app files"] = app
    snap = snapshot()
    if "error" in snap:
        d["usage"] = {"error": snap["error"], "sources": snap.get("sources")}
    else:
        d["usage"] = {"source": snap["source"], "age_seconds": snap["age_seconds"], "limits": sorted(snap["limits"]),
                      "skipped_sources": snap.get("skipped_sources")}
    try:
        d["recent source failures"] = open(SOURCES_LOG).read().splitlines()[-8:]
    except OSError:
        d["recent source failures"] = []
    d["statusline cache"] = _age(STATUSLINE_CACHE)   # only written when the optional shim is switched on
    d["alarms"] = "on" if alarms_enabled() else "off"
    d["work entries"] = len([w for w in _work_all() if not w.get("finished")])
    return json.loads(_scrub(json.dumps(d)))


def report_bug(args):
    title = str(args.get("title") or "").strip()
    what = str(args.get("what_happened") or "").strip()
    if not title or not what:
        return {"error": "title and what_happened are required."}
    sections = [("What happened", what), ("Steps or command", args.get("steps")),
                ("Expected", args.get("expected")), ("Error text", args.get("error_text"))]
    body = "\n\n".join(f"### {h}\n\n{_scrub(v).strip()}" for h, v in sections if v)
    body += ("\n\n### Diagnostics (`clausage --diagnose`)\n\n```json\n" + json.dumps(diagnose(), indent=1)
             + "\n```\n\n" + AGENT_MARK + "\n")
    title = _scrub(title)[:120]
    os.makedirs(HOME, exist_ok=True)
    draft = os.path.join(HOME, "bug-report.md")
    with open(draft, "w") as f:
        f.write(body)
    q = urllib.parse.quote
    words = " ".join(re.findall(r"[A-Za-z0-9_]{4,}", title)[:5])
    url_body = body if len(body) < 6000 else body[:6000] + "\n\n(cut to fit a link: paste the rest from the draft file)"
    return {
        "title": title, "body": body, "draft_file": _scrub(draft),
        "step_1_check_duplicates": f"https://github.com/{REPO}/issues?q=" + q(f"is:issue {words}"),
        "step_2_file_with_gh": f"gh issue create -R {REPO} --title {json.dumps(title)} --body-file {_scrub(draft)}",
        "step_2_or_open_link": (f"https://github.com/{REPO}/issues/new?template=agent-report.md&title={q(title)}"
                                f"&body={q(url_body)}"),
        "instructions": ("Check the duplicate search first. The issue is public, under the user's GitHub account: "
                         "show them the draft and file it with their OK, unless their instructions already allow "
                         "filing clausage issues, in which case file it right away. Use step_2_file_with_gh if `gh` is signed "
                         "in, otherwise give them step_2_or_open_link. If an open issue already matches, add a "
                         "comment there instead (gh issue comment <n> -R " + REPO + " --body-file <draft>). Then tell "
                         "them the issue link, and don't work around the problem in their code meanwhile."),
    }


TOOLS = [
    {"name": "get_usage",
     "description": "Current Claude plan usage: 5-hour session, weekly, and per-model weekly limits: percent used/left, reset time, even-pace mark, projected runout. Call before planning long work.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "get_history",
     "description": "Past weekly usage (All models) recorded by the Clausage Mac app: per week the final % (or so far), peak, and % used each day. Newest week first. Use for 'how much did I use last week', comparing weeks, or which days were heavy.",
     "inputSchema": {"type": "object", "properties": {
         "weeks": {"type": "integer", "description": "How many weeks back, the current one included (default 4)."}}}},
    {"name": "check_job",
     "description": "Before starting a big job, check it fits in the remaining session and weekly limits. Returns verdict go/caution/wait/stop with reasons. Give estimate_session_percent (share of a 5h session the job will use; can be over 100) or size small(2%)/medium(10%)/large(30%)/overnight(60%). Size it honestly. If the job can stop and pick up again later (a loop, a batch, work with progress notes), set resumable=true: the verdict then says whether it can make progress now (not whether it all fits), with usable_now_percent, stop_at_session_percent (pause there), covers_percent_of_job, sessions_needed and est_finish.",
     "inputSchema": {"type": "object", "properties": {
         "estimate_session_percent": {"type": "number"},
         "resumable": {"type": "boolean", "description": "The job can pause at the limit and continue after the reset."},
         "size": {"type": "string", "enum": list(SIZES)},
         "description": {"type": "string", "description": "What the job is (for the record)."}}}},
    {"name": "register_work",
     "description": "Tell clausage about work you're doing or planning (any project), so every agent can see what's committed against the limits; check_job counts running work. Returns an id: call update_work with it now and then to check in (an entry with no check-in for 45 min shows as quiet and stops counting), and finish_work when done. Optional alarm: clausage runs alarm_command at alarm_at ('reset' = just after the 5-hour session reset, 'HH:MM', or ISO) if the work isn't finished and hasn't checked in recently, e.g. to continue overnight after a limit: alarm_command='claude -p \"Continue the work in PROGRESS.md; check in with clausage update_work id=$CLAUSAGE_WORK_ID\" --permission-mode auto'. alarm_repeat=true re-arms it at every reset until the work is finished. clausage never runs, orders or limits work otherwise.",
     "inputSchema": {"type": "object", "required": ["title"], "properties": {
         "title": {"type": "string", "description": "What the work is."},
         "project_dir": {"type": "string", "description": "Repo the work is in (default: this session's project)."},
         "status": {"type": "string", "enum": list(STATUSES), "description": "running now (default) or planned for later."},
         "size": {"type": "string", "enum": list(SIZES)},
         "estimate_session_percent": {"type": "number", "description": "Share of a 5-hour session it will use."},
         "resumable": {"type": "boolean", "description": "It pauses at the limit and continues after the reset, so it uses whatever is left rather than a fixed share (others see it that way)."},
         "start_at": {"type": "string", "description": "For planned work: 'reset', 'HH:MM' or ISO."},
         "alarm_at": {"type": "string", "description": "'reset', 'HH:MM' or ISO."},
         "alarm_command": {"type": "string", "description": "Shell command to run (zsh -lc) in alarm_cwd. Gets CLAUSAGE_WORK_ID."},
         "alarm_cwd": {"type": "string"},
         "alarm_repeat": {"type": "boolean"}}}},
    {"name": "update_work",
     "description": "Check in on registered work (keeps it counted as running). Optionally change its status, size or note.",
     "inputSchema": {"type": "object", "required": ["id"], "properties": {
         "id": {"type": "string"}, "status": {"type": "string", "enum": list(STATUSES)}, "note": {"type": "string"},
         "resumable": {"type": "boolean"},
         "size": {"type": "string", "enum": list(SIZES)}, "estimate_session_percent": {"type": "number"}}}},
    {"name": "finish_work",
     "description": "Mark registered work done or abandoned. Its alarm, if any, won't fire again.",
     "inputSchema": {"type": "object", "required": ["id"], "properties": {
         "id": {"type": "string"}, "outcome": {"type": "string", "enum": ["done", "abandoned"]}, "note": {"type": "string"}}}},
    {"name": "report_bug",
     "description": f"When clausage itself fails, hangs or returns something wrong, draft a bug report for its GitHub project ({REPO}). Returns the title and body with safe diagnostics (no tokens, usage numbers, emails or paths), a duplicate search link, a gh command and a pre-filled issue link. Show the user the draft and file only with their OK; the issue is public.",
     "inputSchema": {"type": "object", "required": ["title", "what_happened"], "properties": {
         "title": {"type": "string", "description": "Short summary of the problem."},
         "what_happened": {"type": "string", "description": "What you did, what clausage did, when. No private details."},
         "steps": {"type": "string", "description": "The tool call or command, if it reproduces."},
         "expected": {"type": "string"},
         "error_text": {"type": "string", "description": "The exact error clausage returned."}}}},
    {"name": "list_work",
     "description": "All registered work across projects: running (with last check-in), quiet, planned, alarms, and the session % committed by running work.",
     "inputSchema": {"type": "object", "properties": {}}},
]

INSTRUCTIONS = ("clausage reports the user's Claude plan limits (5-hour session and weekly). "
                "Before starting big work (subagents, workflows, /loop, long renders or builds, overnight runs, "
                "multi-file refactors) call check_job with a size or estimate and tell the user the verdict if it is "
                "not 'go'. Size jobs honestly; for work that can pause and continue after a reset, pass "
                "resumable=true instead of shrinking the estimate. Call get_usage when the user asks how much is left or what fits before a reset. "
                "Call get_history for past weeks (last week's total, heavy days, week-to-week comparisons). "
                "Scripts and background jobs (launchd, cron, loops, headless claude -p) read usage by running "
                "`python3 ~/.clausage-mcp/server.py --json`, which prints what get_usage returns. Don't import "
                "server.py, set its CLAUSAGE_* overrides, skip its sources, or call Anthropic's usage endpoint "
                "yourself. If clausage fails, hangs or returns something wrong, don't work around it: call report_bug "
                "and file it on GitHub (gh, or the link it returns). Ask the user first unless their instructions "
                "already allow filing clausage issues; it gets fixed in clausage. "
                "Register work that will run a while (register_work; check in with update_work; finish_work at the "
                "end) so other agents see it, and call list_work to see what else is running. Work runs in parallel: "
                "nothing waits in line. Mark work that pauses at the limit and continues later resumable=true (in "
                "check_job and register_work). To carry on after a usage reset or while the user is away, give the entry an "
                "alarm (alarm_at='reset', alarm_command, alarm_repeat for overnight), write your progress notes and "
                "commit first: the alarm starts a fresh process that knows only what's on disk. Don't use "
                "CronCreate, ScheduleWakeup or sleep loops for this; they die with the session. Scripts can do the "
                "same with `python3 ~/.clausage-mcp/server.py work <tool> key=value ...`.")


def handle(msg):
    m, p = msg.get("method"), msg.get("params") or {}
    if m == "initialize":
        return {"protocolVersion": p.get("protocolVersion", "2025-06-18"), "capabilities": {"tools": {}},
                "serverInfo": {"name": "clausage", "version": VERSION}, "instructions": INSTRUCTIONS}
    if m == "tools/list":
        return {"tools": TOOLS}
    if m == "tools/call":
        name, args = p.get("name"), p.get("arguments") or {}
        tools = {"get_usage": lambda: snapshot(), "check_job": lambda: check_job(args), "get_history": lambda: history(args),
                 "register_work": lambda: register_work(args), "update_work": lambda: update_work(args),
                 "finish_work": lambda: finish_work(args), "list_work": lambda: list_work(args),
                 "report_bug": lambda: report_bug(args)}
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


def _cli_work(argv):
    """server.py work <register_work|update_work|finish_work|list_work> key=value ... -> JSON."""
    fns = {"register_work": register_work, "update_work": update_work, "finish_work": finish_work, "list_work": list_work}
    name = argv[0] if argv else ""
    name = name if name in fns else f"{name}_work" if f"{name}_work" in fns else None
    if not name:
        print("usage: server.py work register|update|finish|list key=value ...", file=sys.stderr)
        return 2
    args = {}
    for kv in argv[1:]:
        k, _, v = kv.partition("=")
        args[k] = {"true": True, "false": False}.get(v, v)
        if k == "estimate_session_percent":
            args[k] = float(v)
    res = fns[name](args)
    print(json.dumps(res, indent=1))
    return 1 if "error" in res else 0


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "work":
        sys.exit(_cli_work(sys.argv[2:]))
    if len(sys.argv) > 1 and sys.argv[1] == "alarm-tick":
        alarm_tick()
        sys.exit(0)
    if "--diagnose" in sys.argv:
        print(json.dumps(diagnose(), indent=1))
        sys.exit(0)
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
