# clausage MCP

Lets Claude Code see your Claude plan limits (5-hour session, weekly, per-model weekly) and warn you before it starts a job that won't fit. Works in the terminal and in the VS Code extension.

## Install

```sh
curl -fsSL https://clausage.ai/mcp/install.sh | sh
```

Restart Claude Code (or reload the VS Code window). Needs `python3` and Claude Code signed in with a Pro/Max plan. Nothing else to install. Run it again to update. From a checkout, `sh mcp/install.sh` does the same.

- `… | sh -s -- --statusline` also adds a statusline shim as an extra source (it keeps your current statusline running).
- `… | sh -s uninstall` removes everything and puts your old statusline back.
- `python3 ~/.clausage-mcp/server.py --check` shows which source works and your percentages.
- `python3 ~/.clausage-mcp/server.py --json` prints the same thing `get_usage` returns, as JSON (exit 1 if no source worked). Scripts and background jobs should read usage this way, not by importing `server.py`.

## What Claude gets

| Tool | What it does |
|---|---|
| `get_usage` | % used and left, reset time, even-pace mark, projected runout, per limit |
| `get_history` | past weeks from the Clausage app's saved readings: final % (or so far), peak, % used each day, newest first |
| `check_job` | `go` / `caution` / `wait` / `stop` for a job of a given size (`small`, `medium`, `large`, `overnight`, or a % of a session), counting other registered work that's running. With `resumable: true` (work that can pause at the limit and continue after the reset), it says whether the job can make progress now, where to pause, how much of it this session covers, and roughly when it'll finish |
| `register_work` / `update_work` / `finish_work` | tell clausage about work you're doing or planning, check in, and mark it done, so every agent can see what's committed. `resumable: true` marks work that pauses at the limit and carries on after the reset: others see it as using whatever is left, not a fixed share |
| `report_bug` | when clausage itself misbehaves: drafts a GitHub issue for this project with diagnostics that are safe to post, plus a duplicate search, a `gh` command and a pre-filled link. The agent shows you the draft and files it only with your OK |
| `list_work` | all registered work across projects: running, quiet (no check-in for 45 min), planned, alarms, and the session % committed |

## Work registry and alarms

clausage doesn't run or schedule anyone's work: agents work in parallel and decide for themselves. The registry only lets them see each other: what's running, in which project, roughly how big, and what's planned.

The one thing clausage runs is an **alarm**, and only if you switch alarms on (`sh install.sh --alarms`, or `curl -fsSL https://clausage.ai/mcp/install.sh | sh -s -- --alarms`). An entry can carry `alarm_at` (`reset`, `HH:MM` or an ISO time) and `alarm_command`. When the time comes, if the work isn't finished and nothing has checked in for 45 minutes, a launchd job runs that command in the project (with `CLAUSAGE_WORK_ID` set). That's how an agent carries on after a usage reset or overnight, for example with `claude -p "continue from PROGRESS.md …"`. If you're still at the limit, it waits for the reset. `alarm_repeat` fires it at every reset until the work is finished, for up to a week. Logs go to `~/.clausage-mcp/work/logs/`. `--no-alarms` switches them off.

Scripts can use the same tools from the shell: `python3 ~/.clausage-mcp/server.py work register title="nightly import" size=small`, then `work update id=…`, `work finish id=…`, `work list`.

The server tells Claude to call `check_job` before big work (subagents, workflows, `/loop`, overnight runs), so you don't need to ask.

## Versions

The clausage MCP has its own version number (`VERSION` in `server.py`, shown by `--diagnose` as `clausage_mcp`), separate from the Clausage app's 0.0.x. Every change to the MCP that's published gets a new version and a `mcp-<version>` tag; app releases are tagged `release-<version>`. GitHub issues are labelled `mcp` or `app`.

## Where the numbers come from

First source that works wins:

1. **The Clausage Mac app**, if it's running and signed in. The app is the one thing that asks claude.ai, on its refresh schedule (Settings → Refresh every: 1, 5, 15 or 30 minutes; 5 by default), and saves the numbers to `~/.clausage-mcp/app-usage.json`. Every Claude Code session and script reads that file, so nine projects cost no extra requests. It's a plain file, so background jobs (launchd, `claude -p`) read it without a macOS permission prompt. Numbers older than two of the app's refreshes are passed over.
2. **Claude's usage endpoint**, only when the app can't answer. It uses the login Claude Code already has (macOS Keychain, or `~/.claude/.credentials.json`), and results are cached for 60 seconds.
3. **The statusline shim**, if you installed it with `--statusline`.

When a source is passed over, the reason goes to `~/.clausage-mcp/sources.log` (no tokens, last 500 lines).

`get_history` needs the Clausage Mac app: it reads the hourly weekly readings the app saves to `~/.clausage-mcp/app-history.json` (the last two weeks, more if Settings → Keep history is longer).

## Reporting bugs

If clausage fails, hangs or gives wrong numbers, your agent should report it rather than work around it. It calls `report_bug`, shows you the draft, and with your OK files it at [github.com/traviskirton/clausage/issues](https://github.com/traviskirton/clausage/issues), with `gh` or a pre-filled link. Issues are public. `python3 ~/.clausage-mcp/server.py --diagnose` prints the diagnostics the report includes: versions, file ages, which usage sources worked and why not. It never includes tokens, usage numbers, emails, project names or your paths.

## Privacy

Your login token is read on your machine and sent only to `api.anthropic.com`. It is never written to disk, logged or shown to Claude; the cache holds percentages only (file mode 600). The server never refreshes your login, so it can't sign Claude Code out. The usage endpoint is undocumented and may change; if it does, the other sources take over.

## Job log

Every `check_job` call appends one line to `~/.clausage-mcp/jobs.jsonl` (mode 600): time, Claude Code session ID and project, size or estimate, description, verdict and the usage percentages at that moment. No tokens. It's there to calibrate job sizes against what jobs really cost.

## Settings

- `CLAUSAGE_WEEK_PER_SESSION` (default `0.2`): how much of the week 1% of a session costs.

## Tests

```sh
python3 -m unittest discover -s tests -v
```

67 tests, no network beyond localhost, no real credentials: parsing for each source (both API response shapes), HTTP failures (401/429/500/timeout/garbage) falling through, credential edge cases, a token-leak check on every failure path, the stdio protocol, the verdict table, and the installer in a fake HOME.

Not supported yet: a custom `CLAUDE_CONFIG_DIR` on macOS (Claude Code uses a different Keychain item name for it).
