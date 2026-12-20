"""Exercise the production runner using isolated state and an actual Workday detail."""

import os
from pathlib import Path
from unittest.mock import Mock, patch

import requests

from models import Job
from src.career_focus import DETAIL_LIMIT
from src.detail_queue import DetailQueue
from src.filters import JobFilter
from src.main import _run_company, _send_notifications, _settings
from research.loader import load_registry
from src.store import SeenStore
from src.providers.workday import WorkdayAdapter

LIVE_ID = "10132053"
LIVE_URL = (
    "https://genmills.wd1.myworkdayjobs.com/en-US/GMI_External_Careers/job/"
    "Powai-Mumbai-MH/Infrastructure-Engineer-II---Integration_10132053"
)
RECOVERABLE = {LIVE_ID, "fixture-recoverable"}


def main():
    phase = os.environ["QUEUE_PROBE_PHASE"]
    state = Path(os.environ["QUEUE_PROBE_STATE"])
    state.mkdir(parents=True, exist_ok=True)
    queue_file, seen_file = state / "queue.json", state / "seen.json"
    if phase == "seed":
        assert not queue_file.exists() and not seen_file.exists()
        seen_file.write_text('{"seen": []}\n')
    else:
        assert queue_file.is_file() and seen_file.is_file()

    company = next(c for c in load_registry().companies if c.id == "generalmills")
    blockers = [
        Job(id=f"blocker-{i}", title="Software Engineer", location="Mumbai",
            company=company.name, url=f"https://example.com/blocker-{i}")
        for i in range(DETAIL_LIMIT)
    ]
    target = Job(
        id=LIVE_ID, title="Infrastructure Engineer II – Integration",
        location="Mumbai", company=company.name, url=LIVE_URL,
    )
    fixture = Job(
        id="fixture-recoverable", title="Software Engineer",
        location="Mumbai", company=company.name, url="https://example.com/recoverable",
    )
    if phase in {"recover", "repeat"}:
        blockers = blockers[:2]  # Three synthetic listings close before recovery.
    inventory = blockers + [target, fixture, target, fixture]
    clock = {"seed": 1000000, "throttle": 1003600, "recover": 1014400, "repeat": 1018000}[phase]
    with patch("src.detail_queue.time", return_value=clock):
        queue = DetailQueue(queue_file)
    store = SeenStore(seen_file)
    attempted = []

    adapter = WorkdayAdapter()
    fetch_workday = adapter.fetch_description
    get = requests.get
    live_requests = []

    def request(url, **kwargs):
        live_requests.append(url)
        if "/wday/cxs/" not in url:
            return get(url, **kwargs)
        response = requests.Response()
        response.url = url
        response.status_code = 429 if phase == "throttle" else 200
        response.headers["Retry-After"] = "7200"
        response._content = b'{"jobPostingInfo": {"canApply": true}}'
        response._content_consumed = True
        return response

    def detail(company, job, remaining):
        attempted.append(job.id)
        if job.id == LIVE_ID:
            return fetch_workday(company, job, remaining)
        if job.id == fixture.id and phase != "throttle":
            return "Build Java and React applications. 3 years of experience.", 1, 0
        return None, 1, 0

    sender = Mock()
    with (
        patch("src.main._fetch_jobs_with_recovery", return_value=(inventory, None)),
        patch.object(adapter, "fetch_description", side_effect=detail),
        patch("src.providers.workday.requests.get", side_effect=request),
    ):
        result = _run_company(
            company, adapter, JobFilter(career_focus=True), None, {},
            notified_store=store, detail_queue=queue.company(company.id),
        )
    assert result.success, result.error
    assert len(attempted) <= DETAIL_LIMIT
    selected = store.filter_new(result.matching)
    if phase == "seed":
        assert len(attempted) == DETAIL_LIMIT and RECOVERABLE.isdisjoint(attempted)
        assert not selected and result.duplicate_jobs_skipped == 2
    elif phase == "throttle":
        assert not selected and store.count == 0
        assert len(live_requests) == 1 and "/wday/cxs/" in live_requests[0]
        assert queue.company(company.id).cooling_down(str(target.url))
    elif phase == "recover":
        assert len(live_requests) == 2 and live_requests[-1] == LIVE_URL
        assert RECOVERABLE <= set(attempted), attempted
        assert {job.id for job in selected} == RECOVERABLE, selected
        _send_notifications(store, sender, selected, 25, _settings())
        sender.send_message.assert_called_once()
        assert store.count == 2
    else:
        assert RECOVERABLE.isdisjoint(attempted) and not selected
        assert result.jobs_skipped_notified == 2 and store.count == 2
        sender.send_message.assert_not_called()
        assert not live_requests
    queue.save()
    print(
        f"QUEUE_PROBE phase={phase} detail_attempts={len(attempted)} "
        f"seen_skipped={result.jobs_skipped_notified} "
        f"duplicate_rows={result.duplicate_jobs_skipped} "
        f"simulated_sends={sender.send_message.call_count} "
        f"selected={[job.id for job in selected]} recorded={store.count}"
    )


if __name__ == "__main__":
    main()
