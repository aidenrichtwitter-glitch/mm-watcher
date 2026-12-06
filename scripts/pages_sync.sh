#!/usr/bin/env bash
# Publish the static leaderboard (pages/index.html + data/leaderboard.json) as the only commit on `gh-pages`.
# Force-push, so history never grows (same idea as the `state` branch). At most every 15 minutes, unless the HTML
# changed (a deploy of a new page goes out immediately) or this is the first publish.
#   pages_sync.sh push         -> maybe force-push gh-pages
#   pages_sync.sh push --force -> ignore the 15-minute throttle
set -euo pipefail
cd "$(dirname "$0")/.."
REPO_URL="${GITHUB_SERVER_URL:-https://github.com}/${GITHUB_REPOSITORY:?GITHUB_REPOSITORY not set}.git"
AUTH="AUTHORIZATION: basic $(printf 'x-access-token:%s' "${GITHUB_TOKEN:?GITHUB_TOKEN not set}" | base64 -w0)"
echo "::add-mask::$(printf 'x-access-token:%s' "$GITHUB_TOKEN" | base64 -w0)"
gitx() { git -c "http.extraheader=$AUTH" "$@"; }

JSON="${LEADERBOARD_JSON:-data/leaderboard.json}"
HTML_SRC="${LEADERBOARD_HTML:-pages/index.html}"
MIN_SEC="${LEADERBOARD_MIN_SEC:-900}"
FORCE=0
[ "${2:-}" = "--force" ] && FORCE=1
[ -f "$JSON" ] || { echo "no $JSON (watcher did not export this run)"; exit 0; }
[ -f "$HTML_SRC" ] || { echo "missing $HTML_SRC"; exit 1; }

# Decide whether to publish.
last=0 html_changed=1
if heads=$(gitx ls-remote --heads "$REPO_URL" gh-pages 2>/dev/null) && [ -n "$heads" ]; then
  rm -rf /tmp/pg-old && mkdir /tmp/pg-old && git -C /tmp/pg-old init -q
  gitx -C /tmp/pg-old fetch -q --depth=1 "$REPO_URL" gh-pages && git -C /tmp/pg-old checkout -q FETCH_HEAD
  last=$(git -C /tmp/pg-old log -1 --format=%ct 2>/dev/null || echo 0)
  if [ -f /tmp/pg-old/index.html ] && cmp -s "$HTML_SRC" /tmp/pg-old/index.html; then html_changed=0; fi
fi
now=$(date +%s)
age=$((now - last))
if [ "$FORCE" != 1 ] && [ "$last" != 0 ] && [ "$html_changed" = 0 ] && [ "$age" -lt "$MIN_SEC" ]; then
  echo "pages: skipped (last publish ${age}s ago, html unchanged, min ${MIN_SEC}s)"
  exit 0
fi

rm -rf /tmp/pg-push && mkdir /tmp/pg-push && cd /tmp/pg-push
git init -q -b gh-pages
git config user.name "mm-watcher[bot]"
git config user.email "mm-watcher@users.noreply.github.com"
cp "$OLDPWD/$HTML_SRC" index.html
# Bust any intermediary cache: stamp the publish time into a comment (does not affect rendering).
printf '\n<!-- published %s run %s -->\n' "$(date -u +%FT%TZ)" "${GITHUB_RUN_ID:-local}" >> index.html
cp "$OLDPWD/$JSON" leaderboard.json
# No Jekyll so leaderboard.json is served as-is; no secrets in this branch.
printf 'This branch is the public leaderboard (single rewritten commit).\nhttps://aidenrichtwitter-glitch.github.io/mm-watcher/\nNo secrets here.\n' > README.md
touch .nojekyll
git add -A && git commit -q -m "leaderboard after run ${GITHUB_RUN_ID:-local} ($(date -u +%FT%TZ))"
for i in 1 2 3 4; do
  if gitx push -q --force "$REPO_URL" gh-pages; then
    echo "gh-pages pushed ($(wc -c < leaderboard.json) bytes json, html_changed=$html_changed)"
    exit 0
  fi
  echo "gh-pages push failed (try $i)"; sleep $((i * 4))
done
echo "GH-PAGES PUSH FAILED after retries"; exit 1
