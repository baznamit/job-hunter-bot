from types import SimpleNamespace
from unittest.mock import patch

import pytest

from models import Job
from models.company import ProviderType
from src.detail_queue import CompanyDetailQueue
from src.filters import JobFilter
from src.main import _ADAPTERS, _run_company
from src.providers.base import ProviderAdapter
from src.providers.darwinbox import DarwinboxAdapter
from src.providers.keka import KekaAdapter
from src.providers.ripplehire import RippleHireAdapter
from src.providers.workday import WorkdayAdapter
from src.providers.zoho_recruit import ZohoRecruitAdapter

_DESCRIPTION = "Build Java Spring Boot microservices. Requires 3 years of experience."


def _company(provider_type: ProviderType) -> SimpleNamespace:
    return SimpleNamespace(
        id="acme",
        name="Acme",
        provider=SimpleNamespace(type=provider_type, config=SimpleNamespace()),
    )


def _undescribed_job() -> Job:
    # Passes the title and location checks but needs a description to decide.
    return Job(
        id="1",
        title="Software Engineer",
        company="Acme",
        location="Mumbai, India",
        url="https://careers.example.com/jobs/1",
    )


def _run(adapter, provider_type, queue):
    return _run_company(
        _company(provider_type),
        adapter=adapter,
        job_filter=JobFilter(career_focus=True),
        recovery_store=None,
        recovery_settings={},
        detail_queue=queue,
    )


@pytest.mark.parametrize(
    "adapter_type",
    sorted({type(adapter) for adapter in _ADAPTERS.values()}, key=lambda t: t.__name__),
    ids=lambda t: t.__name__,
)
def test_every_adapter_declares_its_description_source(adapter_type):
    assert "description_fetch" in vars(adapter_type), (
        f"{adapter_type.__name__} must declare description_fetch explicitly"
    )
    assert adapter_type.description_fetch in {"page", "provider", "none"}
    if adapter_type.description_fetch == "provider":
        assert adapter_type.fetch_description is not ProviderAdapter.fetch_description


@pytest.mark.parametrize(
    ("adapter_type", "expected"),
    [
        (WorkdayAdapter, "provider"),
        (DarwinboxAdapter, "none"),
        (RippleHireAdapter, "none"),
        (ZohoRecruitAdapter, "none"),
        (KekaAdapter, "page"),
    ],
)
def test_description_sources_backed_by_production_evidence(adapter_type, expected):
    assert adapter_type.description_fetch == expected


@pytest.mark.parametrize(
    ("adapter", "provider_type"),
    [
        (RippleHireAdapter(), ProviderType.RIPPLEHIRE),
        (DarwinboxAdapter(), ProviderType.DARWINBOX),
    ],
)
def test_unavailable_source_makes_no_requests_and_persists_nothing(adapter, provider_type):
    queue = CompanyDetailQueue({}, now=1_000)
    job = _undescribed_job()

    with (
        patch("src.main._fetch_jobs_with_recovery", return_value=([job], None)),
        patch("src.career_focus._fetch_description") as page_fetch,
    ):
        result = _run(adapter, provider_type, queue)

    page_fetch.assert_not_called()
    assert queue.records == {}
    assert result.matching == []
    assert result.rejected_jobs == []
    assert result.unrejected_urls == {str(job.url)}


def test_page_source_uses_generic_posting_fetch():
    queue = CompanyDetailQueue({}, now=1_000)
    job = _undescribed_job()

    with (
        patch("src.main._fetch_jobs_with_recovery", return_value=([job], None)),
        patch("src.career_focus._fetch_description", return_value=_DESCRIPTION) as page_fetch,
    ):
        result = _run(KekaAdapter(), ProviderType.KEKA, queue)

    page_fetch.assert_called_once()
    assert [str(match.url) for match in result.matching] == [str(job.url)]
    assert len(queue.records) == 1


def test_provider_source_routes_to_adapter_hook():
    queue = CompanyDetailQueue({}, now=1_000)
    job = _undescribed_job()
    company = _company(ProviderType.WORKDAY)

    with (
        patch("src.main._fetch_jobs_with_recovery", return_value=([job], None)),
        patch("src.career_focus._fetch_description") as page_fetch,
        patch.object(
            WorkdayAdapter,
            "fetch_description",
            return_value=(_DESCRIPTION, 1, 0.0),
        ) as provider_fetch,
    ):
        result = _run_company(
            company,
            adapter=WorkdayAdapter(),
            job_filter=JobFilter(career_focus=True),
            recovery_store=None,
            recovery_settings={},
            detail_queue=queue,
        )

    page_fetch.assert_not_called()
    provider_fetch.assert_called_once()
    called_company, called_job, remaining = provider_fetch.call_args.args
    assert called_company is company
    assert called_job.url == job.url
    assert remaining > 0
    assert [str(match.url) for match in result.matching] == [str(job.url)]
