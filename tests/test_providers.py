import json
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from models import Job
from models.company import (
    Company,
    CompanyCategory,
    Provider,
    ProviderConfig,
    ProviderStatus,
    ProviderType,
)
from src.filters import JobFilter
from src.providers.greenhouse import GreenhouseAdapter
from src.providers.lever import LeverAdapter
from src.providers.ashby import AshbyAdapter
from src.providers.workday import (
    WorkdayAdapter,
    WorkdayRequestPolicy,
)
from src.providers.smartrecruiters import SmartRecruitersAdapter
from src.providers.oracle import OracleAdapter
from src.providers.higher import HigherAdapter

FIXTURES = Path(__file__).parent / "fixtures"


def _company(provider_type: ProviderType, **config) -> Company:
    return Company(
        id="test",
        name="Test Co",
        category=CompanyCategory.SAAS,
        priority=1,
        career_page="https://example.com/careers",
        provider=Provider(
            type=provider_type,
            status=ProviderStatus.PARTIAL,
            config=ProviderConfig(**config),
        ),
    )


# ── Greenhouse ────────────────────────────────────────────────────────────────

def test_greenhouse_parses_valid_jobs():
    raw = json.loads((FIXTURES / "greenhouse_response.json").read_text())
    company = _company(ProviderType.GREENHOUSE, board="postman")
    jobs = GreenhouseAdapter().parse(raw, company)

    # Third item has null absolute_url and should be silently skipped.
    assert len(jobs) == 2
    assert all(isinstance(j, Job) for j in jobs)


def test_greenhouse_job_fields():
    raw = json.loads((FIXTURES / "greenhouse_response.json").read_text())
    company = _company(ProviderType.GREENHOUSE, board="postman")
    job = GreenhouseAdapter().parse(raw, company)[0]

    assert job.id == "7865432"
    assert job.title == "Software Engineer - Backend"
    assert job.company == "Test Co"
    assert job.location == "Bangalore, India"
    assert job.department == "Engineering"
    assert job.posted_at is not None


def test_greenhouse_preserves_feed_description():
    company = _company(ProviderType.GREENHOUSE, board="postman")
    raw = {"jobs": [{
        "id": 1, "title": "Backend Engineer",
        "absolute_url": "https://example.com/jobs/1",
        "content": "Build Java and Spring Boot services.",
    }]}

    assert GreenhouseAdapter().parse(raw, company)[0].description == raw["jobs"][0]["content"]


@patch("src.providers.greenhouse.requests.get")
def test_greenhouse_listing_omits_job_content(mock_get):
    response = mock_get.return_value
    response.status_code = 200
    response.json.return_value = {"jobs": []}
    GreenhouseAdapter()._fetch_raw(_company(ProviderType.GREENHOUSE, board="postman"))

    assert "params" not in mock_get.call_args.kwargs


@patch.object(GreenhouseAdapter, "_fetch_raw", return_value={"jobs": []})
def test_greenhouse_inventory_accepts_notified_url_predicate(mock_fetch_raw):
    company = _company(ProviderType.GREENHOUSE, board="postman")

    jobs = GreenhouseAdapter().fetch_job_inventory(
        company,
        is_notified_url=lambda _url: True,
    )

    assert jobs == []
    mock_fetch_raw.assert_called_once_with(company)


@patch("src.providers.greenhouse.requests.get")
def test_greenhouse_fetches_detail_description_for_requested_job(mock_get):
    response = mock_get.return_value
    response.status_code = 200
    response.json.return_value = {"content": "Java Spring Boot role description."}
    company = _company(ProviderType.GREENHOUSE, board="postman")
    job = Job(
        id="7865432",
        title="Backend Engineer",
        company="Test Co",
        location="Bengaluru",
        url="https://boards.greenhouse.io/postman/jobs/7865432",
    )

    description = GreenhouseAdapter()._fetch_job_description(job, company)

    assert description == "Java Spring Boot role description."
    assert mock_get.call_args.args[0].endswith("/jobs/7865432")
    assert "params" not in mock_get.call_args.kwargs


def test_greenhouse_null_location_defaults_to_unknown():
    raw = json.loads((FIXTURES / "greenhouse_response.json").read_text())
    company = _company(ProviderType.GREENHOUSE, board="postman")
    jobs = GreenhouseAdapter().parse(raw, company)
    remote_job = jobs[1]

    assert remote_job.location == "Remote"


# ── Lever ─────────────────────────────────────────────────────────────────────

def test_lever_parses_valid_jobs():
    raw = json.loads((FIXTURES / "lever_response.json").read_text())
    company = _company(ProviderType.LEVER, board="atlassian")
    jobs = LeverAdapter().parse(raw, company)

    assert len(jobs) == 2
    assert all(isinstance(j, Job) for j in jobs)


def test_lever_job_fields():
    raw = json.loads((FIXTURES / "lever_response.json").read_text())
    company = _company(ProviderType.LEVER, board="atlassian")
    job = LeverAdapter().parse(raw, company)[0]

    assert job.id == "abc-123-def-456"
    assert job.title == "Backend Engineer"
    assert job.company == "Test Co"
    assert job.location == "Bengaluru, India"
    assert job.department == "Engineering"
    assert job.remote is False
    assert job.posted_at is not None


def test_lever_preserves_role_description_and_skills():
    company = _company(ProviderType.LEVER, board="example")
    raw = [{
        "id": "1", "text": "Backend Engineer",
        "hostedUrl": "https://example.com/jobs/1",
        "categories": {}, "openingPlain": "Build APIs.",
        "descriptionBodyPlain": "Use Java and Spring Boot.",
        "lists": [{"text": "Requirements", "content": "4 years experience"}],
        "additionalPlain": "This company builds great products.",
    }]

    description = LeverAdapter().parse(raw, company)[0].description
    assert "Build APIs." in description
    assert "Java and Spring Boot." in description
    assert "Requirements" in description
    assert "4 years experience" in description
    assert "great products" not in description


@patch("src.providers.lever.requests.get")
def test_lever_inventory_uses_lightweight_html(mock_get):
    mock_get.return_value.status_code = 200
    mock_get.return_value.text = (
        '<div class="lever"><ul>'
        '<li><a href="https://jobs.lever.co/cred/posting-123">'
        "Backend Engineer</a></li></ul></div>"
    )
    company = _company(ProviderType.LEVER, board="cred")

    jobs = LeverAdapter().fetch_job_inventory(company)

    assert len(jobs) == 1
    assert jobs[0].id == "posting-123"
    assert jobs[0].title == "Backend Engineer"
    assert jobs[0].location == "Unknown"
    assert jobs[0].description is None
    assert mock_get.call_args.args[0].endswith("/postings/cred?mode=html")
    assert mock_get.call_args.kwargs["headers"]["Accept"] == "text/html"


@patch("src.providers.lever.requests.get")
def test_lever_detail_enriches_location_and_description(mock_get):
    mock_get.return_value.status_code = 200
    mock_get.return_value.json.return_value = {
        "id": "posting-123",
        "text": "Backend Engineer",
        "hostedUrl": "https://jobs.lever.co/cred/posting-123",
        "categories": {"location": "Mumbai, India", "department": "Engineering"},
        "descriptionPlain": "Build Java and Spring Boot services.",
        "createdAt": 1_700_000_000_000,
    }
    company = _company(ProviderType.LEVER, board="cred")
    job = Job(
        id="posting-123",
        title="Backend Engineer",
        company="Test Co",
        location="Unknown",
        url="https://jobs.lever.co/cred/posting-123",
    )

    enriched = LeverAdapter()._fetch_posting_detail(job, company)

    assert enriched.location == "Mumbai, India"
    assert enriched.department == "Engineering"
    assert enriched.description == "Build Java and Spring Boot services."
    assert mock_get.call_args.args[0].endswith("/postings/cred/posting-123?mode=json")


def test_lever_empty_location_falls_back_to_remote():
    raw = json.loads((FIXTURES / "lever_response.json").read_text())
    company = _company(ProviderType.LEVER, board="atlassian")
    remote_job = LeverAdapter().parse(raw, company)[1]

    assert remote_job.location == "Remote"
    assert remote_job.remote is True


# ── Ashby ─────────────────────────────────────────────────────────────────────

def test_ashby_parses_valid_jobs():
    raw = json.loads((FIXTURES / "ashby_response.json").read_text())
    company = _company(ProviderType.ASHBY, organization="navi")
    jobs = AshbyAdapter().parse(raw, company)

    assert len(jobs) == 2
    assert all(isinstance(j, Job) for j in jobs)


def test_ashby_job_fields():
    raw = json.loads((FIXTURES / "ashby_response.json").read_text())
    company = _company(ProviderType.ASHBY, organization="navi")
    job = AshbyAdapter().parse(raw, company)[0]

    assert job.id == "xyz-456-abc"
    assert job.title == "Software Engineer"
    assert job.company == "Test Co"
    assert job.location == "Bengaluru, Karnataka, India"
    assert job.department == "Technology"
    assert job.remote is False
    assert job.posted_at is not None


def test_ashby_null_location_defaults_to_unknown():
    raw = json.loads((FIXTURES / "ashby_response.json").read_text())
    company = _company(ProviderType.ASHBY, organization="navi")
    jobs = AshbyAdapter().parse(raw, company)
    remote_job = jobs[1]

    assert remote_job.location == "Unknown"
    assert remote_job.remote is True

# ── Workday ───────────────────────────────────────────────────────────────────

def test_workday_builds_public_job_url():
    company = _company(
        ProviderType.WORKDAY,
        tenant="visa",
        board="Visa",
        cluster="wd5",
    )

    raw = {
        "jobPostings": [
            {
                "title": "Software Engineer",
                "externalPath": "/job/Bangalore-IND/Software-Engineer_R123456",
                "locationsText": "Bangalore, India",
            }
        ]
    }

    jobs = WorkdayAdapter().parse(raw, company)

    assert len(jobs) == 1

    job = jobs[0]

    assert job.title == "Software Engineer"
    assert job.location == "Bangalore, India"
    assert str(job.url) == (
    "https://visa.wd5.myworkdayjobs.com/"
    "en-US/Visa/job/Bangalore-IND/Software-Engineer_R123456"
    )


class _FakeResponse:
    def __init__(
        self,
        payload: dict,
        url: str = (
            "https://example.com/jobs"
        ),
    ):
        self._payload = payload
        self.url = url
        self.status_code = 200

    def json(self):
        return self._payload

    def raise_for_status(self):
        return None


def _workday_posting(
    number: int,
) -> dict:
    return {
        "title":
            f"Software Engineer {number}",
        "externalPath":
            f"/job/Test/Engineer_R{number}",
        "locationsText":
            "Mumbai, India",
    }


def test_workday_parallel_pagination_fetches_all_pages():
    company = _company(
        ProviderType.WORKDAY,
        tenant="test",
        board="Careers",
        cluster="wd1",
    )

    def fake_post(
        url,
        *,
        json,
        headers,
        timeout,
    ):
        offset = json["offset"]

        if offset == 0:
            payload = {
                "total": 45,
                "jobPostings": [
                    _workday_posting(i)
                    for i in range(
                        0,
                        20,
                    )
                ],
            }

        elif offset == 20:
            payload = {
                "total": 0,
                "jobPostings": [
                    _workday_posting(i)
                    for i in range(
                        20,
                        40,
                    )
                ],
            }

        elif offset == 40:
            payload = {
                "total": 0,
                "jobPostings": [
                    _workday_posting(i)
                    for i in range(
                        40,
                        45,
                    )
                ],
            }

        else:
            raise AssertionError(
                f"unexpected offset {offset}"
            )

        return _FakeResponse(
            payload,
            url,
        )

    with patch(
        "src.providers.workday.requests.post",
        side_effect=fake_post,
    ) as mock_post:
        raw = WorkdayAdapter()._fetch_raw(
            company
        )

    postings = raw[
        "jobPostings"
    ]

    assert len(postings) == 45

    assert [
        item["externalPath"]
        for item in postings
    ] == [
        (
            f"/job/Test/"
            f"Engineer_R{i}"
        )
        for i in range(45)
    ]

    offsets = sorted(
        call.kwargs["json"]["offset"]
        for call in mock_post.call_args_list
    )

    assert offsets == [
        0,
        20,
        40,
    ]


def test_workday_parallel_pagination_deduplicates_jobs():
    company = _company(
        ProviderType.WORKDAY,
        tenant="test",
        board="Careers",
        cluster="wd1",
    )

    duplicate = (
        _workday_posting(19)
    )

    def fake_post(
        url,
        *,
        json,
        headers,
        timeout,
    ):
        offset = json["offset"]

        if offset == 0:
            return _FakeResponse(
                {
                    "total": 21,
                    "jobPostings": [
                        _workday_posting(i)
                        for i in range(20)
                    ],
                },
                url,
            )

        return _FakeResponse(
            {
                "total": 0,
                "jobPostings": [
                    duplicate,
                    _workday_posting(20),
                ],
            },
            url,
        )

    with patch(
        "src.providers.workday.requests.post",
        side_effect=fake_post,
    ):
        raw = WorkdayAdapter()._fetch_raw(
            company
        )

    paths = [
        item["externalPath"]
        for item in raw[
            "jobPostings"
        ]
    ]

    assert len(paths) == 21
    assert len(set(paths)) == 21


def test_workday_missing_total_uses_sequential_fallback():
    company = _company(
        ProviderType.WORKDAY,
        tenant="test",
        board="Careers",
        cluster="wd1",
    )

    def fake_post(
        url,
        *,
        json,
        headers,
        timeout,
    ):
        offset = json["offset"]

        if offset == 0:
            return _FakeResponse(
                {
                    "jobPostings": [
                        _workday_posting(i)
                        for i in range(20)
                    ],
                },
                url,
            )

        if offset == 20:
            return _FakeResponse(
                {
                    "jobPostings": [
                        _workday_posting(20)
                    ],
                },
                url,
            )

        if offset == 21:
            return _FakeResponse(
                {
                    "jobPostings": [],
                },
                url,
            )

        raise AssertionError(
            f"unexpected offset {offset}"
        )

    with patch(
        "src.providers.workday.requests.post",
        side_effect=fake_post,
    ) as mock_post:
        raw = WorkdayAdapter()._fetch_raw(
            company
        )

    assert len(
        raw["jobPostings"]
    ) == 21

    assert [
        call.kwargs["json"]["offset"]
        for call in mock_post.call_args_list
    ] == [
        0,
        20,
        21,
    ]


def test_workday_empty_first_page_with_zero_total_is_valid():
    company = _company(
        ProviderType.WORKDAY,
        tenant="test",
        board="Careers",
        cluster="wd1",
    )
    adapter = WorkdayAdapter(
        WorkdayRequestPolicy(pacing_seconds=0)
    )

    with patch.object(
        adapter,
        "_request_page",
        return_value={"jobPostings": [], "total": 0},
    ):
        raw = adapter._fetch_raw(company)

    assert raw["jobPostings"] == []


@pytest.mark.parametrize(
    "total",
    [None, True, False, -1, "1", 1.0],
)
def test_workday_rejects_invalid_authoritative_totals(total):
    company = _company(
        ProviderType.WORKDAY,
        tenant="test",
        board="Careers",
        cluster="wd1",
    )
    adapter = WorkdayAdapter(
        WorkdayRequestPolicy(pacing_seconds=0)
    )

    with patch.object(
        adapter,
        "_request_page",
        return_value={"jobPostings": [], "total": total},
    ):
        with pytest.raises(ValueError, match="category=invalid_total"):
            adapter._fetch_raw(company)


def test_workday_empty_page_without_total_is_not_assumed_empty_inventory():
    company = _company(
        ProviderType.WORKDAY,
        tenant="test",
        board="Careers",
        cluster="wd1",
    )
    adapter = WorkdayAdapter(
        WorkdayRequestPolicy(pacing_seconds=0)
    )

    with patch.object(
        adapter,
        "_request_page",
        return_value={"jobPostings": []},
    ):
        with pytest.raises(
            ValueError,
            match="category=missing_total_for_empty_inventory",
        ):
            adapter._fetch_raw(company)


def test_workday_positive_total_with_empty_first_page_is_contradictory():
    company = _company(
        ProviderType.WORKDAY,
        tenant="test",
        board="Careers",
        cluster="wd1",
    )
    adapter = WorkdayAdapter(
        WorkdayRequestPolicy(pacing_seconds=0)
    )

    with patch.object(
        adapter,
        "_request_page",
        return_value={"jobPostings": [], "total": 2},
    ):
        with pytest.raises(
            ValueError,
            match="category=empty_page_with_positive_total",
        ):
            adapter._fetch_raw(company)


def test_workday_does_not_truncate_first_page_when_total_is_smaller():
    company = _company(
        ProviderType.WORKDAY,
        tenant="test",
        board="Careers",
        cluster="wd1",
    )
    adapter = WorkdayAdapter(
        WorkdayRequestPolicy(pacing_seconds=0)
    )

    with patch.object(
        adapter,
        "_request_page",
        return_value={
            "jobPostings": [
                _workday_posting(1),
                _workday_posting(2),
            ],
            "total": 1,
        },
    ):
        with pytest.raises(
            ValueError,
            match="category=total_smaller_than_first_page",
        ):
            adapter._fetch_raw(company)


def test_workday_rejects_underfilled_first_page_with_remaining_total():
    company = _company(
        ProviderType.WORKDAY,
        tenant="test",
        board="Careers",
        cluster="wd1",
    )
    adapter = WorkdayAdapter(
        WorkdayRequestPolicy(pacing_seconds=0)
    )

    with patch.object(
        adapter,
        "_request_page",
        return_value={
            "jobPostings": [_workday_posting(1)],
            "total": 21,
        },
    ):
        with pytest.raises(
            ValueError,
            match="category=short_first_page",
        ):
            adapter._fetch_raw(company)


def test_workday_rejects_empty_later_page_before_authoritative_total():
    company = _company(
        ProviderType.WORKDAY,
        tenant="test",
        board="Careers",
        cluster="wd1",
    )
    adapter = WorkdayAdapter(
        WorkdayRequestPolicy(pacing_seconds=0)
    )

    def fake_page(*, offset, **_kwargs):
        if offset == 0:
            return {
                "jobPostings": [
                    _workday_posting(index)
                    for index in range(20)
                ],
                "total": 45,
            }
        return {"jobPostings": [], "total": 45}

    with patch.object(adapter, "_request_page", side_effect=fake_page):
        with pytest.raises(
            ValueError,
            match=r"category=unexpected_empty_page.*offset=",
        ):
            adapter._fetch_raw(company)


def test_workday_rejects_short_later_page_before_authoritative_total():
    company = _company(
        ProviderType.WORKDAY,
        tenant="test",
        board="Careers",
        cluster="wd1",
    )
    adapter = WorkdayAdapter(
        WorkdayRequestPolicy(pacing_seconds=0)
    )

    def fake_page(*, offset, **_kwargs):
        if offset == 0:
            return {
                "jobPostings": [
                    _workday_posting(index)
                    for index in range(20)
                ],
                "total": 45,
            }
        if offset == 20:
            return {"jobPostings": [_workday_posting(20)]}
        return {
            "jobPostings": [
                _workday_posting(index)
                for index in range(40, 45)
            ]
        }

    with patch.object(adapter, "_request_page", side_effect=fake_page):
        with pytest.raises(ValueError, match="category=short_page"):
            adapter._fetch_raw(company)


def test_workday_sequential_fallback_rejects_repeated_pages():
    company = _company(
        ProviderType.WORKDAY,
        tenant="test",
        board="Careers",
        cluster="wd1",
    )
    adapter = WorkdayAdapter(
        WorkdayRequestPolicy(pacing_seconds=0)
    )
    first_page = [
        _workday_posting(index)
        for index in range(20)
    ]

    def fake_page(*, offset, **_kwargs):
        if offset == 0:
            return {"jobPostings": first_page}
        return {"jobPostings": first_page}

    with patch.object(adapter, "_request_page", side_effect=fake_page):
        with pytest.raises(
            ValueError,
            match="category=repeated_page",
        ):
            adapter._fetch_raw(company)


def test_workday_sequential_fallback_keeps_progress_with_duplicates():
    company = _company(
        ProviderType.WORKDAY,
        tenant="test",
        board="Careers",
        cluster="wd1",
    )
    adapter = WorkdayAdapter(
        WorkdayRequestPolicy(pacing_seconds=0)
    )
    first_page = [
        _workday_posting(index)
        for index in range(20)
    ]

    def fake_page(*, offset, **_kwargs):
        if offset == 0:
            return {"jobPostings": first_page}
        if offset == 20:
            return {
                "jobPostings": [
                    first_page[-1],
                    _workday_posting(20),
                ]
            }
        return {"jobPostings": []}

    with patch.object(adapter, "_request_page", side_effect=fake_page) as request:
        raw = adapter._fetch_raw(company)

    assert len(raw["jobPostings"]) == 21
    assert [
        call.kwargs["offset"]
        for call in request.call_args_list
    ] == [0, 20, 22]


def test_smartrecruiters_parses_job():
    company = _company(
        ProviderType.SMARTRECRUITERS,
        company_identifier="Canva",
    )

    raw = {
        "content": [
            {
                "id": "6000000001224319",
                "name": "Backend Engineer",
                "location": {
                    "city": "Bengaluru",
                    "region": "Karnataka",
                    "country": "India",
                },
                "department": {
                    "label": "Engineering",
                },
                "releasedDate": "2026-12-17T05:50:10.008Z",
            }
        ]
    }

    jobs = SmartRecruitersAdapter().parse(
        raw,
        company,
    )

    assert len(jobs) == 1

    job = jobs[0]

    assert job.id == "6000000001224319"
    assert job.title == "Backend Engineer"
    assert job.location == "Bengaluru, Karnataka, India"
    assert job.department == "Engineering"
    assert job.posted_at is not None
    assert job.posted_at == datetime(
        2026,
        12,
        17,
        5,
        50,
        10,
        8_000,
        tzinfo=timezone.utc,
    )
    assert str(job.url) == (
        "https://jobs.smartrecruiters.com/"
        "Canva/6000000001224319"
    )

def test_smartrecruiters_unknown_location():
    company = _company(
        ProviderType.SMARTRECRUITERS,
        company_identifier="Canva",
    )

    raw = {
        "content": [
            {
                "id": "123",
                "name": "Software Engineer",
                "location": {},
            }
        ]
    }

    job = SmartRecruitersAdapter().parse(
        raw,
        company,
    )[0]

    assert job.location == "Unknown"


@patch("src.providers.smartrecruiters.requests.get")
def test_smartrecruiters_continues_after_short_page_until_total(mock_get):
    first = mock_get.return_value
    first.status_code = 200
    first.json.return_value = {"content": [{"id": "1"}] * 40, "totalFound": 120}
    second = Mock(status_code=200)
    second.json.return_value = {"content": [{"id": "2"}] * 40, "totalFound": 120}
    third = Mock(status_code=200)
    third.json.return_value = {"content": [{"id": "3"}] * 40, "totalFound": 120}
    mock_get.side_effect = [first, second, third]

    raw = SmartRecruitersAdapter()._fetch_raw(
        _company(ProviderType.SMARTRECRUITERS, company_identifier="Canva")
    )

    assert len(raw["content"]) == 120
    assert [call.kwargs["params"]["offset"] for call in mock_get.call_args_list] == [0, 40, 80]


@patch("src.providers.smartrecruiters.requests.get")
def test_smartrecruiters_empty_page_before_total_fails(mock_get):
    response = mock_get.return_value
    response.status_code = 200
    response.json.return_value = {"content": [], "totalFound": 10}

    with pytest.raises(RuntimeError, match="ended early"):
        SmartRecruitersAdapter()._fetch_raw(
            _company(ProviderType.SMARTRECRUITERS, company_identifier="Canva")
        )


def test_smartrecruiters_mumbai_java_role_matches_current_filters():
    company = _company(
        ProviderType.SMARTRECRUITERS,
        company_identifier="Sutherland",
    )
    raw = {
        "content": [
            {
                "id": "744000165750649",
                "name": "Java Developer",
                "location": {
                    "city": "Mumbai",
                    "region": "MH",
                    "country": "in",
                    "fullLocation": "Mumbai, MH, India",
                },
            }
        ]
    }

    job = SmartRecruitersAdapter().parse(raw, company)[0]

    assert job.company == "Test Co"
    assert job.location == "Mumbai, MH, in"
    assert str(job.url) == (
        "https://jobs.smartrecruiters.com/"
        "Sutherland/744000165750649"
    )
    assert JobFilter().should_include(job)


def test_oracle_parses_job():
    company = _company(
        ProviderType.ORACLE,
        host="jpmc.fa.oraclecloud.com",
        sites=[
            {
                "site_number": "CX_1001",
                "site_path": "CX_1001",
            }
        ],
    )

    raw = {
        "requisitions": [
            {
                "job": {
                    "Id": "210756184",
                    "Title": "Software Engineer II - Java",
                    "PrimaryLocation":
                        "Mumbai, Maharashtra, India",
                    "PrimaryLocationCountry": "IN",
                    "PostedDate":
                        "2026-08-18T12:00:00+00:00",
                    "Department": "Technology",
                },
                "site_path": "CX_1001",
                "public_url_prefix": None,
            }
        ]
    }

    jobs = OracleAdapter().parse(
        raw,
        company,
    )

    assert len(jobs) == 1

    job = jobs[0]

    assert job.id == "210756184"
    assert job.title == (
        "Software Engineer II - Java"
    )
    assert job.location == (
        "Mumbai, Maharashtra, India"
    )
    assert job.department == "Technology"
    assert job.posted_at is not None

    assert str(job.url) == (
        "https://jpmc.fa.oraclecloud.com/"
        "hcmUI/CandidateExperience/en/sites/"
        "CX_1001/job/210756184"
    )

def test_oracle_site_path_is_independent_of_site_number():
    company = _company(
        ProviderType.ORACLE,
        host="eeho.fa.us2.oraclecloud.com",
        sites=[
            {
                "site_number": "CX_1",
                "site_path": "jobsearch",
            }
        ],
    )

    raw = {
        "requisitions": [
            {
                "job": {
                    "Id": "331738",
                    "Title": "Software Engineer",
                    "PrimaryLocation":
                        "Bengaluru, Karnataka, India",
                },
                "site_path": "jobsearch",
                "public_url_prefix": None,
            }
        ]
    }

    job = OracleAdapter().parse(
        raw,
        company,
    )[0]

    assert str(job.url) == (
        "https://eeho.fa.us2.oraclecloud.com/"
        "hcmUI/CandidateExperience/en/sites/"
        "jobsearch/job/331738"
    )

def test_oracle_supports_custom_public_url_prefix():
    company = _company(
        ProviderType.ORACLE,
        host="careers.americanexpress.com",
        sites=[
            {
                "site_number": "CX_1",
                "site_path": "CX_1",
                "public_url_prefix": (
                    "https://careers.americanexpress.com/"
                    "en/sites/CX_1/job/"
                ),
            }
        ],
    )

    raw = {
        "requisitions": [
            {
                "job": {
                    "Id": "26010639",
                    "Title": "Software Engineer III",
                    "PrimaryLocation":
                        "Bengaluru, Karnataka, India",
                },
                "site_path": "CX_1",
                "public_url_prefix": (
                    "https://careers.americanexpress.com/"
                    "en/sites/CX_1/job/"
                ),
            }
        ]
    }

    job = OracleAdapter().parse(
        raw,
        company,
    )[0]

    assert str(job.url) == (
        "https://careers.americanexpress.com/"
        "en/sites/CX_1/job/26010639"
    )

def test_higher_parses_goldman_job():
    company = _company(
        ProviderType.HIGHER,
        graphql_url=(
            "https://api-higher.gs.com/"
            "gateway/api/v1/graphql"
        ),
        public_base_url="https://higher.gs.com",
    )

    raw = {
        "items": [
            {
                "roleId": "175255_GS_MID_CAREER",
                "corporateTitle": "Associate",
                "jobTitle": (
                    "Corporate Treasury - Liquidity "
                    "Management - Associate - Bengaluru"
                ),
                "jobFunction": "Liquidity Execution",
                "locations": [
                    {
                        "primary": True,
                        "state": "Karnataka",
                        "country": "India",
                        "city": "Bengaluru",
                    }
                ],
                "status": "POSTED",
                "division": "Corporate Treasury",
                "descriptionHtml": "<p>Build Java and React applications.</p>",
                "skills": [],
                "externalSource": {
                    "sourceId": "175255",
                },
            }
        ],
        "total": 1,
    }

    jobs = HigherAdapter().parse(
        raw,
        company,
    )

    assert len(jobs) == 1

    job = jobs[0]

    assert job.id == "175255_GS_MID_CAREER"
    assert job.location == (
        "Bengaluru, Karnataka, India"
    )
    assert job.department == "Corporate Treasury"
    assert job.description == "<p>Build Java and React applications.</p>"

    assert str(job.url) == (
        "https://higher.gs.com/roles/175255"
    )

def test_higher_uses_external_source_for_public_url():
    company = _company(
        ProviderType.HIGHER,
        graphql_url="https://api-higher.gs.com/graphql",
        public_base_url="https://higher.gs.com",
    )

    raw = {
        "items": [
            {
                "roleId": "168761_GS_MID_CAREER",
                "jobTitle": "Data Engineering",
                "locations": [],
                "externalSource": {
                    "sourceId": "168761",
                },
            }
        ]
    }

    job = HigherAdapter().parse(
        raw,
        company,
    )[0]

    assert job.id == "168761_GS_MID_CAREER"

    assert str(job.url) == (
        "https://higher.gs.com/roles/168761"
    )


@patch("src.providers.higher.requests.post")
def test_higher_continues_after_short_page_until_total(mock_post):
    company = _company(
        ProviderType.HIGHER,
        graphql_url="https://api-higher.gs.com/graphql",
        public_base_url="https://higher.gs.com",
    )
    make_response = lambda items: Mock(
        status_code=200,
        json=Mock(return_value={"data": {"roleSearch": {
            "totalCount": 30, "items": items,
        }}}),
    )
    mock_post.side_effect = [
        make_response([{"roleId": str(i)} for i in range(10)]),
        make_response([{"roleId": str(i)} for i in range(10, 15)]),
        make_response([{"roleId": str(i)} for i in range(15, 30)]),
    ]

    raw = HigherAdapter()._fetch_raw(company)

    assert len(raw["items"]) == 30
    assert [call.kwargs["json"]["variables"]["searchQueryInput"]["page"]["pageNumber"]
            for call in mock_post.call_args_list] == [0, 1, 2]


@patch("src.providers.higher.requests.post")
def test_higher_empty_page_before_total_fails(mock_post):
    company = _company(
        ProviderType.HIGHER,
        graphql_url="https://api-higher.gs.com/graphql",
        public_base_url="https://higher.gs.com",
    )
    mock_post.return_value = Mock(
        status_code=200,
        json=Mock(return_value={"data": {"roleSearch": {
            "totalCount": 1, "items": [],
        }}}),
    )

    with pytest.raises(RuntimeError, match="ended early"):
        HigherAdapter()._fetch_raw(company)
