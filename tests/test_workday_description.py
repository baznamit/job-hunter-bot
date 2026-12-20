from unittest.mock import Mock

import pytest
import requests

from models import Job
from research.detail_queue_probe import LIVE_URL
from src.providers.workday import WorkdayAdapter, WorkdayRequestPolicy

CXS = b'{"jobPostingInfo": {"jobDescription": "Java and React"}}'
HTML = (
    b'<script type="application/ld+json">{"@type":"JobPosting",'
    b'"identifier":{"value":"10132053"},"description":"Java and React"}</script>'
)


def response(url, body, status=200):
    result = requests.Response()
    result.url = url
    result.status_code = status
    result.headers["Retry-After"] = "7200"
    result._content = body
    result._content_consumed = True
    return result


@pytest.mark.parametrize(
    "body,status,limit,expected",
    [
        (CXS, 200, 2, ("Java and React", 1, 0)),
        (b"{}", 200, 2, ("Java and React", 2, 0)),
        (b"invalid JSON", 200, 2, ("Java and React", 2, 0)),
        (b"{}", 200, 1, (None, 1, 0)),
        (b"{}", 429, 2, (None, 1, 7200)),
        (b'{"jobPostingInfo":{"canApply":false}}', 200, 2, (None, 1, 0)),
    ],
)
def test_workday_description_routes_to_posting_board(monkeypatch, body, status, limit, expected):
    url = LIVE_URL.replace("GMI_External_Careers", "SecondBoard")
    job = Job(id="10132053", title="Software Engineer", location="Mumbai", company="Test", url=url)
    calls = []

    def get(target, **kwargs):
        calls.append(target)
        return response(target, body, status) if "/wday/cxs/" in target else response(target, HTML)

    monkeypatch.setattr(requests, "get", get)
    adapter = WorkdayAdapter(WorkdayRequestPolicy(pacing_seconds=0))
    company = Mock(id="test", name="Test")
    assert adapter.fetch_description(company, job, limit) == expected
    assert "/wday/cxs/genmills/SecondBoard/job/" in calls[0]
    assert len(calls) == expected[1]
    if len(calls) == 2:
        assert calls[1] == url
    if status == 429:
        assert adapter.fetch_description(company, job, limit) == (None, 0, 0)
        assert len(calls) == 1


def test_public_description_requires_matching_posting():
    assert WorkdayAdapter._public_posting_description(HTML, "/job/Other_222") is None


def test_public_description_skips_expired_posting():
    expired = HTML.replace(b'"description":', b'"validThrough":"2000-01-01","description":')
    assert WorkdayAdapter._public_posting_description(expired, "/job/Test_10132053") is None
