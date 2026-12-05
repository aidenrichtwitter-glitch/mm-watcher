#!/usr/bin/env bash
# Persist the SQLite state between scheduled runs on a dedicated `state` branch (a single orphan commit holding state.db.gz).
#   state_sync.sh pull   -> restore data/state.db (no-op on the very first run: the watcher then does its silent baseline)
#   state_sync.sh push   -> gzip data/state.db and force-push it as the only commit on `state` (retries; history never grows)
#   state_sync.sh pull-research -> copy the latest research outputs (track_record.json, candidates.csv) from the `research` branch
#                                  into data/research/ (read-only for the cron run; missing branch = nothing to do)
#   state_sync.sh push-research -> force-push data/research/ as the only commit on `research` (used by the daily research workflow)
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
  pull-research)
    heads=$(gitx ls-remote --heads "$REPO_URL" research 2>/dev/null || true)
    if [ -z "$heads" ]; then echo "no research branch yet"; exit 0; fi
    rm -rf /tmp/rs-pull && mkdir /tmp/rs-pull && git -C /tmp/rs-pull init -q
    gitx -C /tmp/rs-pull fetch -q --depth=1 "$REPO_URL" research || { echo "research fetch failed (non-fatal)"; exit 0; }
    mkdir -p data/research && git -C /tmp/rs-pull archive FETCH_HEAD | tar -x -C data/research && echo "research outputs: $(ls data/research | tr '\n' ' ')"
    ;;
  push-research)
    [ -d data/research ] || { echo "no data/research to save"; exit 0; }
    rm -rf /tmp/rs-push && mkdir /tmp/rs-push && cp -r data/research/. /tmp/rs-push/ && cd /tmp/rs-push
    git init -q -b research && git config user.name "mm-watcher[bot]" && git config user.email "mm-watcher@users.noreply.github.com"
    printf 'Outputs of the daily research workflow (run %s, %s). Candidates are for human review only.\n' "${GITHUB_RUN_ID:-local}" "$(date -u +%FT%TZ)" > README.txt
    git add -A && git commit -q -m "research outputs ${GITHUB_RUN_ID:-local} ($(date -u +%FT%TZ))"
    for i in 1 2 3 4 5; do
      if gitx push -q --force "$REPO_URL" research; then echo "research pushed"; exit 0; fi
      echo "push failed (try $i)"; sleep $((i * 4 + RANDOM % 5))
    done
    exit 1
    ;;
  *) echo "usage: $0 pull|push|pull-research|push-research"; exit 2;;
esac
