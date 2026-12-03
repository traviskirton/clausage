"""clausage MCP tests: stdlib unittest, no network beyond localhost, no real credentials.
Run: python3 -m unittest discover -s tests -v   (from mcp/)
"""
import http.server, io, json, os, urllib.parse, shutil, subprocess, sys, tempfile, threading, time, unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import server  # noqa: E402

SENTINEL = "sk-ant-oat-SENTINEL-DO-NOT-LEAK-123"


def iso(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat().replace("+00:00", "Z")


class FakeAPI(http.server.BaseHTTPRequestHandler):
    status, body, delay, hits, headers_seen = 200, b"{}", 0, 0, None

    def do_GET(self):
        FakeAPI.hits += 1
        FakeAPI.headers_seen = dict(self.headers)
        time.sleep(FakeAPI.delay)
        self.send_response(FakeAPI.status); self.end_headers(); self.wfile.write(FakeAPI.body)

    def log_message(self, *a):
        pass


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeAPI)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.creds = os.path.join(self.tmp, "creds.json")
        os.environ["CLAUSAGE_CREDENTIALS_FILE"] = self.creds
        server.HOME = os.path.join(self.tmp, "home")
        server.OAUTH_CACHE = os.path.join(server.HOME, "oauth-cache.json")
        server.JOBS_LOG = os.path.join(server.HOME, "jobs.jsonl")
        server.STATUSLINE_CACHE = os.path.join(server.HOME, "usage-latest.json")
        server.APP_HISTORY_FILE = os.path.join(self.tmp, "app-history.json")
        server.APP_FILE = os.path.join(self.tmp, "app-usage.json")
        server.SOURCES_LOG = os.path.join(server.HOME, "sources.log")
        server.WORK_DIR = os.path.join(server.HOME, "work")
        server.ALARM_PLIST = os.path.join(self.tmp, "alarms.plist")
        os.environ["CLAUSAGE_NO_NOTIFY"] = "1"
        server.API_BASE = "http://127.0.0.1:%d" % self.httpd.server_port
        FakeAPI.status, FakeAPI.delay, FakeAPI.hits, FakeAPI.headers_seen = 200, 0, 0, None
        self.now = time.time()
        self.api({"five_hour": {"utilization": 40, "resets_at": iso(self.now + 3600)},
                  "seven_day": {"utilization": 50, "resets_at": iso(self.now + 3 * 86400)},
                  "seven_day_opus": None, "seven_day_sonnet": {"utilization": 20, "resets_at": iso(self.now + 3 * 86400)}})
        self.write_creds()

    def tearDown(self):
        shutil.rmtree(self.tmp)
        os.environ.pop("CLAUSAGE_CREDENTIALS_FILE", None)

    def api(self, obj, status=200):
        FakeAPI.body = obj if isinstance(obj, bytes) else json.dumps(obj).encode()
        FakeAPI.status = status

    def write_creds(self, token=SENTINEL, scopes=("user:inference", "user:profile"), expires_in=3600):
        o = {"claudeAiOauth": {"accessToken": token, "refreshToken": "r-" + SENTINEL,
                               "expiresAt": int((self.now + expires_in) * 1000), "scopes": list(scopes)}}
        with open(self.creds, "w") as f:
            json.dump(o, f)

    def write_app(self, age=60, session=10, **over):
        snap = {"connected": True, "updated": iso(self.now - age), "refreshMinutes": 1, "limits": [
            {"kind": "session", "percent": session, "resetsAt": iso(self.now + 7200), "shortTitle": "Session"},
            {"kind": "weekly_all", "percent": 93, "resetsAt": iso(self.now + 86400), "shortTitle": "Weekly · All"},
            {"kind": "weekly_scoped", "percent": 76, "resetsAt": iso(self.now + 86400), "shortTitle": "Weekly · Fable"}]}
        snap.update(over)
        with open(server.APP_FILE, "w") as f:
            json.dump(snap, f)

    def write_statusline(self, age=30, used=33):
        os.makedirs(server.HOME, exist_ok=True)
        with open(server.STATUSLINE_CACHE, "w") as f:
            json.dump({"at": self.now - age, "rate_limits": {
                "five_hour": {"used_percentage": used, "resets_at": self.now + 1000}}}, f)


class TestOAuth(Base):
    def test_ok_maps_utilization_and_headers(self):
        s = server.snapshot()
        self.assertEqual(s["source"], "oauth")
        self.assertEqual(s["limits"]["session"]["used_percent"], 40)
        self.assertEqual(s["limits"]["week"]["used_percent"], 50)
        self.assertEqual(s["limits"]["week_sonnet"]["used_percent"], 20)
        self.assertNotIn("week_opus", s["limits"])  # null window skipped
        h = {k.lower(): v for k, v in FakeAPI.headers_seen.items()}
        self.assertEqual(h["authorization"], "Bearer " + SENTINEL)
        self.assertEqual(h["anthropic-beta"], "oauth-2025-04-20")
        self.assertTrue(h["user-agent"].startswith("clausage-mcp/"))

    def test_limits_array_shape(self):
        self.api({"limits": [
            {"kind": "session", "percent": 11, "resets_at": iso(self.now + 3600)},
            {"kind": "weekly_all", "percent": 93, "resets_at": iso(self.now + 86400)},
            {"kind": "weekly_scoped", "percent": 76, "resets_at": iso(self.now + 86400),
             "scope": {"model": {"display_name": "Fable"}}},
            {"kind": "weekly_scoped", "percent": 5, "scope": None},
            {"kind": "mystery", "percent": 1}],
            "seven_day_breakdown": {"utilization": 99}, "seven_day_oauth_apps": {"utilization": 3, "resets_at": None}})
        s = server.snapshot()["limits"]
        self.assertEqual((s["session"]["used_percent"], s["week"]["used_percent"]), (11, 93))
        self.assertEqual(s["week_fable"]["used_percent"], 76)
        self.assertEqual(s["week_scoped"]["used_percent"], 5)
        self.assertEqual(s["week_oauth_apps"]["used_percent"], 3)
        self.assertNotIn("week_breakdown", s)
        r = server.check_job({"size": "small"})
        self.assertEqual(r["verdict"], "caution")  # week_fable 76 + 0.4 fine, week 93.4 -> caution

    def test_ttl_cache_skips_network(self):
        server.snapshot(); server.snapshot()
        self.assertEqual(FakeAPI.hits, 1)

    def test_cache_file_private_and_tokenless(self):
        server.snapshot()
        self.assertEqual(os.stat(server.OAUTH_CACHE).st_mode & 0o777, 0o600)
        self.assertNotIn(SENTINEL, open(server.OAUTH_CACHE).read())

    def test_429_backs_off(self):
        self.api({}, 429)
        s = server.snapshot()
        self.assertIn("HTTP 429", s["sources"]["oauth"])
        server.snapshot()
        self.assertEqual(FakeAPI.hits, 1)  # second call did not hit the endpoint

    def test_failures_fall_through_to_statusline(self):
        self.write_statusline()
        for status, body in [(401, b"{}"), (500, b"{}"), (200, b"not json"), (200, b"[1,2]")]:
            with self.subTest(status=status, body=body):
                if os.path.exists(server.OAUTH_CACHE):
                    os.remove(server.OAUTH_CACHE)
                self.api(body, status)
                s = server.snapshot()
                self.assertEqual(s["source"], "statusline")
                self.assertIn("oauth", s["skipped_sources"])

    def test_timeout_falls_through(self):
        self.write_statusline()
        FakeAPI.delay = 6
        t = time.time(); s = server.snapshot()
        self.assertLess(time.time() - t, 10)
        self.assertEqual(s["source"], "statusline")
        FakeAPI.delay = 0

    def test_non_subscriber_empty_body(self):
        self.api({})
        s = server.snapshot()
        self.assertIn("no plan limits", s["sources"]["oauth"])

    def test_credentials_problems(self):
        cases = [("expired", dict(expires_in=10), "expired"),
                 ("scope", dict(scopes=("user:inference",)), "user:profile"),
                 ("no token", dict(token=None), "no OAuth token")]
        for name, kw, msg in cases:
            with self.subTest(name):
                self.write_creds(**kw)
                self.assertIn(msg, server.snapshot()["sources"]["oauth"])
        os.remove(self.creds)
        self.assertIn("no Claude Code login", server.snapshot()["sources"]["oauth"])
        open(self.creds, "w").write("garbage")
        self.assertIn("unreadable", server.snapshot()["sources"]["oauth"])
        self.assertEqual(FakeAPI.hits, 0)

    def test_keychain_stub(self):
        """macOS path: `security` failing (exit 44) falls back to the credentials file location."""
        os.environ.pop("CLAUSAGE_CREDENTIALS_FILE")
        bindir = os.path.join(self.tmp, "bin"); os.makedirs(bindir)
        stub = os.path.join(bindir, "security")
        open(stub, "w").write("#!/bin/sh\nexit 44\n"); os.chmod(stub, 0o755)
        env = {"PATH": bindir + os.pathsep + os.environ["PATH"], "CLAUDE_CONFIG_DIR": self.tmp}
        old = {k: os.environ.get(k) for k in env}
        os.environ.update(env)
        try:
            shutil.copy(self.creds, os.path.join(self.tmp, ".credentials.json"))
            self.assertEqual(server.read_credentials(), SENTINEL)
            os.remove(os.path.join(self.tmp, ".credentials.json"))
            with self.assertRaises(server.SourceError):
                server.read_credentials()
        finally:
            for k, v in old.items():
                os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)


class TestAppFirst(Base):
    """The app is the one poller: while its file is fresh, nothing asks Anthropic."""
    def test_fresh_app_file_wins_without_network(self):
        self.write_app()
        for _ in range(3):
            self.assertEqual(server.snapshot()["source"], "app")
        self.assertEqual(FakeAPI.hits, 0)

    def test_stale_or_signed_out_app_falls_back_to_oauth(self):
        for name, kw in [("stale", dict(age=300)), ("signed out", dict(connected=False))]:
            with self.subTest(name):
                self.write_app(**kw)
                s = server.snapshot()
                self.assertEqual(s["source"], "oauth")
                self.assertIn("app", s["skipped_sources"])

    def test_age_limit_follows_refresh_setting(self):
        self.write_app(age=20 * 60, refreshMinutes=15)   # 2 x 15 min + 2 min = 32 min allowed
        self.assertEqual(server.snapshot()["source"], "app")
        self.write_app(age=20 * 60, refreshMinutes=5)    # 12 min allowed
        self.assertEqual(server.snapshot()["source"], "oauth")

    def test_never_opens_the_app_group(self):
        # A background program opening the app's App Group gets a macOS access prompt and hangs (2026-12-03).
        src = open(os.path.join(ROOT, "server.py")).read()
        self.assertNotIn("Group Containers", src)
        self.assertNotIn("plistlib", src)


class TestSourcesLog(Base):
    def test_logs_failures_once_and_says_which_source_won(self):
        self.api({}, 500)
        self.write_statusline()
        server.snapshot()
        os.remove(server.OAUTH_CACHE) if os.path.exists(server.OAUTH_CACHE) else None
        server.snapshot()
        lines = open(server.SOURCES_LOG).read().splitlines()
        self.assertEqual(len(lines), 1)                   # same failure again: not repeated
        self.assertIn("used=statusline", lines[0])
        self.assertIn("app: Clausage app not running", lines[0])
        self.assertIn("oauth: ", lines[0])
        self.assertNotIn(SENTINEL, open(server.SOURCES_LOG).read())

    def test_nothing_logged_when_first_source_works(self):
        self.write_app()
        server.snapshot()
        self.assertFalse(os.path.exists(server.SOURCES_LOG))


class TestApp(Base):
    def setUp(self):
        super().setUp()
        os.remove(self.creds)  # force past oauth

    def test_fresh(self):
        self.write_app()
        s = server.snapshot()
        self.assertEqual(s["source"], "app")
        self.assertEqual(s["limits"]["session"]["used_percent"], 10)
        self.assertEqual(s["limits"]["week"]["used_percent"], 93)
        self.assertEqual(s["limits"]["week_fable"]["used_percent"], 76)
        self.assertEqual(s["limits"]["week"]["status"], "warn")

    def test_rejected(self):
        for name, kw in [("stale", dict(age=3600)), ("sample", dict(sample="x")),
                         ("cleared", dict(cleared=True)), ("disconnected", dict(connected=False))]:
            with self.subTest(name):
                self.write_app(**kw)
                self.assertIn("app", server.snapshot()["sources"])

    def test_missing_and_garbage(self):
        self.assertIn("not installed", server.snapshot()["sources"]["app"])
        open(server.APP_FILE, "wb").write(b"garbage")
        self.assertIn("unreadable", server.snapshot()["sources"]["app"])
        open(server.APP_FILE, "w").write("[1]")
        self.assertIn("unreadable", server.snapshot()["sources"]["app"])


class TestHistory(Base):
    def setUp(self):
        super().setUp()
    def week(self, start, pcts, step=3600):
        return {"start": start, "resetsAt": start + 7 * 86400, "samples": len(pcts),
                "readings": [{"t": start + 60 + i * step, "pct": p} for i, p in enumerate(pcts)]}

    def write(self, weeks, keep=None):
        d = {"weeks": weeks, "owner": "org"}
        if keep is not None:
            d["keepWeeks"] = keep
        with open(server.APP_HISTORY_FILE, "w") as f:
            json.dump(d, f)

    def test_last_week_and_days(self):
        cur = self.now - 86400
        last = self.week(cur - 7 * 86400, [10, 30, 55, 95], step=86400)
        self.write([last, self.week(cur, [0, 4])])
        h = server.history({})
        self.assertEqual(h["weeks_available"], 2)
        now_w, last_w = h["weeks"]
        self.assertTrue(now_w["current"]); self.assertIn("resets_in", now_w)
        self.assertEqual(now_w["so_far_percent"], 4)
        self.assertFalse(last_w["current"]); self.assertNotIn("resets_at", last_w)
        self.assertEqual(last_w["final_percent"], 95)
        self.assertEqual([d["used_percent"] for d in last_w["days"]], [10, 20, 25, 40])
        self.assertEqual(h["kept_weeks"], 2)

    def test_weeks_limit_and_keep(self):
        base = self.now - 30 * 86400
        weeks = [self.week(base + i * 7 * 86400, [p]) for i, p in enumerate([50, 60, 70, 80])]
        self.write(list(reversed(weeks)), keep=13)  # order in the file doesn't matter
        h = server.history({"weeks": 3})
        self.assertEqual(h["weeks_available"], 4)
        self.assertEqual([w["final_percent"] for w in h["weeks"]], [80, 70, 60])
        self.assertEqual(h["kept_weeks"], 13)
        self.assertEqual(server.history({"weeks": "junk"})["weeks"][0]["final_percent"], 80)

    def test_early_reset_day(self):
        start = self.now - 10 * 86400
        self.write([self.week(start, [40, 60, 5, 12], step=600)])
        day = server.history({})["weeks"][0]["days"]
        self.assertTrue(any(d.get("early_reset") for d in day))
        self.assertTrue(all(d["used_percent"] >= 0 for d in day))

    def test_late_start_note(self):
        start = self.now - 10 * 86400
        w = self.week(start, [20, 30])
        for r in w["readings"]:
            r["t"] += 3 * 86400
        self.write([w])
        self.assertIn("recording started", server.history({})["weeks"][0]["note"])

    def test_missing_and_garbage(self):
        self.assertIn("No usage history", server.history({})["error"])
        for junk in ("garbage", "[1]", '{"weeks": "x"}'):
            with open(server.APP_HISTORY_FILE, "w") as f:
                f.write(junk)
            self.assertIn("error", server.history({}))


class TestAppContract(Base):
    """The app side of these files is generated by Tests/MCPContractTests.swift from the app's real encoders."""
    FIX = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")

    def fixture(self, name):
        with open(os.path.join(self.FIX, name), "rb") as f:
            return f.read()

    def setUp(self):
        super().setUp()
        os.remove(self.creds)  # force past oauth

    def test_keys(self):
        k = json.loads(self.fixture("app-keys.json"))
        self.assertEqual(server.APP_FILE_DEFAULT, "~/" + k["usageFile"])
        self.assertEqual(server.APP_HISTORY_FILE_DEFAULT, "~/" + k["historyFile"])
        self.assertEqual("keepWeeks", k["historyKeepKey"])
        self.assertEqual("refreshMinutes", k["usageRefreshKey"])

    def test_usage_file(self):
        snap = json.loads(self.fixture("app-usage.json"))
        self.assertEqual(snap["refreshMinutes"], 1)
        snap["updated"] = iso(self.now - 60)  # the golden's date is fixed; src_app wants a fresh one
        with open(server.APP_FILE, "w") as f:
            json.dump(snap, f)
        rl = server.src_app()["rate_limits"]
        self.assertEqual({k: v["used_percentage"] for k, v in rl.items()}, {"five_hour": 10, "seven_day": 93})
        self.assertEqual(server._ts(rl["five_hour"]["resets_at"]), server._ts("2026-09-21T16:13:20Z"))

    def test_history_file(self):
        with open(server.APP_HISTORY_FILE, "wb") as f:
            f.write(self.fixture("app-history.json"))
        h = server.history({})
        self.assertEqual(h["weeks_available"], 2)
        self.assertEqual(h["kept_weeks"], 13)
        w = h["weeks"][0]
        self.assertEqual(w["final_percent"], 95)
        self.assertEqual(w["readings"], 4)
        self.assertEqual([d["used_percent"] for d in w["days"]], [10, 20, 25, 40])


class TestStatusline(Base):
    def setUp(self):
        super().setUp()
        os.remove(self.creds)

    def test_fresh_and_stale(self):
        self.write_statusline()
        self.assertEqual(server.snapshot()["source"], "statusline")
        self.write_statusline(age=3600)
        self.assertIn("older", server.snapshot()["sources"]["statusline"])

    def test_all_fail_lists_reasons(self):
        s = server.snapshot()
        self.assertEqual(set(s["sources"]), {"oauth", "app", "statusline"})


class TestCheckJob(Base):
    def verdict(self, session, week, **args):
        self.api({"five_hour": {"utilization": session, "resets_at": iso(self.now + 3600)},
                  "seven_day": {"utilization": week, "resets_at": iso(self.now + 86400)}})
        if os.path.exists(server.OAUTH_CACHE):
            os.remove(server.OAUTH_CACHE)
        return server.check_job(args)

    def test_table(self):
        cases = [(10, 10, {"size": "small"}, "go"),
                 (60, 10, {"size": "large"}, "caution"),
                 (80, 10, {"size": "large"}, "wait"),
                 (10, 95, {"size": "overnight"}, "stop"),
                 (80, 95, {"size": "large"}, "stop"),
                 (10, 10, {"estimate_session_percent": 95}, "wait"),
                 (10, 10, {}, "go")]
        for s, w, args, want in cases:
            with self.subTest(session=s, week=w, args=args):
                r = self.verdict(s, w, **args)
                self.assertEqual(r["verdict"], want, r["notes"])

    def test_reset_shown_in_notes(self):
        r = self.verdict(80, 10, size="large")
        self.assertIn("resets", r["notes"][0])

    def test_error_passthrough(self):
        os.remove(self.creds)
        self.assertIn("error", server.check_job({}))
        self.assertFalse(os.path.exists(server.JOBS_LOG))

    def test_jobs_logged(self):
        os.environ["CLAUDE_CODE_SESSION_ID"] = "sess-1"
        try:
            self.verdict(60, 10, size="large", description="refactor")
            self.verdict(10, 10, estimate_session_percent=5)
        finally:
            os.environ.pop("CLAUDE_CODE_SESSION_ID")
        lines = [json.loads(l) for l in open(server.JOBS_LOG)]
        self.assertEqual(len(lines), 2)
        a, b = lines
        self.assertEqual((a["session_id"], a["size"], a["estimate_session_percent"], a["verdict"]), ("sess-1", "large", 30, "caution"))
        self.assertEqual(a["description"], "refactor")
        self.assertEqual(a["used"], {"session": 60.0, "week": 10.0})
        self.assertEqual(b["estimate_session_percent"], 5)
        self.assertEqual(os.stat(server.JOBS_LOG).st_mode & 0o777, 0o600)
        self.assertNotIn(SENTINEL, open(server.JOBS_LOG).read())


class TestNoLeak(Base):
    def test_sentinel_never_leaks(self):
        """Every failure path: token never in tool output, stderr, or cache."""
        paths = [(b"{}", 401), (b"x", 200), (b"{}", 429), (json.dumps({"error": SENTINEL}).encode(), 500)]
        for body, status in paths:
            with self.subTest(status=status):
                for f in (server.OAUTH_CACHE,):
                    if os.path.exists(f):
                        os.remove(f)
                self.api(body, status)
                out, err = io.StringIO(), io.StringIO()
                with redirect_stdout(out), redirect_stderr(err):
                    res = server.handle({"method": "tools/call", "params": {"name": "check_job", "arguments": {}}})
                blob = json.dumps(res) + out.getvalue() + err.getvalue()
                if os.path.exists(server.OAUTH_CACHE):
                    blob += open(server.OAUTH_CACHE).read()
                self.assertNotIn("SENTINEL", blob)


class TestProtocol(Base):
    def run_server(self, *lines, args=()):
        env = {**os.environ, "CLAUSAGE_HOME": server.HOME, "CLAUSAGE_APP_HISTORY_FILE": server.APP_HISTORY_FILE,
               "CLAUSAGE_APP_FILE": server.APP_FILE,
               "CLAUSAGE_API_BASE": server.API_BASE, "CLAUSAGE_CREDENTIALS_FILE": self.creds}
        p = subprocess.run([sys.executable, os.path.join(ROOT, "server.py"), *args], input="\n".join(lines) + "\n",
                           capture_output=True, text=True, env=env, timeout=30)
        return p

    def test_stdio_roundtrip(self):
        p = self.run_server(
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}}),
            json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
            "not json",
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}),
            json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "check_job", "arguments": {"size": "large"}}}),
            json.dumps({"jsonrpc": "2.0", "id": 4, "method": "nope"}))
        r = [json.loads(l) for l in p.stdout.splitlines()]
        self.assertEqual(len(r), 5)  # notification gets no reply; parse error does
        self.assertIn("check_job", r[0]["result"]["instructions"])
        self.assertEqual(r[1]["error"]["code"], -32700)
        self.assertEqual({t["name"] for t in r[2]["result"]["tools"]}, {"get_usage", "check_job", "get_history", "register_work", "update_work", "finish_work", "list_work", "report_bug"})
        body = json.loads(r[3]["result"]["content"][0]["text"])
        self.assertEqual(body["source"], "oauth"); self.assertEqual(body["verdict"], "go")
        self.assertEqual(r[4]["error"]["code"], -32601)
        self.assertNotIn("SENTINEL", p.stdout + p.stderr)

    def test_check_cli(self):
        p = self.run_server(args=["--check"])
        self.assertEqual(p.returncode, 0); self.assertIn("OK via oauth", p.stdout)
        os.remove(self.creds); os.remove(server.OAUTH_CACHE)
        p = self.run_server(args=["--check"])
        self.assertEqual(p.returncode, 1); self.assertIn("No usage source", p.stdout)

    def test_json_cli_is_get_usage(self):
        self.write_app()
        p = self.run_server(args=["--json"])
        self.assertEqual(p.returncode, 0)
        s = json.loads(p.stdout)
        self.assertEqual(s["source"], "app")
        self.assertTrue(set(s["limits"]["session"]) >= {"used_percent", "left_percent", "resets_in", "resets_at_unix"})
        self.assertAlmostEqual(s["limits"]["session"]["resets_at_unix"], self.now + 7200, delta=2)
        self.assertEqual(FakeAPI.hits, 0)
        os.remove(server.APP_FILE); os.remove(self.creds)
        p = self.run_server(args=["--json"])
        self.assertEqual(p.returncode, 1)
        self.assertIn("sources", json.loads(p.stdout))

    def test_instructions_point_scripts_at_json(self):
        self.assertIn("server.py --json", server.INSTRUCTIONS)
        self.assertIn("don't work around it", server.INSTRUCTIONS)


class TestWork(Base):
    def reg(self, **kw):
        r = server.register_work({"title": "t", "project_dir": "/x/proj", **kw})
        self.assertNotIn("error", r, r)
        return r["registered"]

    def age(self, wid, secs, key="heartbeat"):
        w = server._work_load(wid); w[key] = time.time() - secs; server._work_save(w)

    def test_register_list_checkin_finish(self):
        a = self.reg(title="round 7", size="large")
        b = self.reg(title="docs", project_dir="/x/other", size="small")
        pic = server.list_work({})
        self.assertEqual({e["id"] for e in pic["work"]}, {a, b})
        self.assertIn("2 running in 2 projects, about 32%", pic["running_now"])
        self.age(a, server.QUIET_AFTER + 60)
        self.assertIn("quiet", [e["status"] for e in server.list_work({})["work"]])
        self.assertEqual(server.committed()[0], 2.0)              # quiet work stops counting
        server.update_work({"id": a, "note": "halfway"})
        self.assertEqual(server.committed()[0], 32.0)
        server.finish_work({"id": a, "outcome": "done"})
        self.assertEqual([e["id"] for e in server.list_work({})["work"]], [b])
        self.assertIn("already finished", server.update_work({"id": a})["error"])
        self.age(a, server.KEEP_FINISHED + 60, key="finished_at")
        server.list_work({})
        self.assertIsNone(server._work_load(a))                   # old finished entries are cleaned up

    def test_planned_does_not_count(self):
        self.reg(status="planned", start_at="reset", size="overnight")
        self.assertEqual(server.committed()[0], 0)

    def test_validation(self):
        self.assertIn("title", server.register_work({})["error"])
        self.assertIn("status", server.register_work({"title": "x", "status": "queued"})["error"])
        self.assertIn("both", server.register_work({"title": "x", "alarm_at": "reset"})["error"])
        self.assertIn("can't read time", server.register_work({"title": "x", "alarm_at": "soon", "alarm_command": "true"})["error"])
        self.assertIn("no work entry", server.update_work({"id": "../etc"})["error"])

    def test_alarm_warns_when_alarms_are_off(self):
        r = server.register_work({"title": "x", "alarm_at": "reset", "alarm_command": "true"})
        self.assertIn("won't fire", r["warning"])
        open(server.ALARM_PLIST, "w").write("x")
        r = server.register_work({"title": "x", "alarm_at": "reset", "alarm_command": "true"})
        self.assertNotIn("warning", r)
        a = server._work_load(r["registered"])["alarm"]
        self.assertAlmostEqual(a["at"], self.now + 3600 + server.ALARM_GRACE, delta=5)  # oauth fake: reset in 1h

    def test_check_job_counts_running_work(self):
        self.reg(size="large"); self.reg(size="large", project_dir="/x/b")
        r = server.check_job({"size": "medium"})
        self.assertEqual(r["limits"]["session"]["with_running_work_percent"], 40 + 10 + 60)
        self.assertEqual(r["verdict"], "caution")
        self.assertTrue(any("2 other registered jobs" in n for n in r["notes"]))

    def test_resumable_work_counts_as_what_is_left(self):
        """Issue #1: a registered resumable loop isn't a fixed share; others see it as taking the rest."""
        self.reg(size="small")                                             # 2%
        loop = self.reg(title="overnight loop", size="overnight", resumable=True, project_dir="/x/loop")
        self.assertEqual(server.committed()[0], 2.0)                       # the loop isn't in the fixed %
        pic = server.list_work({})
        self.assertIn("about 2% of a session committed, plus 1 resumable using whatever is left", pic["running_now"])
        self.assertTrue([e for e in pic["work"] if e["id"] == loop][0]["resumable"])
        r = server.check_job({"size": "small"})                            # 40 + 2 + 2: fits, but competes
        self.assertEqual(r["verdict"], "caution")
        self.assertEqual(r["limits"]["session"]["resumable_jobs_running"], 1)
        self.assertTrue(any("take the rest of the session" in n for n in r["notes"]))
        r = server.check_job({"size": "small", "resumable": True})
        self.assertEqual(r["verdict"], "go")
        self.assertTrue(any("1 resumable job using whatever is left" in n for n in r["notes"]))
        server.update_work({"id": loop, "resumable": False})               # can be switched off
        self.assertEqual(server.committed()[0], 62.0)

    def test_cli(self):
        env = {**os.environ, "CLAUSAGE_HOME": server.HOME, "CLAUSAGE_APP_FILE": server.APP_FILE,
               "CLAUSAGE_APP_HISTORY_FILE": server.APP_HISTORY_FILE, "CLAUSAGE_API_BASE": server.API_BASE,
               "CLAUSAGE_CREDENTIALS_FILE": self.creds, "CLAUSAGE_ALARM_PLIST": server.ALARM_PLIST}
        run = lambda *a: subprocess.run([sys.executable, os.path.join(ROOT, "server.py"), "work", *a],
                                        capture_output=True, text=True, env=env, timeout=30)
        p = run("register", "title=nightly", "size=small", "project_dir=/x/y")
        self.assertEqual(p.returncode, 0, p.stderr)
        wid = json.loads(p.stdout)["registered"]
        self.assertEqual(run("update", f"id={wid}").returncode, 0)
        self.assertIn(wid, run("list").stdout)
        self.assertEqual(run("finish", f"id={wid}", "outcome=done").returncode, 0)
        self.assertEqual(run("bogus").returncode, 2)


class TestAlarm(Base):
    def setUp(self):
        super().setUp()
        self.cwd = os.path.join(self.tmp, "proj"); os.makedirs(self.cwd)

    def alarm(self, at=-10, heartbeat_age=server.QUIET_AFTER + 60, repeat=False, cmd='echo "$CLAUSAGE_WORK_ID" > fired.txt'):
        r = server.register_work({"title": "overnight", "project_dir": self.cwd, "alarm_at": "reset",
                                  "alarm_command": cmd, "alarm_repeat": repeat})
        w = server._work_load(r["registered"])
        w["alarm"]["at"] = time.time() + at
        w["heartbeat"] = time.time() - heartbeat_age
        server._work_save(w)
        return w["id"]

    def fired_file(self, wait=5):
        f = os.path.join(self.cwd, "fired.txt")
        for _ in range(wait * 10):
            if os.path.exists(f) and open(f).read().strip():
                return open(f).read().strip()
            time.sleep(0.1)
        return None

    def test_fires_due_alarm_for_quiet_work_once(self):
        wid = self.alarm()
        self.assertEqual(server.alarm_tick(), [wid])
        self.assertEqual(self.fired_file(), wid)                 # the command got CLAUSAGE_WORK_ID, ran in its cwd
        w = server._work_load(wid)
        self.assertEqual((w["alarm"]["state"], w["status"]), ("done", "running"))
        self.assertTrue(server._alive(w, time.time()))           # woken work gets time to check in
        os.remove(os.path.join(self.cwd, "fired.txt"))
        self.assertEqual(server.alarm_tick(), [])                # one-shot

    def test_skips_work_that_checked_in(self):
        wid = self.alarm(heartbeat_age=60)
        self.assertEqual(server.alarm_tick(), [])
        self.assertIsNone(self.fired_file(wait=1))
        self.assertIn("skipped", server._work_load(wid)["alarm"]["history"][-1])

    def test_never_fires_finished_or_early(self):
        wid = self.alarm()
        server.finish_work({"id": wid})
        self.alarm(at=600)
        self.assertEqual(server.alarm_tick(), [])

    def test_waits_for_reset_when_at_limit(self):
        os.remove(self.creds)                                    # usage from the app: session at 99%
        self.write_app(session=99)
        wid = self.alarm()
        self.assertEqual(server.alarm_tick(), [])
        a = server._work_load(wid)["alarm"]
        self.assertEqual(a["state"], "waiting for reset")
        self.assertAlmostEqual(a["at"], self.now + 7200 + server.ALARM_GRACE, delta=5)

    def test_repeat_rearms_at_next_reset(self):
        wid = self.alarm(repeat=True)
        self.assertEqual(server.alarm_tick(), [wid])
        a = server._work_load(wid)["alarm"]
        self.assertEqual(a["state"], "set")
        self.assertAlmostEqual(a["at"], self.now + 3600 + server.ALARM_GRACE, delta=5)

    def test_repeat_stops_after_a_week(self):
        wid = self.alarm(repeat=True)
        w = server._work_load(wid); w["created"] -= server.REPEAT_FOR + 60; server._work_save(w)
        server.alarm_tick()
        self.assertEqual(server._work_load(wid)["alarm"]["state"], "done")

    def test_tools_listed_and_instructions(self):
        names = {t["name"] for t in server.TOOLS}
        self.assertTrue({"register_work", "update_work", "finish_work", "list_work"} <= names)
        self.assertIn("register_work", server.INSTRUCTIONS)
        self.assertIn("Don't use CronCreate", server.INSTRUCTIONS)


class TestResumable(Base):
    """check_job(resumable=True): can the job make progress now, not does it all fit. Fake usage: session 40%
    (resets in 1h), week 50%, week_sonnet 20%."""
    def test_big_honest_job_gets_go_with_plan(self):
        self.assertIn(server.check_job({"estimate_session_percent": 250})["verdict"], ("wait", "stop"))  # without the flag
        r = server.check_job({"estimate_session_percent": 250, "resumable": True})
        self.assertEqual(r["verdict"], "go")
        self.assertEqual((r["usable_now_percent"], r["stop_at_session_percent"]), (55.0, 95.0))
        self.assertEqual(r["covers_percent_of_job"], 22.0)            # 55 of 250
        self.assertEqual(r["sessions_needed"], 4)                      # now + ceil(195 / 95)
        self.assertIn("session starting", r["est_finish"])
        self.assertTrue(any("fits before the weekly reset" in n for n in r["notes"]))  # week: (98-50)/0.2 = 240 < 250
        self.assertIn("alarm_repeat", r["advice"])

    def test_small_job_finishes_this_session(self):
        r = server.check_job({"size": "medium", "resumable": True})
        self.assertEqual((r["verdict"], r["covers_percent_of_job"], r["sessions_needed"], r["est_finish"]),
                         ("go", 100.0, 1, "this session"))

    def test_session_used_up_waits_for_reset(self):
        os.remove(self.creds)
        self.write_app(session=97)
        r = server.check_job({"size": "large", "resumable": True})
        self.assertEqual((r["verdict"], r["covers_percent_of_job"], r["sessions_needed"]), ("wait", 0.0, 1))
        self.assertIn("session starting", r["est_finish"])          # all of it after the reset
        self.assertIn("status='planned'", r["advice"])

    def test_week_used_up_stops(self):
        self.api({"five_hour": {"utilization": 10, "resets_at": iso(self.now + 3600)},
                  "seven_day": {"utilization": 99, "resets_at": iso(self.now + 86400)}})
        r = server.check_job({"size": "large", "resumable": True})
        self.assertEqual(r["verdict"], "stop")
        self.assertTrue(any("seven_day" in n or "week" in n for n in r["notes"]))

    def test_logged_as_resumable(self):
        server.check_job({"size": "small", "resumable": True})
        self.assertTrue(json.loads(open(server.JOBS_LOG).read().splitlines()[-1])["resumable"])


class TestReportBug(Base):
    def test_diagnose_is_safe_to_post(self):
        self.write_app()
        server.register_work({"title": "secret project codename", "project_dir": "/Users/someone/Dev/secret"})
        d = json.dumps(server.diagnose())
        self.assertIn('"clausage_mcp": "%s"' % server.VERSION, d)
        self.assertIn('"clausage_app": ', d)
        for bad in (SENTINEL, "secret", "93", os.path.expanduser("~")):  # token, work titles, usage %, home path
            self.assertNotIn(bad, d)
        self.assertIn('"work entries": 1', d)

    def test_scrub(self):
        home = os.path.expanduser("~")
        self.assertEqual(server._scrub(f"{home}/Dev/x a@b.co Bearer abc sk-ant-xyz"), "~/Dev/x <email> <redacted> <redacted>")

    def test_report_bug_drafts_without_filing(self):
        self.write_app()
        r = server.report_bug({"title": "get_history empty after update", "what_happened": "history was [] at "
                               + os.path.expanduser("~") + "/x", "error_text": "No usage history"})
        self.assertNotIn("error", r)
        self.assertIn("### What happened", r["body"]); self.assertIn("~/x", r["body"])
        self.assertIn(server.AGENT_MARK, r["body"]); self.assertIn("--diagnose", r["body"])
        self.assertTrue(r["step_2_or_open_link"].startswith(f"https://github.com/{server.REPO}/issues/new?template=agent-report.md&title=get_history%20empty"))
        self.assertIn(f"gh issue create -R {server.REPO}", r["step_2_file_with_gh"])
        self.assertIn("is%3Aissue", r["step_1_check_duplicates"])
        self.assertIn("unless their instructions already allow", r["instructions"])
        self.assertEqual(open(os.path.join(server.HOME, "bug-report.md")).read(), r["body"])
        self.assertIn("required", server.report_bug({"title": "x"})["error"])

    def test_long_body_is_cut_in_link_only(self):
        r = server.report_bug({"title": "x", "what_happened": "y" * 9000})
        self.assertIn("y" * 9000, r["body"])
        self.assertLess(len(urllib.parse.unquote(r["step_2_or_open_link"])), 6500)

    def test_tool_listed_and_instructions(self):
        self.assertIn("report_bug", {t["name"] for t in server.TOOLS})
        self.assertIn("call report_bug", server.INSTRUCTIONS)

    def test_diagnose_cli(self):
        env = {**os.environ, "CLAUSAGE_HOME": server.HOME, "CLAUSAGE_APP_FILE": server.APP_FILE,
               "CLAUSAGE_APP_HISTORY_FILE": server.APP_HISTORY_FILE, "CLAUSAGE_API_BASE": server.API_BASE,
               "CLAUSAGE_CREDENTIALS_FILE": self.creds}
        p = subprocess.run([sys.executable, os.path.join(ROOT, "server.py"), "--diagnose"], capture_output=True,
                           text=True, env=env, timeout=30)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(json.loads(p.stdout)["clausage_mcp"], server.VERSION)


class TestInstaller(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.home = os.path.join(self.tmp, "home"); os.makedirs(os.path.join(self.home, ".claude"))
        self.bin = os.path.join(self.tmp, "bin"); os.makedirs(self.bin)
        self.log = os.path.join(self.tmp, "claude.log")
        open(os.path.join(self.bin, "claude"), "w").write(f'#!/bin/sh\necho "$*" >> {self.log}\n')
        os.chmod(os.path.join(self.bin, "claude"), 0o755)
        sec = os.path.join(self.bin, "security"); open(sec, "w").write("#!/bin/sh\nexit 44\n"); os.chmod(sec, 0o755)
        self.lc_log = os.path.join(self.tmp, "launchctl.log")       # never the real launchctl
        lc = os.path.join(self.bin, "launchctl"); open(lc, "w").write(f'#!/bin/sh\necho "$*" >> {self.lc_log}\n'); os.chmod(lc, 0o755)
        self.settings = os.path.join(self.home, ".claude", "settings.json")
        json.dump({"statusLine": {"type": "command", "command": "echo MINE"}, "other": 1}, open(self.settings, "w"))

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def sh(self, *args):
        env = {"HOME": self.home, "PATH": self.bin + os.pathsep + os.environ["PATH"]}
        return subprocess.run(["sh", os.path.join(ROOT, "install.sh"), *args], capture_output=True, text=True, env=env, timeout=30)

    def test_default_install_leaves_settings(self):
        before = open(self.settings).read()
        p = self.sh()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(open(self.settings).read(), before)
        self.assertTrue(os.path.exists(os.path.join(self.home, ".clausage-mcp", "server.py")))
        self.assertIn("mcp add -s user clausage -- python3", open(self.log).read())
        self.assertIn("no source yet", p.stdout)  # self-check ran, no creds in fake HOME

    def test_piped_install_downloads(self):
        """`curl ... | sh`: no files beside the script, so it fetches them from CLAUSAGE_MCP_BASE."""
        env = {"HOME": self.home, "PATH": self.bin + os.pathsep + os.environ["PATH"], "CLAUSAGE_MCP_BASE": "file://" + ROOT}
        script = open(os.path.join(ROOT, "install.sh")).read()
        p = subprocess.run(["sh", "-s"], input=script, capture_output=True, text=True, env=env, timeout=30, cwd=self.tmp)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        d = os.path.join(self.home, ".clausage-mcp")
        for f in ("server.py", "statusline.sh"):
            self.assertEqual(open(os.path.join(d, f)).read(), open(os.path.join(ROOT, f)).read())
        env["CLAUSAGE_MCP_BASE"] = "file:///nonexistent"
        p = subprocess.run(["sh", "-s"], input=script, capture_output=True, text=True, env=env, timeout=30, cwd=self.tmp)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("download of server.py failed", p.stdout)
        self.assertFalse(os.path.exists(os.path.join(d, "server.py.tmp")))
        p = subprocess.run(["sh", "-s", "uninstall"], input=script, capture_output=True, text=True, env=env, timeout=30, cwd=self.tmp)
        self.assertEqual(p.returncode, 0)
        self.assertFalse(os.path.exists(d))

    def test_statusline_optin_and_uninstall(self):
        self.assertEqual(self.sh("--statusline").returncode, 0)
        s = json.load(open(self.settings))
        self.assertTrue(s["statusLine"]["command"].endswith(".clausage-mcp/statusline.sh"))
        self.assertEqual(s["other"], 1)
        p = subprocess.run(["sh", s["statusLine"]["command"]], input=json.dumps({"rate_limits": {"five_hour": {"used_percentage": 5}}}),
                           capture_output=True, text=True, env={"HOME": self.home, "PATH": os.environ["PATH"]})
        self.assertEqual(p.stdout.strip(), "MINE")
        self.assertIn("five_hour", open(os.path.join(self.home, ".clausage-mcp", "usage-latest.json")).read())
        self.assertEqual(self.sh("--statusline").returncode, 0)  # re-run keeps the original
        self.assertEqual(self.sh("uninstall").returncode, 0)
        s = json.load(open(self.settings))
        self.assertEqual(s["statusLine"]["command"], "echo MINE")
        self.assertFalse(os.path.exists(os.path.join(self.home, ".clausage-mcp")))

    def test_alarms_optin_keep_off_uninstall(self):
        plist = os.path.join(self.home, "Library", "LaunchAgents", "ai.clausage.alarms.plist")
        self.assertEqual(self.sh().returncode, 0)
        self.assertFalse(os.path.exists(plist))                    # off unless asked
        p = self.sh("--alarms")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        x = open(plist).read()
        self.assertIn(os.path.join(self.home, ".clausage-mcp", "server.py") + "</string><string>alarm-tick", x)
        self.assertIn("<key>AbandonProcessGroup</key><true/>", x)
        self.assertIn("bootstrap gui/", open(self.lc_log).read())
        self.assertIn("alarms still on", self.sh().stdout)        # a plain re-install keeps them
        self.assertTrue(os.path.exists(plist))
        self.assertEqual(self.sh("--no-alarms").returncode, 0)
        self.assertFalse(os.path.exists(plist))
        self.sh("--alarms")
        self.assertEqual(self.sh("uninstall").returncode, 0)
        self.assertFalse(os.path.exists(plist))
        self.assertIn("bootout gui/", open(self.lc_log).read())


if __name__ == "__main__":
    unittest.main()
