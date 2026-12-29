# ATS integration and research reference

Read this before adding a company or provider, probing a career site, or changing a provider's URL format. The summary rules are in `CLAUDE.md`. This file holds the detailed checklists.

## Adding a company: detailed checks

### Check existing coverage
Look in `config/companies.json` for existing IDs, other spellings of the name, subsidiaries, multiple boards, disabled entries, stale mappings and overlapping recruitment sources. Don't add a duplicate just because the name is spelled differently.

### Verify official ATS evidence
- the official careers portal and its current job search page
- the public listing source and the exact ATS
- required identifiers (tenant, board, site, ...)
- request method and parameters
- response structure
- pagination
- canonical job-detail URLs
- relevant India inventory
- compatibility with an existing adapter

Workday needs `tenant`, `cluster` and `board`/`boards`, taken from verified official `https://{tenant}.{cluster}.myworkdayjobs.com/{board}` URLs. Never guess tenants or boards.

### Tests for a new registry entry
- the exact registry configuration
- the company ID is unique
- dispatch to the correct provider
- request URLs and parameters
- representative pagination
- normalized job IDs
- canonical URLs
- location handling
- existing failure behavior

Use these as references: `tests/test_cisco_workday_config.py`, `tests/test_new_company_successfactors_config.py`, `tests/test_registry_validator.py`.

### Enabling
Enable an entry only once the official source and adapter compatibility have been verified. A `verified` or `tested` status must never rest on a mock alone.

## Adding a provider: test matrix

Cover whichever of these apply:
- successful parsing
- unexpected response shapes
- missing identifiers
- invalid canonical URLs
- pagination boundaries
- duplicate IDs
- repeated pages
- changing totals
- empty intermediate pages
- short final pages
- page-cap exhaustion
- HTTP 429
- HTTP 5xx
- timeouts
- multi-location jobs
- rejection of incomplete inventory
- deterministic ordering

Mock HTTP where the call actually happens, e.g. `@patch("src.providers.<name>.requests.get")`. Keep fixtures small, and put sanitized large payloads in `tests/fixtures/`. Unit tests never touch the network.

Add a provider only when no existing adapter can safely handle the verified source. Two companies using similarly branded front ends is not a reason for a generic abstraction.

Know how each provider separates these cases, and follow its existing semantics:
- a harmless malformed record
- an invalid top-level response
- a record that can't be normalized safely
- a partial inventory
- a provider failure

Don't silently drop potentially valid vacancies because a parsed field is missing.

## Research methodology

The goal is reliable discovery of relevant vacancies. An HTTP 200, or getting some records back, is not enough.

```text
Official careers portal -> current search/listing source -> active job-detail page
  -> application destination -> verified ATS contract -> existing adapter compatibility
```

For each company, establish:
- the official careers URL and listing URL
- the ATS
- the public inventory endpoint
- method and parameters
- response structure
- identifiers
- pagination semantics
- reported totals
- distinct job identities
- canonical detail URLs
- India locations and multi-location behavior
- overlapping boards or business units
- adapter compatibility
- access and completeness limitations

Don't assume:
- a careers front end tells you the underlying ATS
- an Apply destination exposes a usable public inventory
- configuration from a preview, test or staging tenant carries over to production

### Verdicts
- **READY**: source, exact config, adapter compatibility, pagination, identity and URL behavior are all verified.
- **PROBE REQUIRED**: the source is established, but one specific testable detail is still open.
- **UNRESOLVED**: no reliable public inventory or configuration has been found.

Never enable an unverified integration just to increase coverage.

### Evidence quality
- Keep observed record counts separate from authoritative totals, and raw records separate from unique requisitions.
- A mock proves the code's behavior. It does not prove live compatibility.
- A live sample proves only what that sample showed.
- Don't claim exhaustive coverage without evidence.
- Don't call a source unavailable because one network environment failed.

### Access and safety
- Use only official public sources, within their terms, rate limits and your organization's network policy.
- No auth bypass, CAPTCHA bypass, anti-bot evasion, private recruitment APIs or guessed hidden identifiers.
- Stop on HTTP 429 or an explicit access restriction.
- Never expose cookies, credentials, auth headers or sensitive payloads.

## Probe batches (`research/company_probe.py`)

Workflow: prepare the probe locally → offline tests → review → authorized commit and push → authorized dispatch of **Company ATS Probe** (`company-probe.yml`) → read the Actions log → make an evidence-backed decision. Local and Actions runs are different environments. When their results differ, investigate why rather than treating either one as authoritative.

### Adding a batch
1. Add a clearly named `# ====` section.
2. Add verified official URLs or ATS params, e.g. a `LABEL -> [urls]` dict, or `{"tenant","cluster","board"}`.
3. Reuse `limited_get`, `classify_page`, `inspect_html` and `inspect_company_page_structure`. Check their signatures first.
4. Create a bounded `requests.Session` and close it in `finally`.
5. Print explicit verdict lines (`[LABEL] key=value`) and finish with the completion lines: `[X_BATCH] COMPLETE`, "No registry changes / No state writes / No Telegram notifications".
6. Add an argparse flag and an `elif` branch in `__main__`. Flags are checked in `if/elif` order, so the first matching flag wins.
7. In `company-probe.yml`, update **both** the input `options` and the `case` dispatch.
8. Add offline tests for the pure helpers using small HTML snippets.

To probe a registered company with a modified configuration, use `company.model_copy(update={"provider": Provider(...)}, deep=True)` and run the real adapter.

### Probe rules
- Bound requests, timeouts, response sizes and pagination.
- Follow only pagination contracts you have actually observed. Never invent query parameters, Oracle site numbers or tenants.
- Use only the verified public request method, and don't crawl the full inventory during initial research.
- Print sanitized aggregates only. Never print hidden form values or tokens.
- Never write to the registry or persistent state, and never send Telegram messages.

### Tooling caveats
- `research/discovery.py` auto-detects only Greenhouse, Lever, Ashby and Workday.
- `company_probe.py` contains dead code: the module docstring is stale, and `probe_atlassian*`, `probe_new_workday`, `probe_new_company_page` and `_probe_zycus` are never called. `company-probe.yml` comments mention `research.new_company_stage{2,3,4}_probe`, which don't exist. Don't build on any of these, and don't clean them up during unrelated work.

## Canonical URLs and identity

A notification is only useful if its URL opens the intended vacancy.

- Use verified official canonical URLs and stable source IDs. Never invent slugs or routes.
- Validate URL components, encode deterministically (no double encoding), and keep any locale the provider requires.
- A removed vacancy is different from an invalid URL pattern. An HTTP 200 can still be an error page.
- A unit test asserting a URL string doesn't prove the site accepts that route.

### Before changing a provider's URL format
- Check identity and dedup behavior.
- Could jobs that were already notified be re-sent?
- Could different jobs become equivalent?
- Test old and new formats, malformed URLs, lookalike domains and different job IDs.
- Don't rewrite persistent state automatically.
- Don't add a live check per job without approval.

`src/hcltech_urls.py` is the reference for keeping legacy and canonical URLs equivalent. It is not a universal rule.
