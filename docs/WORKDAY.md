# Workday engineering safeguards

Workday is a major dependency and has had intermittent HTTP 429 failures across hosts. Treat any shared Workday change as **high risk**: see `docs/ENGINEERING_VALIDATION.md`.

## Inspect before modifying
- `src/providers/workday.py`: `WorkdayRequestPolicy`, `WorkdayAdapter`, coverage reports
- the `workday` block in `config/settings.json`
- the Workday health diagnostics: `[WORKDAY-HEALTH]` in `src/main.py`, and `--workday-health` / `--workday-rate-limit-sample` in `research/company_probe.py`
- the listing and detail request paths, company deadlines, the relevant tests (`tests/test_workday_*.py`, `tests/test_cisco_workday_config.py`), and recent successful and failed Actions runs

## Investigate
- 429s by stage: first listing, later pagination, detail enrichment
- how many distinct hosts are affected
- per-host pacing and the aggregate request-start rate
- nested concurrency
- retry amplification
- Retry-After handling
- deadline behavior
- the runner environment
- request volume added by new companies
- description-fetching traffic
- correlated failures across hosts

Correlation between AWS/Azure runners and Workday failures has been seen in the past, but it doesn't prove causation. A widespread failure isn't necessarily caused by local concurrency, and a run that succeeds on one runner doesn't prove the transport is safe.

## Preserve
- bounded retries
- deadline checks
- coverage classification
- correct location enrichment
- handling of completed and in-flight results
- partial-coverage reporting
- stable canonical job URLs

Don't add provider-wide throttling, circuit breakers or concurrency changes without comparing their effect on both healthy and failing workloads. A circuit breaker can cut futile requests, but it doesn't restore coverage.

## Salesforce
Salesforce has large inventories with ambiguous locations, and its enrichment is persistently partial. It also has company-specific branches in `src/main.py`: the candidate classifier and description promotion.

When optimizing it:
- Measure candidate relevance and request cost.
- Keep location completeness separate from selection completeness.
- Keep description-supported matching.
- Accounting that doesn't affect selection is not proof that a request can safely be skipped.
- Prefer evidence-backed prioritization over arbitrary truncation.
- Re-check the current career-focus and detail-queue behavior before relying on older Salesforce investigations.
