# To do

Open work for Clausage, newest decisions first. Bugs live in [BUGS.md](BUGS.md); marketing's 3-week plan lives in `~/Dev/clausage-mkt/strategy/phase-2-relaunch.md`. Tick items off here as they land.

## Now

- [x] **0% label on the weekly chart** ([BUGS.md](BUGS.md)): fixed in `ab23346`, merged into `0.0.13`.

## Ship 0.0.13 (Mac + iPhone)

- [x] Release notes for 0.0.13 approved (`release-notes/0.0.13.md`).
- [x] 0.0.13 (build 13) released 2026-11-24: Mac update live on both feeds, `release-0.0.13` tagged, local `main` fast-forwarded, `0.0.14` started.
- [x] 0.0.14 (build 17) released 2026-12-03, Mac only (`--mac-only`): the app is the usage source (`~/.clausage-mcp/app-usage.json`, `app-history.json`); MCP reads them first, `--json` for scripts. Live on both feeds, site + MCP deployed, `release-0.0.14` tagged, local `main` fast-forwarded, `0.0.15` started. `main` not pushed to the public repo.
- [x] 2026-12-03: work registry + alarms (MCP `register_work`/`update_work`/`finish_work`/`list_work`, `install.sh --alarms`) deployed to clausage.ai/mcp from `0.0.15`. The Mac app needs no change for it.
- [ ] 0.0.15 Mac release: on hold until the app itself changes (2026-12-03). So far 0.0.15 is clausage-only (registry, alarms, `check_job` resumable), already live via the site deploy.
- [x] `main` + `release-0.0.13` pushed to public `origin` 2026-11-24; `github.com/traviskirton/clausage/tree/main/mcp` is live (the MCP launch gate in clausage-mkt).
- [x] iPhone 0.0.13 (13) uploaded to App Store Connect 2026-11-24 (first build on the record).
- [x] iPhone **1.0 (17)** uploaded 2026-12-02 after Travis's device test: the build to submit (13 and 14 are superseded). Fixes since 13: Sign Out keeps history and settings, with Delete Everything as a second option; sample mode no longer wipes real history; Pace tick redraws right away; only notification switches ask for permission.
- [x] Site deployed 2026-12-01: /privacy and /support say Sign Out deletes everything.
- [ ] App Store launch: the remaining steps are in `~/Dev/clausage-mkt/appstore/launch-checklist.md` (device test, review video, App Store Connect sign-offs, screenshots v2, then submit).
- [x] `burn/nov9-cleanup`'s README, tests and unused-code removal picked onto `0.0.14` (82 Swift + 11 tools tests). Its package bump (Sparkle 2.10.1) was left out.

## Testing (Travis, on real hardware)

- [ ] macOS 13 Ventura path (one account, `App/Compat.swift`): never run on a Ventura machine.
- [ ] Sparkle update from an old "Claude Usage" 0.0.3 install to the current release (old bundle ID, legacy feed).
- [ ] iPhone on device: App Group, Keychain group, widgets, background refresh.
- [ ] Live checks left from 0.0.11: the Disconnect confirmation, account radio switching, the shortcut migration, permission states after a round trip to System Settings.

## MCP (`mcp/`)

- [ ] Mid-December: calibrate job sizes from `~/.clausage-mcp/jobs.jsonl` (match checks to transcripts, per-size ranges). **Ask Travis first.**
- [ ] Custom `CLAUDE_CONFIG_DIR`: read the matching `Claude Code-credentials-<suffix>` Keychain item. Only matters for public users with several accounts.
- [ ] Idea: a warn-only PreToolUse hook on Agent/Workflow.

## Backlog

- [ ] A way to see archived weeks: step through weeks on the Settings › Usage chart, and/or CSV export.
- [ ] A separate "Clausage Dev" bundle ID, so `./build.sh install` stops replacing the notarized copy.
- [ ] GitHub repo: upload `media/social-preview.png` under Settings → Social preview (manual).
- [ ] Deferred from the 0.0.11 design review: the food-metaphor caption (9), the Claude Code numbers (16).

## Done recently

- [x] 2026-11-24: MCP `get_history`, App ↔ MCP contract tests, MCP installer hosted at clausage.ai/mcp, `site-mkt` merged and deployed (`/support` live).
