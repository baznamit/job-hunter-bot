"""Compare description handling on one live inventory snapshot per company."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from research.loader import load_registry
from src.career_focus import select_jobs
from src.filters import JobFilter
from src.main import _ADAPTERS, _fetch_adapter_inventory
from src.store import SeenStore


def probe(company):
    store = SeenStore(Path("data/seen.json"))
    jobs = store.filter_new(
        _fetch_adapter_inventory(_ADAPTERS[company.provider.type], company, store)
    )
    job_filter = JobFilter(career_focus=True)
    baseline, _, _, old = select_jobs(
        [job.model_copy(update={"description": None}) for job in jobs], job_filter
    )
    updated, _, _, new = select_jobs(jobs, job_filter)
    before = {str(job.url): job for job in baseline}
    after = {str(job.url): job for job in updated}
    print(
        f"{company.id} unseen={len(jobs)} matches={len(before)}->{len(after)} "
        f"requests={old.detail_requests}->{new.detail_requests} "
        f"deferred={old.detail_budget_exhausted}->{new.detail_budget_exhausted}",
        flush=True,
    )
    for label, difference in (
        ("RECOVERED", after.keys() - before.keys()),
        ("LOST", before.keys() - after.keys()),
    ):
        for url in sorted(difference):
            job = (after if label == "RECOVERED" else before)[url]
            print(
                f"{label} [{company.id}] {job.title} | {job.location} | "
                f"{job.tech_tags} | minimum={job.minimum_years} | {url}",
                flush=True,
            )


if __name__ == "__main__":
    from sys import argv

    chosen = set(argv[1:]) or {"goldmansachs", "infosys", "capgemini", "nomura"}
    companies = [company for company in load_registry().companies if company.id in chosen]
    if {company.id for company in companies} != chosen:
        raise SystemExit("Unknown company ID")
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(probe, companies))
