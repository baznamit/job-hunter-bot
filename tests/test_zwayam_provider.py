import json
from datetime import timezone
from unittest.mock import Mock, patch

import pytest
import requests

from models.company import Company
from research.loader import load_registry
from research.validator import _ADAPTERS as VALIDATOR_ADAPTERS
from research.validator import validate_registry
from src.career_focus import minimum_required_years, select_jobs
from src.filters import JobFilter
from src.main import _ADAPTERS
from src.providers.exceptions import (
    ProviderNotFoundError,
    ProviderTemporaryError,
)
from src.providers.zwayam import ZwayamAdapter

API = "https://public.zwayam.com/jobs/search"

CONFIG = {
    "base_url": "https://public.zwayam.com",
    "company_identifier": "15438",
    "domain": "career.crisil.com",
    "public_base_url": "https://career.crisil.com/crisil",
    "page_size": 10,
    "max_pages": 100,
}


def company(**overrides) -> Company:
    config = {**CONFIG, **overrides}
    config = {key: value for key, value in config.items() if value is not None}
    return Company.model_validate({
        "id": "crisil",
        "name": "CRISIL Limited",
        "category": "FinTech",
        "priority": 2,
        "enabled": False,
        "career_page": "https://career.crisil.com/crisil/",
        "provider": {"type": "zwayam", "status": "partial", "config": config},
    })


# Values below are taken from live CRISIL responses (2026-12-17).
FULL_STACK = {
    "id": 694188,
    "referenceNumber": "17356",
    "jobTitle": "Java Full Stack Developer - (Third Party Payroll)",
    "Requisition Title": "Fullstack Developer",
    "jobUrl": "fullstack-developer-mumbai-maharashtra-india-2025100713395072",
    "locationSeparatedbySlash": "Mumbai, Maharashtra, India",
    "minYearOfExperience": 2,
    "maxYrsOfExperience": "4",
    "skillsToEvaluateList": [
        "Core-java-", "-Spring-boot", "-Hibernate", "-Angular",
        "-Basic-knowledge-database",
    ],
    "Dept": "MI&A",
    "createdDate": 1796970742000,
    "workMode": None,
}
ASSOCIATE = {
    "id": 1224035,
    "referenceNumber": "22036",
    "jobTitle": "Associate Software developer",
    "Requisition Title": "Executive",
    "jobUrl": "executive-mumbai-maharashtra-india-2026121410450130",
    "locationSeparatedbySlash": "Mumbai, Maharashtra, India",
    "minYearOfExperience": 0,
    "maxYrsOfExperience": "1",
    "skillsToEvaluateList": ["Java", "Oracle"],
    "createdDate": 1796970742000,
}
SENIOR = {
    "id": 1203813,
    "referenceNumber": "21718",
    "jobTitle": "Senior Java Developer- Quant/Trading/Risk",
    "Requisition Title": "Senior Functional Developer",
    "jobUrl": "senior-functional-developer-pune-maharashtra-india-mumbai-maharashtra-india-gurugram-haryana-india-2026103021572730",
    "locationSeparatedbySlash": "Pune, Maharashtra, India / Mumbai, India / Gurugram, Haryana, India",
    "minYearOfExperience": 8,
    "maxYrsOfExperience": "20.0",
    "skillsToEvaluateList": ["Java", "Microservices", "Python"],
    "createdDate": 1796970742000,
}
LONDON = {
    "id": 957656,
    "referenceNumber": "20478",
    "jobTitle": "Senior Software Engineer – Risk Services (Java / Python)",
    "jobUrl": "senior-software-engineer-risk-services-java-python--london-uk-2026061917485334",
    "locationSeparatedbySlash": "London, UK",
    "minYearOfExperience": 9,
    "skillsToEvaluateList": ["Python", "Java"],
    "createdDate": 1796970742000,
}


def record(number, **overrides):
    source = {
        "id": 900000 + number,
        "referenceNumber": str(20000 + number),
        "jobTitle": f"Software Engineer {number}",
        "jobUrl": f"software-engineer-mumbai-maharashtra-india-{number}",
        "locationSeparatedbySlash": "Mumbai, Maharashtra, India",
        "minYearOfExperience": 3,
        "skillsToEvaluateList": ["Java"],
        "createdDate": 1796970742000,
    }
    source.update(overrides)
    return source


def response(sources, total, *, more, status=200, body=None):
    result = Mock()
    result.status_code = status
    result.url = API
    result.headers = {"Content-Type": "application/json"}
    result.json.return_value = body if body is not None else {
        "code": 200,
        "data": {
            "data": [{"_index": "es-g5-v1", "_source": source} for source in sources],
            "totalCount": total,
            "hasMoreData": more,
        },
    }
    result.raise_for_status = Mock()
    return result


def paged(sources, size=10, total=None):
    total = len(sources) if total is None else total
    chunks = [sources[i:i + size] for i in range(0, len(sources), size)] or [[]]
    return [
        response(chunk, total, more=index < len(chunks) - 1)
        for index, chunk in enumerate(chunks)
    ]


def adapter():
    return ZwayamAdapter(sleeper=Mock())


def run(responses, *, instance=None, **overrides):
    session = Mock()
    session.post.side_effect = responses
    instance = instance or adapter()
    with patch("src.providers.zwayam.requests.Session") as factory:
        factory.return_value.__enter__.return_value = session
        jobs = instance.fetch_jobs(company(**overrides))
    return jobs, session, instance


def fail(responses, error, match=None, **overrides):
    session = Mock()
    session.post.side_effect = responses
    instance = adapter()
    with patch("src.providers.zwayam.requests.Session") as factory:
        factory.return_value.__enter__.return_value = session
        with pytest.raises(error, match=match) as raised:
            instance.fetch_jobs(company(**overrides))
    return raised, session, instance


def test_parse_normalizes_live_record_shape():
    [job] = adapter().parse([FULL_STACK], company())

    assert job.id == "694188"
    # jobTitle is what the portal displays, not the internal requisition title.
    assert job.title == "Java Full Stack Developer - (Third Party Payroll)"
    assert job.company == "CRISIL Limited"
    assert job.location == "Mumbai, Maharashtra, India"
    assert str(job.url) == (
        "https://career.crisil.com/crisil/jobview/"
        "fullstack-developer-mumbai-maharashtra-india-2025100713395072?id=694188"
    )
    assert job.department == "MI&A"
    assert job.remote is False
    assert job.posted_at.tzinfo is timezone.utc
    assert job.posted_at.isoformat() == "2026-12-11T06:32:22+00:00"


def test_multi_location_separator_is_normalized_for_the_location_filter():
    [job] = adapter().parse(
        [record(1, locationSeparatedbySlash="Pune, India/Mumbai, India /Gurugram")],
        company(),
    )

    assert job.location == "Pune, India / Mumbai, India / Gurugram"
    assert JobFilter()._location_match(job.location)


def test_description_evidence_reports_minimum_experience_only():
    [job] = adapter().parse([FULL_STACK], company())

    assert "Skills: Core-java-, -Spring-boot, -Hibernate, -Angular" in job.description
    assert "Minimum experience: 2 years" in job.description
    assert job.description_incomplete
    # The range's upper bound (4) must not be mistaken for the requirement.
    assert minimum_required_years(job.title, job.description) == 2.0


def test_experience_zero_is_preserved_as_verified_evidence():
    [job] = adapter().parse([ASSOCIATE], company())

    assert minimum_required_years(job.title, job.description) == 0.0


def test_records_without_usable_data_are_skipped_visibly(capsys):
    jobs = adapter().parse(
        [
            record(1),
            record(2, jobTitle=""),
            record(3, jobUrl="../etc/passwd"),
            record(4, jobUrl=None),
            record(1),
            "not-a-record",
        ],
        company(),
    )

    assert [job.id for job in jobs] == ["900001"]
    assert "skipped_invalid_records=5" in capsys.readouterr().out


def test_missing_title_falls_back_to_other_title_fields():
    [job] = adapter().parse(
        [record(1, jobTitle=None, **{"Business Title": "Platform Engineer"})],
        company(),
    )

    assert job.title == "Platform Engineer"


def test_paginates_all_pages_with_paced_multipart_requests():
    sources = [record(number) for number in range(25)]

    jobs, session, instance = run(paged(sources))

    assert len(jobs) == 25
    assert session.post.call_count == 3

    offsets = []
    for call in session.post.call_args_list:
        assert call.args == (API,)
        files = call.kwargs["files"]
        criteria = json.loads(files["filterCri"][1])
        offsets.append(criteria["paginationStartNo"])
        assert criteria["anyOfTheseWords"] == ""
        assert files["domain"][1] == "career.crisil.com"
        assert files["companyId"][1] == "MTU0Mzg="
        assert files["filterCri"][0] is None
    assert offsets == [0, 10, 20]

    # One pacing delay between pages, none before the first request.
    assert instance._sleep.call_count == 2

    headers = session.headers.update.call_args.args[0]
    assert headers["Origin"] == "https://career.crisil.com"
    assert headers["Referer"] == "https://career.crisil.com/crisil/"
    # Akamai stalls script-like user agents, so the client must look like the
    # portal's own browser requests (verified live from GitHub Actions).
    assert headers["User-Agent"].startswith("Mozilla/5.0 (Windows NT")
    assert "JobHunterBot" not in headers["User-Agent"]
    assert headers["Sec-Fetch-Mode"] == "cors"


@pytest.mark.parametrize(
    "error, category",
    [
        (requests.ReadTimeout("stalled"), "timeout"),
        (requests.ConnectTimeout("slow"), "timeout"),
        (requests.ConnectionError("reset"), "connection_error"),
    ],
)
def test_network_stalls_are_temporary_not_stale(error, category):
    raised, session, _ = fail([error], ProviderTemporaryError)

    assert raised.value.category == category
    assert not isinstance(raised.value, ProviderNotFoundError)
    assert session.post.call_count == 1


def test_empty_inventory_returns_no_jobs():
    jobs, session, _ = run([response([], 0, more=False)])

    assert jobs == []
    assert session.post.call_count == 1


def test_access_challenge_is_temporary_not_a_stale_mapping():
    denied = response([], 0, more=False, status=403)

    raised, _, _ = fail([denied], ProviderTemporaryError)

    assert raised.value.category == "access_challenge"
    assert raised.value.status == 403
    assert not isinstance(raised.value, ProviderNotFoundError)


def test_not_found_is_classified_as_stale_mapping():
    missing = response([], 0, more=False, status=404)

    fail([missing], ProviderNotFoundError)


def test_rate_limit_is_temporary():
    limited = response([], 0, more=False, status=429)
    limited.headers = {"Retry-After": "7"}

    raised, _, _ = fail([limited], ProviderTemporaryError)

    assert raised.value.category == "rate_limit"
    assert raised.value.retry_after_seconds == 7.0


@pytest.mark.parametrize(
    "body",
    [
        [],
        {"code": 500, "data": {"data": [], "totalCount": 0, "hasMoreData": False}},
        {"code": 200, "data": {"data": None, "totalCount": 0, "hasMoreData": False}},
        {"code": 200, "data": {"data": [], "totalCount": "1", "hasMoreData": False}},
        {"code": 200, "data": {"data": [], "totalCount": True, "hasMoreData": False}},
        {"code": 200, "data": {"data": [], "totalCount": 0, "hasMoreData": "no"}},
    ],
)
def test_unexpected_response_shapes_fail_visibly(body):
    fail([response([], 0, more=False, body=body)], RuntimeError, "unexpected|invalid")


def test_non_json_response_fails_visibly():
    html = response([], 0, more=False)
    html.json.side_effect = ValueError("not json")

    fail([html], RuntimeError, "non-JSON")


def test_record_without_identifier_fails_visibly():
    broken = {"referenceNumber": None, "id": None, "jobTitle": "Engineer"}

    fail([response([broken], 1, more=False)], RuntimeError, "no identifier")


def test_oversized_page_fails_visibly():
    sources = [record(number) for number in range(11)]

    fail([response(sources, 11, more=False)], RuntimeError, "more records than the page size")


def test_inventory_drift_is_retried_once_and_recovers():
    sources = [record(number) for number in range(12)]
    # First crawl loses a record to a shifted offset; the retry is complete.
    first = [
        response(sources[:10], 12, more=True),
        response(sources[10:11], 12, more=False),
    ]
    second = paged(sources)

    jobs, session, instance = run(first + second)

    assert len(jobs) == 12
    assert session.post.call_count == 4
    assert instance._sleep.call_count >= 1


def test_repeated_record_across_pages_is_drift_then_fails_after_retry():
    sources = [record(number) for number in range(10)]
    repeated = [
        response(sources, 20, more=True),
        response(sources, 20, more=False),
    ]

    raised, session, _ = fail(repeated + repeated, RuntimeError, "repeated record")

    assert session.post.call_count == 4


def test_total_change_during_pagination_is_drift():
    sources = [record(number) for number in range(20)]
    shifting = [
        response(sources[:10], 20, more=True),
        response(sources[10:], 21, more=False),
    ]

    fail(shifting + shifting, RuntimeError, "total changed")


def test_persistent_count_mismatch_fails_instead_of_truncating():
    short = [response([record(1)], 5, more=False)]

    raised, session, _ = fail(short + short, RuntimeError, "inventory mismatch")

    assert session.post.call_count == 2


def test_page_limit_prevents_unbounded_pagination():
    sources = [record(number) for number in range(30)]

    fail(paged(sources), RuntimeError, "incomplete", max_pages=2)


def test_empty_page_before_completion_fails():
    sources = [record(number) for number in range(10)]
    stalled = [
        response(sources, 20, more=True),
        response([], 20, more=True),
    ]

    fail(stalled, RuntimeError, "empty page before inventory completion")


def test_validate_checks_only_the_first_page():
    session = Mock()
    session.post.return_value = response([record(1)], 598, more=True)

    with patch("src.providers.zwayam.requests.Session") as factory:
        factory.return_value.__enter__.return_value = session
        assert adapter().validate(company()) is True

    assert session.post.call_count == 1


@pytest.mark.parametrize(
    "override, message",
    [
        ({"domain": None}, "domain"),
        ({"company_identifier": None}, "company_identifier"),
        ({"public_base_url": None}, "public_base_url"),
        ({"base_url": None}, "base_url"),
        ({"company_identifier": "crisil"}, "numeric"),
        ({"base_url": "http://public.zwayam.com"}, "https"),
        ({"max_pages": 0}, "max_pages"),
    ],
)
def test_invalid_configuration_is_rejected_before_any_request(override, message):
    session = Mock()
    with patch("src.providers.zwayam.requests.Session") as factory:
        factory.return_value.__enter__.return_value = session
        with pytest.raises(ValueError, match=message):
            adapter().fetch_jobs(company(**override))

    session.post.assert_not_called()


def test_career_focus_uses_structured_evidence_without_http_requests():
    jobs = adapter().parse(
        [FULL_STACK, ASSOCIATE, SENIOR, LONDON], company()
    )

    with patch("src.career_focus.requests.get") as http:
        matching, direct, promoted, report = select_jobs(jobs, JobFilter(career_focus=True))

    http.assert_not_called()
    assert report.detail_requests == 0
    # Mumbai Java full stack (2+ years) ranks first; the Java backend
    # associate role (0+ years) qualifies at the secondary rank. The 8+ year
    # Senior role and the London role do not qualify.
    assert [job.id for job in matching] == ["694188", "1224035"]
    assert matching[0].minimum_years == 2.0
    assert matching[0].focus_rank == 0
    assert matching[1].minimum_years == 0.0
    assert matching[1].focus_rank == 1
    assert dict(report.outcomes) == {
        "included": 2,
        "over_5": 1,
    }


def test_crisil_registry_entry_is_enabled_and_fully_configured():
    registry = load_registry()
    validate_registry(registry)

    [entry] = [item for item in registry.companies if item.id == "crisil"]
    config = entry.provider.config

    assert entry.enabled is True
    assert entry.name == "CRISIL Limited"
    assert entry.provider.type.value == "zwayam"
    assert entry.provider.status.value == "verified"
    assert str(entry.career_page) == "https://career.crisil.com/crisil/"
    assert config.base_url == "https://public.zwayam.com"
    assert config.company_identifier == "15438"
    assert config.model_extra["domain"] == "career.crisil.com"
    assert config.public_base_url == "https://career.crisil.com/crisil"
    assert isinstance(_ADAPTERS[entry.provider.type], ZwayamAdapter)
    assert isinstance(VALIDATOR_ADAPTERS[entry.provider.type], ZwayamAdapter)


def test_registry_validation_rejects_incomplete_zwayam_config():
    registry = load_registry()
    [entry] = [item for item in registry.companies if item.id == "crisil"]
    entry.provider.config.__pydantic_extra__.pop("domain")

    with pytest.raises(ValueError, match="domain"):
        validate_registry(registry)
