# Job Hunter Bot

A Python bot that checks configured company career sites for relevant software engineering jobs and sends new matches to Telegram. It filters listings by role, location, and seniority, and remembers previously delivered jobs to avoid repeat notifications.

## How it works

Run the bot with `python -m src.main`. It loads company and filter settings from `config/`, fetches listings from supported job-board providers, filters and deduplicates results, then sends new matches to Telegram when credentials are configured. Run state is stored in `data/`.

`data/seen.json` keeps delivered URLs in `seen` and confirmed rejections in
`rejected`. Both are skipped in later runs; missing or known incomplete
descriptions and unresolved locations remain eligible for retry when they
prevent a decision. Rejections
are permanent even if the posting or filter settings later change. To reassess
them, remove the relevant URLs from `rejected` without changing `seen`.

## Get started

The project is tested with Python 3.15. Install dependencies, run tests, and start the bot:

```bash
python -m pip install -r requirements.txt -c constraints.txt
python -m pytest -q
python -m src.main
```

For local Telegram delivery, set `TELEGRAM_TOKEN` and `TELEGRAM_CHAT_ID` in your environment. Keep these credentials out of the repository. GitHub Actions uses repository secrets with the same names.

## Where to look

- `config/companies.json` — companies, enabled status, and provider settings.
- `config/keywords.json` and `config/settings.json` — role filters, locations, and run options.
- `src/` and `models/` — job collection, filtering, notifications, and shared data models.
- `data/` — persistent job and recovery state used between runs.
- `research/` — optional tools for investigating and validating company job-board mappings.
- `tests/` — automated tests.

To add a company, update `config/companies.json` with its career page and a supported provider configuration. Provider implementations are in `src/providers/`.

## GitHub Actions

- `ci.yml` runs tests and registry validation on pushes and pull requests.
- `jobs.yml` runs the bot when manually dispatched or triggered by the external scheduler, and saves updated state.
- `company-probe.yml` runs selected provider research tools on manual dispatch.

The scheduled trigger is managed outside this repository; `jobs.yml` contains the workflow that runs the bot.
