"""Read-only comparison against the postingDescription-only Infosys adapter."""

from pathlib import Path

from research.loader import load_registry
from src.career_focus import assess, candidate_jobs, select_jobs
from src.filters import JobFilter
from src.providers.infosys import InfosysAdapter
from src.store import SeenStore


def main():
    company = next(c for c in load_registry().companies if c.id == "infosys")
    adapter = InfosysAdapter()
    path = Path("data/seen.json")
    before_state = path.read_bytes()
    inventory = adapter.fetch_job_inventory(company)
    store = SeenStore(path)
    jobs, notified, duplicates = store.filter_new_with_counts(inventory)
    baseline = [
        job.model_copy(update={
            "description": job.source_metadata.get("postingDescription") or None,
            "source_metadata": {},
            "role_designation": None,
            "source_minimum_years": None,
        })
        for job in jobs
    ]
    job_filter = JobFilter(career_focus=True)
    old, _, _, old_report = select_jobs(baseline, job_filter)
    new, _, _, new_report = select_jobs(jobs, job_filter)
    old_ids = {job.id for job in old}
    new_ids = {job.id for job in new}
    print(
        f"inventory={len(inventory)} notified_skipped={notified} duplicates={duplicates} "
        f"unnotified={len(jobs)} candidates={len(candidate_jobs(baseline, job_filter))}"
        f"->{len(candidate_jobs(jobs, job_filter))} matches={len(old)}->{len(new)} "
        f"requests={old_report.detail_requests}->{new_report.detail_requests} "
        f"deferred={old_report.detail_budget_exhausted}->{new_report.detail_budget_exhausted}"
    )
    for job in new:
        if job.id not in old_ids:
            _, reason = assess(job, job.description)
            print(f"RECOVERED {job.title} | {job.location} | {job.tech_tags} | "
                  f"minimum={job.minimum_years} | reason={reason} | {job.url}")
    for job in jobs:
        if job.id in old_ids - new_ids:
            _, reason = assess(job, job.description)
            print(f"REMOVED {job.title} | source_minimum={job.source_minimum_years} | "
                  f"reason={reason} | {job.url}")
    assert path.read_bytes() == before_state
    assert not any(store.contains_url(str(job.url)) for job in new)


if __name__ == "__main__":
    main()
