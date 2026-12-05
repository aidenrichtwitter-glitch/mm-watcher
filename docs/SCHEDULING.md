# Scheduling: GitHub cron, and an external pinger as fallback

## Status (checked 2026-12-05, 10:13 AM CST)
In the 32 minutes after the repo was created at 9:41 AM CST, no scheduled run fired. Only the 2 manual runs exist. The setup itself checks out:

| Check | Result |
|---|---|
| Schedule syntax | `*/5 * * * *` was valid POSIX cron. It is now `2-59/5 * * * *`, see below. |
| Workflow on the default branch | yes. `main` is the default branch and holds `.github/workflows/watch.yml`. |
| Workflow state | `active`, from `GET /repos/…/actions/workflows` |
| Actions enabled for the repo | `enabled: true, allowed_actions: all`, from `GET /repos/…/actions/permissions` |
| Public repo, not archived | yes |

GitHub documents that `schedule` "can be delayed during periods of high loads … High load times include the start of every hour. If the load is sufficiently high enough, some queued jobs may be dropped".
Source: https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule

A freshly created schedule also often takes a while to be picked up, and 5-minute schedules are the first to be dropped under load. The cron now runs at :02, :07 … :57, away from the top of the hour. If it still fires rarely, use the fallback below.

## Fallback: an external pinger calls `workflow_dispatch` (free; Aiden sets it up)
Nothing here was created for you. These are the steps.

1. **Make a fine-grained token**, scoped as narrowly as possible:
   - Go to GitHub → Settings → Developer settings → Personal access tokens → **Fine-grained tokens** → Generate new token.
   - Resource owner: `aidenrichtwitter-glitch`. Repository access: **Only select repositories** → `mm-watcher`.
   - Permissions: **Actions: Read and write**. Nothing else; Metadata: read is added automatically.
   - Expiration: e.g. 90 days. Put a reminder on your calendar to rotate it.
2. **Make a free cron job** at https://cron-job.org (or any similar pinger):
   - URL: `https://api.github.com/repos/aidenrichtwitter-glitch/mm-watcher/actions/workflows/watch.yml/dispatches`
   - Method: **POST**. Schedule: every 5 minutes.
   - Headers:
     - `Accept: application/vnd.github+json`
     - `Authorization: Bearer <the token>`
     - `X-GitHub-Api-Version: 2022-11-28`
     - `Content-Type: application/json`
   - Body: `{"ref":"main"}`
   - Success is HTTP 204 (or 200).
   - The same call from a shell: `curl -X POST -H "Authorization: Bearer $TOKEN" -H "Accept: application/vnd.github+json" https://api.github.com/repos/aidenrichtwitter-glitch/mm-watcher/actions/workflows/watch.yml/dispatches -d '{"ref":"main"}'`
3. **Keep the GitHub cron too.** Both can run, and nothing breaks:
   - The workflow's `concurrency: group: mm-watcher` makes runs wait for each other.
   - All dedupe, batching, caps and the digest marker live in the persisted state, so a doubled trigger never double-posts. It only polls again.
4. **What the token can do:** it can only start or cancel workflow runs in this one repo. It cannot read secrets or push code. If it leaks, revoke it in the same settings page.
