# Production runbook

Read this when you are investigating a GitHub Actions run, or verifying the result of a deployment.

## Getting run data
```bash
gh run list --workflow jobs.yml --limit 10          # production bot runs
gh run list --workflow company-probe.yml --limit 5   # research probes
gh run view <run-id>                                # SHA, trigger, job status
gh run view <run-id> --log                          # full log (large; prefer --log-failed or search it)
gh run view <run-id> --log-failed
```
These commands are read-only. Dispatching a workflow (`gh workflow run`) needs explicit approval.

## Investigation steps
1. Identify the exact run ID, the commit SHA, the workflow, the execution mode (`validation_only`?), the runner and the Python version.
2. Compare against the last known good run, and find the first operation that failed.
3. Look at the code and config changes between the two runs. Form competing hypotheses.
4. Prefer read-only diagnostics and deterministic offline reproduction. Let each result decide the next experiment.
5. Recommend the smallest justified fix and verify it with regression tests.

Assess each of these separately: workflow success, provider availability, inventory completeness, enrichment coverage, matching correctness, delivery, and state persistence. A green workflow doesn't mean every company was scanned. Zero notifications doesn't mean there were no relevant new jobs.

## Log interpretation
| Log / symptom | Direction |
|---|---|
| `[STALE] … ATS mapping appears invalid` | 404/422. The mapping may be invalid; verify before changing it. It doesn't by itself prove an ATS migration. |
| `[STALE-COOLDOWN] … retry after` | Backoff recorded in `data/recovery.json`. Changing it is a production-state change and needs approval. |
| `[RECOVERY]` / `[RECOVERED]` | Rediscovery ran. Its result is **never** written back to `companies.json`. |
| Temporary ATS failure | Check the HTTP status, request behavior and upstream conditions. 429/5xx doesn't rule out a request-configuration problem. |
| DNS failure | Check the hostname, DNS and the official endpoint. Transient or persistent? See the Wissen lesson below. |
| HTTP 403 | Access restriction, or an endpoint that's no longer valid. |
| HTTP 429 | Throttling, retries or request volume. For Workday, see `[WORKDAY-HEALTH] classification=` and `docs/WORKDAY.md`. |
| `fetch failed` / `worker failed` | Exception in the adapter. Reproduce it offline with the real response shape. |
| `[COVERAGE] partial enrichment` | Budgets, unresolved candidates, scheduling. |
| `X fetched, 0 matching` + `filter include=… location=…` | Active filtering and rejection reasons. Compare the adapter's location string with the `JobFilter` segment rules. |
| `[CAREER FOCUS] … outcomes={…}` | Stack, experience, description and scheduling decisions. |
| Broken notification URL | Canonical route, job status, identity. |
| Duplicate notification | URL identity, acknowledgment, state persistence. |

A log label alone doesn't establish the root cause. Report complete, partial, failed, deferred and skipped coverage separately. The HTTP counters are Workday-only and must not be presented as workflow totals.

## GitHub Actions facts
- `jobs.yml` runs only through `workflow_dispatch` from an external scheduler. There is no internal cron.
- `validation_only=true` only checks that the scheduler reached GitHub. It doesn't run the bot, so it verifies nothing about inventories, filtering, enrichment, Telegram or state.
- After a run that isn't cancelled, `jobs.yml` commits `data/seen.json`, `data/recovery.json` and `data/detail_queue.json` to `main` if any of them changed (`chore(data): update bot state [skip ci]`).

## Verifying a deployment
After an authorized deployment, prefer to wait for the next normal scheduled run. Then verify:
- the intended SHA
- the execution mode
- company coverage
- provider failures
- matching behavior
- request volume
- runtime
- Telegram acknowledgment
- state persistence
- regressions

Don't keep triggering production runs to investigate third-party throttling.

## Historical lessons
These are design lessons. They are not claims that the defects still exist.

| Investigation | Lesson |
|---|---|
| Workday widespread 429 | Look at aggregate traffic, retries and the runner environment before changing transport. |
| IBM pagination capacity | Test realistic large inventories and page-cap boundaries. |
| IBM duplicate pages | Raw totals don't prove a complete set of unique jobs. |
| Microsoft Eightfold | Avoid optimization complexity when the business benefit is low. |
| HCLTech broken URLs | Verify the actual upstream canonical routes. |
| HCLTech URL migration | Keep historical notification identity. |
| Publicis Sapient | Merge all advertised locations before filtering. |
| Publicis role matching | Don't broaden keywords without evidence about roles. |
| Wissen DNS failure | Tell a persistently broken source apart from a transient network failure. |
| NTT DATA Phenom | Verify pagination, search scope, URL contract and access conditions independently. |
| Salesforce enrichment | Prioritize relevant work without misrepresenting coverage. |
| Career-focus selection | Evaluate both false positives and false negatives. |
| Persistent rejection state | Never permanently reject an unresolved candidate. |
| Telegram delivery | Persist acknowledged delivery and keep retry eligibility. |
| Provider migrations | Avoid duplicate notifications and accidental inventory loss. |

Don't reopen historical issues during unrelated tasks.
