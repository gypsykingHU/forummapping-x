# cron-job.org setup (replaces GitHub's unreliable scheduler)

Why: GitHub drops many scheduled runs (about 4 of 12 map slots/day got through). cron-job.org calls
GitHub's API at the exact time and starts the same workflows on demand. Cost: $0.

## Step 1: GitHub token (you create it, ~2 min)
GitHub > Settings > Developer settings > Personal access tokens > Fine-grained tokens > Generate new token
- Name: cron-job-forummapping
- Expiration: 1 year (set a calendar reminder to renew)
- Repository access: Only select repositories > gypsykingHU/forummapping-x
- Permissions > Repository permissions > **Actions: Read and write** (nothing else needed)
- Copy the token (shown once). Never paste it in chat or commit it.

## Step 2: cron-job.org account (you create it)
https://console.cron-job.org/signup, then Settings > set **Timezone = UTC** so the times below match.

## Step 3: create 4 jobs (same settings except URL and schedule)
Common to all jobs (Advanced tab):
- Request method: **POST**
- Request body: `{"ref":"main"}`
- Headers:
  - `Authorization: Bearer <YOUR TOKEN>`
  - `Accept: application/vnd.github+json`
  - `X-GitHub-Api-Version: 2022-11-28`
  - `Content-Type: application/json`
- Expected success: HTTP **204**
- Enable "notify me on failure"

| Job title | URL (POST) | Schedule (UTC) |
|---|---|---|
| Maps | https://api.github.com/repos/gypsykingHU/forummapping-x/actions/workflows/feed-poster.yml/dispatches | Custom: minute 7, hours 0,2,4,6,8,10,12,14,16,18,20,22, every day |
| Facts | https://api.github.com/repos/gypsykingHU/forummapping-x/actions/workflows/hourly-pulse.yml/dispatches | Custom: minute 7, hours 1,3,5,7,9,11,13,15,17,19,21,23, every day |
| Threads | https://api.github.com/repos/gypsykingHU/forummapping-x/actions/workflows/thread-poster.yml/dispatches | Custom: minute 30, hours 7 and 18, every day (08:30 / 19:30 CET) |

That is 3 jobs (threads is one job with two hours). Use "Test run" on each once; expect 204, then check the Actions tab.
Because cron-job.org has a timezone option, you can instead set the account timezone to Europe/Budapest and enter threads as 08:30 and 19:30 so daylight saving is followed automatically (shift the other hours accordingly).

## Step 4 (DONE 2026-11-02): GitHub schedule lines removed from the 3 workflows
Claude then removes the `schedule:` lines from the three workflows. Leaving both on would double-post at random extra times
(the repeat-protection stops the same map twice in a row, but not extra posts), so GitHub's own cron should not run in parallel.

---
## Status (2026-11-01): jobs created in cron-job.org by Claude
Three jobs exist, timezone **Europe/Brussels** (follows CET/CEST automatically):
- Maps: `7 */2 * * *` (even Brussels hours) -> feed-poster.yml
- Facts: `7 1,3,5,...,23 * * *` (odd Brussels hours) -> hourly-pulse.yml
- Threads: `30 8,19 * * *` (08:30 and 19:30 Brussels) -> thread-poster.yml

Remaining manual step: in each of the 3 jobs, Advanced tab > Headers > Authorization, replace
`Bearer PASTE_YOUR_GITHUB_TOKEN_HERE` with `Bearer <your token>`, Save, then Test run (expect HTTP 204).

## News fetch (added 2026-11-02)
4th job: "Forummapping News fetch", `30 6 * * 1` (Mondays 06:30 Brussels) -> news-fetch.yml. GitHub schedule removed from that workflow.
The news digest task (Mondays 08:11) needs news_raw/latest.json < 3 days old; this guarantees it. newsletter.yml (Mon 15:00 UTC) and
newsletter-thread.yml (Wed 03:00 UTC) still use GitHub's schedule; move them to cron-job.org the same way if they ever get dropped.

## Schedule v2 (2026-11-07, from reports/ANALYSIS-2026-11-07.md) -- Europe/Brussels
- Maps `7 */3 * * *` (00:07, 03:07 ... 21:07) = 8/day -> feed-poster.yml; new Claude Maps capped at 3 of 8
- Facts `37 10,13,16,22 * * *` = 4/day -> hourly-pulse.yml (1 fact per run, new facts first)
- Threads `37 7,19 * * *` = 2/day -> thread-poster.yml (4-5 posts each)
- News fetch `30 6 * * 1` -> news-fetch.yml
Every post is >= 90 minutes from its neighbours. Review after 2+ weeks: median impressions per type vs baselines
(historical map ~1,600; Claude data map ~450; fact ~410; thread opener ~890). Re-run the Analytics pull workflow to measure.

## Engage (daily replies, 2026-11-28) -- Europe/Brussels
- Engage search `13 5 * * *` -> engage-search.yml (1 X search, ~$0.05; writes engage/candidates.json)
- Claude task `forummapping-engage-picker` 05:44 -> writes engage/queue.json (1-3 random replies, random not_before times)
- Engage reply `23 9,11,12,14,16,17,19,20 * * *` -> engage-reply.yml, body {"ref":"main","inputs":{"live":"true"}}
  Each run posts at most one due reply after a random 0-7 min delay. Circuit breaker: 3 refusals in a row halt it (engage/RESUME re-enables). Refused replies land in engage/today.md.
Budget: avg 2 replies/day ~ $0.95/mo + search $1.50/mo; max 3/day ~ $2.85/mo.

## Autonomy update (2026-11-28)
- Newsletter `0 16 * * 1` -> newsletter.yml; Newsletter thread `0 4 * * 3` -> newsletter-thread.yml (GitHub schedules removed).
- Claude engage picker merged into the daily intake task (07:33). If it doesn't run, engage-reply auto-picks from candidates by keyword (conservative, 1-2 replies).
- Threads: if threads/queue/ is empty, post_thread.py re-posts the longest-rested sent thread (>= 60 days old), logged in threads/RECYCLE_LOG.csv. Fresh threads always go first.
- Facts: LOW STOCK now means the bank lasts < 90 days at 4/day (refill to 120 days); 1,106 facts = 276 days.
- No URLs in thread posts (a link post costs $0.20 vs $0.015).
Result: every product keeps posting for weeks with zero Claude runs.

## Engage replaced (2026-12-01)
X's API refuses replies to posts that don't mention us ("You can only reply to or quote posts where you
are mentioned or are the author"), so replying to viral posts is gone (engage_reply.py, engage-reply.yml,
engage/queue.json and the Claude picker step removed).
- Trend watch `13 5 * * *` -> engage-search.yml (filename kept so the cron URL stays valid) runs
  automation/trend_watch.py: 1 search of verified map/history posts with images (or trends/watch_accounts.txt
  handles if that file exists), writes trends/today.json. post_to_x.py gives up to 2 daytime map slots
  (12/15/18/21h) to maps matching those viral topics; a topic boosted once rests 3 days, a map 30 days.
- Mentions `23 10,14,18,21 * * *` -> mentions-reply.yml: replies to people who tag @forummapping asking for
  a map, with the best matching map (title + image). Max 5/day, 1 per person/day, $0.95/month cap.
- Budget (2026-12-01): engage/insights addition capped at $3/month. Mentions cap $2.30, own-post tracking cap
  $0.55; trend_watch.py searches only as often as the remaining budget allows (projected from the month's
  pace in state/insights_spend.csv, spread evenly). Daily when mentions are quiet, every few days when busy.

## Analytics: once every 4 weeks (2026-12-20)
- Daily own-post/follower tracking (perf_tracker.py) removed from the trend-watch workflow.
- "Analytics pull" workflow, input start=auto: cron-job.org fires it every Sunday 06:05; it only spends
  (~$0.65 of X owned reads) when >= 27 days have passed since state/analytics_last.txt, else exits with no
  API calls. Runs: 2027-01-17, 02-14, 03-14 ... (every 4th Sunday). Writes reports/posts-YYYY-MM-DD.csv + followers.
- Claude task "forummapping-monthly-analysis" writes the write-up the same Sunday, then re-arms itself +28 days.
- No ad-hoc analytics pulls outside this cycle.
