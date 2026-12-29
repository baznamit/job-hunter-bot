import json
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
import requests

from models import Job
from models.company import (
    Company,
    CompanyCategory,
    Provider,
    ProviderConfig,
    ProviderStatus,
    ProviderType,
)
from src.providers.capco import CapcoAdapter


def _company(
    *,
    page_size: int = 100,
    max_pages: int = 20,
    board: str | None = "capco",
) -> Company:
    return Company(
        id="capco",
        name="Capco",
        category=CompanyCategory.CONSULTING,
        priority=2,
        career_page=(
            "https://www.capco.com/Careers/Job-Search"
        ),
        provider=Provider(
            type=ProviderType.CAPCO,
            status=ProviderStatus.VERIFIED,
            config=ProviderConfig(
                api_url=(
                    "https://www.capco.com/"
                    "api/jobs/getjobs"
                ),
                public_base_url=(
                    "https://www.capco.com/en/"
                    "Careers/Job%20Search/Office%20Detail"
                ),
                page_size=page_size,
                max_pages=max_pages,
                board=board,
            ),
        ),
    )


def _response(
    total: int,
    jobs: list[dict],
) -> Mock:
    response = Mock()
    response.status_code = 200
    response.url = "https://www.capco.com/api/jobs/getjobs"
    response.headers = {}
    response.json.return_value = {
        "TotalCount": total,
        "JobPosts": jobs,
    }
    response.raise_for_status = Mock()
    return response


def test_capco_parses_normalized_job_urls():
    jobs = CapcoAdapter().parse(
        [
            {
                "JobId": "8494074",
                "Title": "Java Full Stack Developer",
                "Country": "India - Bengaluru",
                "City": None,
            }
        ],
        _company(),
    )

    assert len(jobs) == 1
    assert jobs[0].id == "8494074"
    assert jobs[0].title == "Java Full Stack Developer"
    assert jobs[0].location == "India - Bengaluru"
    assert str(jobs[0].url) == (
        "https://www.capco.com/en/Careers/"
        "Job%20Search/Office%20Detail?gh_jid=8494074"
    )


@patch("src.providers.capco.requests.post")
def test_capco_fetches_all_pages(mock_post):
    mock_post.side_effect = [
        _response(
            3,
            [
                {
                    "JobId": "1",
                    "Title": "Java Developer",
                    "Country": "India - Mumbai",
                },
                {
                    "JobId": "2",
                    "Title": "Backend Engineer",
                    "Country": "India - Bengaluru",
                },
            ],
        ),
        _response(
            3,
            [
                {
                    "JobId": "3",
                    "Title": "Software Engineer",
                    "Country": "India - Pune",
                }
            ],
        ),
    ]

    jobs = CapcoAdapter().fetch_jobs(
        _company(page_size=2)
    )

    assert [job.id for job in jobs] == ["1", "2", "3"]
    assert mock_post.call_count == 2
    assert [
        call.kwargs["data"]["JobsSkip"]
        for call in mock_post.call_args_list
    ] == [0, 2]


@patch("src.providers.capco.requests.post")
def test_capco_rejects_duplicate_inventory(mock_post):
    mock_post.side_effect = [
        _response(
            2,
            [
                {
                    "JobId": "1",
                    "Title": "Java Developer",
                    "Country": "India - Mumbai",
                }
            ],
        ),
        _response(
            2,
            [
                {
                    "JobId": "1",
                    "Title": "Java Developer",
                    "Country": "India - Mumbai",
                }
            ],
        ),
    ]

    try:
        CapcoAdapter().fetch_jobs(
            _company(page_size=1)
        )
    except RuntimeError as exc:
        assert "repeated job 1" in str(exc)
    else:
        raise AssertionError(
            "Expected duplicate inventory to fail"
        )


_ESCAPED_BODY = (
    "&lt;p&gt;Build Java &amp;amp; Spring Boot services.&lt;/p&gt;"
    "&lt;p&gt;Requires 3 years of experience.&lt;/p&gt;"
)


def _capco_job(job_id: str = "8494074") -> Job:
    return Job(
        id=job_id,
        title="Software Engineer",
        company="Capco",
        location="India - Mumbai",
        url=(
            "https://www.capco.com/en/Careers/Job%20Search/"
            f"Office%20Detail?gh_jid={job_id}"
        ),
    )


def _greenhouse_response(body=None, status=200, headers=None) -> Mock:
    response = Mock()
    response.status_code = status
    response.url = "https://boards-api.greenhouse.io/v1/boards/capco/jobs/8494074"
    response.headers = headers or {}
    if isinstance(body, Exception):
        response.json.side_effect = body
    else:
        response.json.return_value = body
    response.raise_for_status = Mock(
        side_effect=requests.HTTPError("error") if status >= 400 else None
    )
    return response


def test_capco_registry_pins_embedded_greenhouse_board():
    registry = json.loads(
        (Path(__file__).resolve().parent.parent / "config" / "companies.json")
        .read_text(encoding="utf-8")
    )
    capco = next(item for item in registry["companies"] if item["id"] == "capco")

    assert capco["provider"]["config"]["board"] == "capco"


@patch("src.providers.capco.requests.get")
def test_capco_fetch_description_uses_greenhouse_job_api(mock_get):
    mock_get.return_value = _greenhouse_response(
        {"id": 8494074, "title": "Software Engineer", "content": _ESCAPED_BODY}
    )

    description, attempts, retry_after = CapcoAdapter().fetch_description(
        _company(), _capco_job(), 5,
    )

    assert description == (
        "<p>Build Java &amp; Spring Boot services.</p>"
        "<p>Requires 3 years of experience.</p>"
    )
    assert (attempts, retry_after) == (1, 0.0)
    assert mock_get.call_args.args == (
        "https://boards-api.greenhouse.io/v1/boards/capco/jobs/8494074",
    )


@pytest.mark.parametrize(
    ("board", "job_id", "remaining"),
    [
        ("capco", "8494074", 0),
        (None, "8494074", 5),
        ("capco/../x", "8494074", 5),
        ("capco", "84940a74", 5),
    ],
    ids=["no_budget", "no_board", "unsafe_board", "non_numeric_id"],
)
@patch("src.providers.capco.requests.get")
def test_capco_fetch_description_makes_no_request_without_safe_inputs(
    mock_get, board, job_id, remaining,
):
    assert CapcoAdapter().fetch_description(
        _company(board=board), _capco_job(job_id), remaining,
    ) == (None, 0, 0.0)
    mock_get.assert_not_called()


@pytest.mark.parametrize(
    ("response_or_error", "retry_after"),
    [
        (_greenhouse_response(status=429, headers={"Retry-After": "60"}), 60.0),
        (_greenhouse_response(status=404), 0.0),
        (requests.ConnectionError("reset"), 0.0),
        (_greenhouse_response(ValueError("not json")), 0.0),
        (_greenhouse_response(["unexpected"]), 0.0),
        (_greenhouse_response({"id": 1, "content": _ESCAPED_BODY}), 0.0),
        (_greenhouse_response({"id": 8494074, "content": "  "}), 0.0),
    ],
    ids=[
        "rate_limited", "closed_posting", "transport", "non_json",
        "wrong_shape", "id_mismatch", "empty_content",
    ],
)
@patch("src.providers.capco.requests.get")
def test_capco_fetch_description_failures_return_none_for_deferral(
    mock_get, response_or_error, retry_after,
):
    if isinstance(response_or_error, Exception):
        mock_get.side_effect = response_or_error
    else:
        mock_get.return_value = response_or_error

    assert CapcoAdapter().fetch_description(
        _company(), _capco_job(), 5,
    ) == (None, 1, retry_after)


@patch("src.providers.capco.requests.get")
def test_capco_untagged_title_is_confirmed_through_career_focus(mock_get):
    from src.detail_queue import CompanyDetailQueue
    from src.filters import JobFilter
    from src.main import _run_company

    mock_get.return_value = _greenhouse_response(
        {"id": 8494074, "content": _ESCAPED_BODY}
    )
    queue = CompanyDetailQueue({}, now=1_000)
    job = _capco_job()

    with (
        patch("src.main._fetch_jobs_with_recovery", return_value=([job], None)),
        patch("src.career_focus._fetch_description") as page_fetch,
    ):
        result = _run_company(
            _company(),
            adapter=CapcoAdapter(),
            job_filter=JobFilter(career_focus=True),
            recovery_store=None,
            recovery_settings={},
            detail_queue=queue,
        )

    page_fetch.assert_not_called()
    mock_get.assert_called_once()
    assert [str(match.url) for match in result.matching] == [str(job.url)]
    assert result.matching[0].tech_tags == ["Java", "Spring Boot"]
    assert len(queue.records) == 1
