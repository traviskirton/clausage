#!/bin/zsh
# Upload site/ to https://clausage.ai over explicit FTPS, then check the pages load.
#
#   ./deploy-site.sh
#
# Uses the FTP account rooted at the clausage.ai document root (shared with release.sh, which uploads to updates/).
# It lives outside git, in .claude/release.env:
#   FTP_HOST=...               (shared with release.sh: the name on the FTP server's TLS certificate)
#   SITE_FTP_USER=...
#   SITE_KEYCHAIN_SERVICE=...  (login Keychain item holding that account's password)
set -euo pipefail
cd "$(dirname "$0")"

SITE_BASE="https://clausage.ai"
[[ -f .claude/release.env ]] || { echo "error: .claude/release.env is missing (see .claude/release.md)" >&2; exit 1; }
source .claude/release.env

die() { echo "error: $*" >&2; exit 1; }

[[ -n "${SITE_FTP_USER:-}" && -n "${SITE_KEYCHAIN_SERVICE:-}" ]] || die "SITE_FTP_USER / SITE_KEYCHAIN_SERVICE not set in .claude/release.env"
FTP_PASS=$(security find-generic-password -s "$SITE_KEYCHAIN_SERVICE" -a "$SITE_FTP_USER" -w 2>/dev/null) \
  || die "FTP password not in Keychain (service $SITE_KEYCHAIN_SERVICE, account $SITE_FTP_USER)"

# The clausage MCP (the Claude Code add-on) has its own version, separate from the Clausage app's 0.0.x: VERSION in
# mcp/server.py. Every deploy that changes what's served from mcp/ needs a new VERSION, and is tagged mcp-<version>.
MCP_FILES=(install.sh server.py statusline.sh)
MCP_PATHS=(mcp/install.sh mcp/server.py mcp/statusline.sh)
MCP_VER=$(sed -n 's/^VERSION = "\([^"]*\)".*/\1/p' mcp/server.py)
[[ -n "$MCP_VER" ]] || die "can't read VERSION from mcp/server.py"
[[ -z "$(git status --porcelain -- $MCP_PATHS)" ]] || die "commit the mcp/ changes before deploying"
LAST=$(git tag --list 'mcp-*' --sort=-v:refname | head -1)
if [[ -n "$LAST" ]] && ! git diff --quiet "$LAST" HEAD -- $MCP_PATHS; then
  [[ "mcp-$MCP_VER" != "$LAST" ]] || die "mcp/ changed since $LAST: bump VERSION in mcp/server.py"
fi

# Stage a copy so the HTML can carry cache-busting versions: the host caches assets for a week, so every page asks
# for site.css?v=<content hash> and a changed stylesheet is fetched right away.
STAGE=$(mktemp -d)
trap 'rm -rf "$STAGE"' EXIT
cp -R site/. "$STAGE/"
# The clausage MCP, for `curl -fsSL https://clausage.ai/mcp/install.sh | sh`. mcp/ stays the only copy in git.
for f in $MCP_FILES; do cp -f "mcp/$f" "$STAGE/mcp/$f"; done
CSS_V=$(shasum -a 256 site/assets/site.css | cut -c1-10)
find "$STAGE" -name '*.html' -exec perl -pi -e "s{/assets/site\.css(\?v=[0-9a-f]+)?\"}{/assets/site.css?v=$CSS_V\"}g" {} +

ftp_put() {
  printf 'user = "%s:%s"\n' "$SITE_FTP_USER" "$FTP_PASS" |
    curl -sS --fail -m 120 --ssl-reqd --ftp-create-dirs -K - -T "$STAGE/$1" "ftp://$FTP_HOST/$1"
}
for f in $(cd "$STAGE" && find . -type f ! -name .DS_Store | sed 's|^\./||' | sort); do
  ftp_put "$f"
  echo "uploaded $f"
done
unset FTP_PASS

for p in / /privacy/ /acknowledgements/ /support/; do
  code=$(curl -s -o /dev/null -w "%{http_code}" "$SITE_BASE$p")
  [[ "$code" == 200 ]] || die "$SITE_BASE$p returned HTTP $code"
done
for f in $MCP_FILES; do
  [[ "$(curl -fsS "$SITE_BASE/mcp/$f" | shasum -a 256 | cut -c1-64)" == "$(shasum -a 256 "mcp/$f" | cut -c1-64)" ]] \
    || die "$SITE_BASE/mcp/$f doesn't match mcp/$f"
done
echo "Published: $SITE_BASE (clausage MCP $MCP_VER)"
if ! git rev-parse -q --verify "refs/tags/mcp-$MCP_VER" >/dev/null; then
  git tag -a "mcp-$MCP_VER" -m "clausage MCP $MCP_VER deployed to $SITE_BASE/mcp/"
  echo "Tagged mcp-$MCP_VER (local; push it with main)."
fi
