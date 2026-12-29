# Engineering validation reference

Read the relevant section before making a **medium- or high-risk** change (risk tiers are defined in `CLAUDE.md`). Low-risk changes don't need any of this.

## Validation by risk tier

**Medium**: provider-specific parsing, pagination, canonical URLs, location normalization, company-specific enrichment.
- Representative success and failure fixtures.
- Compare behavior before and after.
- Compare request counts.
- Verify identity and dedup.
- Check completeness and failure classification.

**High**: shared provider infrastructure, Workday transport, concurrency/pacing/retries, global filtering, career-focus selection, detail-queue scheduling, notification delivery, persistent state.
- Compare candidate solutions explicitly.
- Deterministic HEAD-equivalence testing (below).
- Mocked load and failure tests where relevant.
- Worst-case request and runtime analysis.
- State-transition and notification regression tests.
- Review before committing.

A passing test suite alone does not establish that a high-risk change is safe.

## HEAD equivalence
Run the same deterministic workloads against the pre-change HEAD, using a temporary worktree (`git worktree add`) or fixtures. Never overwrite the user's changes.

Compare whichever of these apply:
- HTTP methods, endpoints, payloads, request count and order
- pagination offsets and retry counts
- simulated elapsed time and peak concurrency
- job IDs, canonical URLs, locations and job order
- completeness and failure classification
- direct and description-supported matches
- notification order and contents
- seen/rejected state, recovery state and detail-queue state

Only behavior you intended to change should change.

## Testing standards
- Reproduce the defect before fixing it, where practical.
- Cover positive, negative, boundary and failure cases, using representative response shapes.
- Label synthetic fixtures clearly.
- Mock network calls where they actually happen. No real sleeps and no live network; use deterministic clocks for deadline and scheduling tests.
- Never weaken assertions to make a test pass.
- Run focused tests first, then the full suite. Check exit codes, report the actual results, and never present offline mocks as live validation.

## Inventory completeness and pagination
Never conflate:
- the reported total
- raw records
- processed records
- unique IDs
- unique URLs
- location-eligible jobs
- matching jobs
- newly notified jobs

Establish the upstream pagination contract before choosing stop conditions. Account for:
- totals that are stable, rising, falling, missing or malformed
- duplicate IDs within and across pages
- identical repeated pages and partial overlap
- pages with no new IDs, empty intermediate pages and short final pages
- page-cap exhaustion
- how offsets or cursors advance
- failures on later pages
- overlap between search terms or boards
- one requisition that has several location records

Rules:
- A page cap is a safety boundary, not proof of completeness.
- A reported total doesn't mean unique requisitions unless the contract says it does.
- Advance offsets by unique-ID counts only if the contract requires it.
- Never accept a truncated inventory as complete. Use the provider's existing partial/failed semantics.

When aggregating searches, boards or locations:
- Keep source identity, deterministic order and all advertised locations.
- Dedup only on established identity equivalence. Never merge on title plus location.

Mutable search rankings without stable snapshots can't guarantee that nothing was missed. Document that limit honestly. Don't add unbounded reconciliation, repeated full crawls or auto-restarts without evidence that they help.

## Performance, concurrency and request safety
Any change to requests, retries, pagination, enrichment, scheduling or concurrency needs a request-impact review proportional to its risk. Measure or estimate:
- requests per company, per provider and per workflow
- peak in-flight requests, request-start rate and bursts
- retry amplification
- runtime on success and on failure
- deadline and cooldown behavior
- requests issued before cancellation
- the effect on other companies in the shared executor

Nested concurrency matters. The 6-worker company pool is not 6 in-flight requests, because several adapters have their own page and detail pools.

Concurrency:
- Don't raise worker counts without working out the HTTP exposure.
- Parallelize pagination only if upstream consistency allows it, and prefer independent work units.
- Keep results ordered deterministically, and account for shared mutable state.
- Define cancellation and in-flight behavior. Keep company failure semantics. Avoid speculative requests that inflate traffic on failure paths.

Retries and rate limits:
- Honor valid Retry-After values, in both numeric and HTTP-date form, and never shorten a server-requested cooldown.
- Handle missing, malformed, negative and non-finite values safely.
- Bound retries, and count initial attempts separately from retries.
- Keep deadlines, and don't start requests after a deadline has expired. A request timeout is not a wall-clock deadline.
- Distinguish per-host limits from provider-wide and workflow-wide limits.
- Don't assume more retries, slower pacing, more concurrency or a different runner will fix upstream throttling. Get evidence first.

Mocked performance validation: against HEAD, use a virtual clock, barriers and a mocked transport. Cover:
- a normal inventory and a large inventory
- first-page and later-page failures
- 429 with Retry-After
- 5xx
- connect and read timeouts
- concurrent failures
- deadline exhaustion
- in-flight requests that complete after a deadline

Never load-test real career portals.

Optimization: cut unnecessary requests without losing coverage. Skip caching, concurrency or scheduling work whose benefit is insignificant. A faster crawl that is incomplete is not an optimization.

## Filtering and career-focus changes
Check these first: `src/filters.py`, `src/career_focus.py` (`TECH`, `ROLE`, `assess`, `minimum_required_years`, `select_jobs`), `src/description_diagnostics.py`, and the orchestration in `src/main.py`.

Technology matching must distinguish:
- Java from JavaScript
- React from substring matches
- backend roles from frontend-only roles
- positive requirements from negated ones
- required skills from historical or irrelevant mentions

Experience:
- Separate required from preferred, and minimum from maximum.
- Handle ranges and alternative qualifications.
- Never infer experience from titles such as Senior, Associate, L2, Analyst or Associate Director.

Regression examples to test:
- direct title matches and description-supported matches
- ambiguous and explicitly irrelevant titles
- multi-location jobs and foreign-country conflicts
- remote eligibility
- known and unknown experience
- negated requirements
- description failures
- deferred enrichment
- previously rejected jobs

Evaluate both false positives and false negatives.

## Detail enrichment and the detail queue
Principles:
- Skip detail requests for jobs already processed.
- Keep listing coverage and detail coverage distinct.
- Prioritize without dropping unresolved candidates, and stay fair across runs.
- Respect per-company and provider budgets.
- Account for provider enrichment (`enrich_jobs`) separately from the generic `_fetch_description`.
- Never bypass provider request controls through a separate HTTP path.
- Keep Retry-After and cooldowns.
- Unavailable evidence is never a conclusive negative.

Use the constants defined in `src/detail_queue.py` rather than copying values.

For queue changes, verify:
- first-time and previously unstarted candidates
- fair scheduling
- successful and failed fetches
- backoff progression
- Retry-After
- refresh after a non-match
- matched jobs awaiting delivery
- expired experience evidence
- retention and cleanup
- interrupted runs
- persistence failures
- duplicate identities

Explain the effect on discovery and request volume before changing intervals, delays, retention or priorities.

## Telegram delivery changes
Test:
- single-batch and multi-batch success
- partial delivery and failure of a later batch
- Telegram errors
- failure to persist state
- repeated runs
- duplicate URLs
- canonical URL migration
- ordering
- jobs awaiting delivery

Keep the acknowledged state when a later batch fails. Don't promise exactly-once delivery across crashes or external failures.

## Logging and observability
Prefer concise aggregate lines with these fields:
- company, provider, operation, status
- pages, raw records, unique IDs, duplicates, parsed jobs, matching jobs
- attempts, retries, elapsed time
- coverage classification and reason

Define each counter's scope, and never label provider-specific counters as workflow totals. Never log full payloads, descriptions or sensitive headers. Diagnostic code must not change behavior or mask exceptions. Avoid permanent per-request logging, and don't add metrics just because you can.

## Completion report: full template for complex or high-risk work
- **Baseline**: SHA, initial worktree status, Python version used.
- **Findings**: confirmed root cause, evidence, unresolved hypotheses, existing limits.
- **Decision**: chosen solution, why, alternatives considered, trade-offs and risks.
- **Implementation**: changed files, intended and unchanged behavior, request/runtime impact, state and notification implications.
- **Validation**: focused tests, full suite, registry, compileall, diff checks, HEAD-equivalence or mocked load results, and live validation only if it was actually performed.
- **Status**: uncommitted, staged, committed or pushed; limits; blockers; next action; suggested commit message.

Keep these milestones distinct: Research completed / Implementation completed / Offline validated / Live validated / Production deployed.
