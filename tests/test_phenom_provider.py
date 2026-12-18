import json
from unittest.mock import Mock, patch

from models.company import Company, ProviderType
from research.loader import load_registry
from research.validator import _ADAPTERS as VALIDATOR_ADAPTERS
from src.filters import JobFilter
from src.main import _ADAPTERS
from src.providers.phenom import PhenomAdapter


def company(**config_overrides) -> Company:
    config = {
        "base_url": "https://careers.nttdata.com/global/en",
        "search_location": "India",
        "search_terms": ["java"],
        "page_size": 10,
        "max_pages": 20,
    }
    config.update(config_overrides)

    return Company.model_validate(
        {
            "id": "nttdata",
            "name": "NTT DATA",
            "category": "Consulting",
            "priority": 2,
            "career_page": "https://careers.nttdata.com/global/en",
            "provider": {
                "type": "phenom",
                "status": "implemented",
                "config": config,
            },
        }
    )


def record(
    job_id=2916,
    *,
    title="Java Full Stack Consultant",
    **overrides,
):
    result = {
        "jobId": job_id,
        "reqId": "372524",
        "title": title,
        "location": "India",
        "city": None,
        "state": None,
        "country": "India",
        "category": "Internal Information Technology",
        "type": "Permanent",
        "postedDate": "2026-12-11T06:30:32.000+0000",
        "descriptionTeaser": "Build Java applications.",
        "ml_skills": ["java", "spring boot"],
    }
    result.update(overrides)
    return result


def page_html(jobs, total=None):
    payload = {
        "eagerLoadRefineSearch": {
            "status": 200,
            "hits": len(jobs),
            "totalHits": len(jobs) if total is None else total,
            "data": {"jobs": jobs},
        }
    }

    return (
        "<script>var phApp = phApp || "
        f"{json.dumps(payload)}; phApp.experimentData = {{}};</script>"
    )


def test_parse_phenom_job():
    jobs = PhenomAdapter().parse([record()], company())

    assert len(jobs) == 1
    job = jobs[0]
    assert job.id == "2916"
    assert job.title == "Java Full Stack Consultant"
    assert job.location == "India"
    assert str(job.url) == (
        "https://careers.nttdata.com/global/en/job/"
        "2916/Java-Full-Stack-Consultant"
    )
    assert job.department == "Internal Information Technology"
    assert job.employment_type == "Permanent"
    assert job.description == "Build Java applications."
    assert job.tech_tags == ["java", "spring boot"]
    assert job.posted_at is not None
    assert JobFilter().should_include(job)


def test_fetch_page_sends_india_search_parameters():
    response = Mock(
        status_code=200,
        text=page_html([record()]),
        url="https://careers.nttdata.com/global/en/search-results",
        headers={},
    )

    with patch(
        "src.providers.phenom.requests.get",
        return_value=response,
    ) as get:
        jobs, total = PhenomAdapter()._fetch_page(
            company(),
            base_url="https://careers.nttdata.com/global/en",
            search_term="spring boot",
            search_location="India",
            offset=10,
        )

    assert total == 1
    assert [item["jobId"] for item in jobs] == [2916]
    assert get.call_args.kwargs["params"] == {
        "keywords": "spring boot",
        "location": "India",
        "from": 10,
        "s": 1,
    }


def test_fetch_raw_paginates_and_deduplicates_search_terms():
    first = record(2916)
    second = record(3456, title="Senior Java Python Developer")
    pages = {
        ("java", 0): ([first], 2),
        ("java", 1): ([second], 2),
        ("backend", 0): ([second], 1),
    }

    def fetch_page(
        _company,
        *,
        search_term,
        offset,
        **_kwargs,
    ):
        return pages[(search_term, offset)]

    with patch.object(
        PhenomAdapter,
        "_fetch_page",
        side_effect=fetch_page,
    ):
        raw = PhenomAdapter()._fetch_raw(
            company(search_terms=["java", "backend"])
        )

    assert [item["jobId"] for item in raw] == [2916, 3456]


def test_fetch_raw_rejects_page_after_phenom_drops_filters():
    first = record(2916)
    unrelated = record(
        9001,
        title="AI Sales Lead",
        country="Germany",
        location="Erfurt, Germany",
    )
    pages = {
        ("java", 0): ([first], 12),
        ("java", 1): ([unrelated], 2391),
    }

    def fetch_page(
        _company,
        *,
        search_term,
        offset,
        **_kwargs,
    ):
        return pages[(search_term, offset)]

    with patch.object(
        PhenomAdapter,
        "_fetch_page",
        side_effect=fetch_page,
    ):
        raw = PhenomAdapter()._fetch_raw(company())

    assert [item["jobId"] for item in raw] == [2916]


def test_parse_prefers_specific_city_and_skips_invalid_records():
    jobs = PhenomAdapter().parse(
        [
            record(
                2916,
                city="Bangalore",
                state="Karnataka",
            ),
            record(3456),
            {"jobId": "missing-title"},
        ],
        company(),
    )

    assert [job.location for job in jobs] == [
        "Bangalore, Karnataka, India",
        "India",
    ]


def test_nttdata_registry_uses_phenom_adapter():
    registry = load_registry()
    entry = next(
        item
        for item in registry.companies
        if item.id == "nttdata"
    )

    assert entry.enabled is True
    assert entry.provider.type == ProviderType.PHENOM
    assert entry.provider.status.value == "implemented"
    assert entry.provider.config.search_location == "India"
    assert isinstance(
        _ADAPTERS[entry.provider.type],
        PhenomAdapter,
    )
    assert isinstance(
        VALIDATOR_ADAPTERS[entry.provider.type],
        PhenomAdapter,
    )
