#!/usr/bin/env bash
# Persist the SQLite state between scheduled runs on a dedicated `state` branch (a single orphan commit holding state.db.gz).
#   state_sync.sh pull   -> restore data/state.db (no-op on the very first run: the watcher then does its silent baseline)
#   state_sync.sh push   -> gzip data/state.db and force-push it as the only commit on `state` (retries; history never grows)
# Runs are serialized by the workflow's `concurrency:` group, so there is nothing to merge: force-push is safe and the retry is for network/API hiccups.
set -euo pipefail
cd "$(dirname "$0")/.."
REPO_URL="${GITHUB_SERVER_URL:-https://github.com}/${GITHUB_REPOSITORY:?GITHUB_REPOSITORY not set}.git"
AUTH="AUTHORIZATION: basic $(printf 'x-access-token:%s' "${GITHUB_TOKEN:?GITHUB_TOKEN not set}" | base64 -w0)"
echo "::add-mask::$(printf 'x-access-token:%s' "$GITHUB_TOKEN" | base64 -w0)"
gitx() { git -c "http.extraheader=$AUTH" "$@"; }
mkdir -p data
case "${1:-}" in
  pull)
    for i in 1 2 3 4; do
      if heads=$(gitx ls-remote --heads "$REPO_URL" state 2>/dev/null); then break; fi
      echo "ls-remote failed (try $i)"; sleep $((i * 5)); [ "$i" = 4 ] && { echo "cannot reach GitHub; refusing to run without knowing the state"; exit 1; }
    done
    if [ -z "$heads" ]; then echo "no state branch yet -> first run (silent baseline)"; exit 0; fi
    rm -rf /tmp/st-pull && mkdir /tmp/st-pull && git -C /tmp/st-pull init -q
    for i in 1 2 3 4; do gitx -C /tmp/st-pull fetch -q --depth=1 "$REPO_URL" state && break; echo "fetch failed (try $i)"; sleep $((i * 5)); [ "$i" = 4 ] && exit 1; done
    git -C /tmp/st-pull show FETCH_HEAD:state.db.gz | gunzip > data/state.db
    echo "restored state: $(stat -c %s data/state.db) bytes"
    ;;
  push)
    [ -f data/state.db ] || { echo "no data/state.db to save"; exit 1; }
    python3 - <<'PY'
import sqlite3
c = sqlite3.connect("data/state.db"); c.execute("PRAGMA wal_checkpoint(TRUNCATE)"); c.execute("VACUUM"); c.close()
PY
    rm -rf /tmp/st-push && mkdir /tmp/st-push && cd /tmp/st-push
    git init -q -b state && git config user.name "mm-watcher[bot]" && git config user.email "mm-watcher@users.noreply.github.com"
    gzip -9 -c "$OLDPWD/data/state.db" > state.db.gz
    printf 'Persisted SQLite state of the scheduled watcher (single commit, rewritten every run).\nrun: %s attempt %s at %s\nNo secrets here.\n' "${GITHUB_RUN_ID:-local}" "${GITHUB_RUN_ATTEMPT:-1}" "$(date -u +%FT%TZ)" > README.txt
    git add -A && git commit -q -m "state after run ${GITHUB_RUN_ID:-local} ($(date -u +%FT%TZ))"
    for i in 1 2 3 4 5; do
      if gitx push -q --force "$REPO_URL" state; then echo "state pushed ($(stat -c %s state.db.gz) bytes gz)"; exit 0; fi
      echo "push failed (try $i)"; sleep $((i * 4 + RANDOM % 5))
    done
    echo "STATE PUSH FAILED after retries"; exit 1
    ;;
  *) echo "usage: $0 pull|push"; exit 2;;
esac
