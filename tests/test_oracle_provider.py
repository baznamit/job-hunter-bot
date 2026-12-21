from unittest.mock import Mock, patch

import pytest

from models.company import (
    Company,
    CompanyCategory,
    Provider,
    ProviderConfig,
    ProviderStatus,
    ProviderType,
)
from src.providers.oracle import OracleAdapter


def _company() -> Company:
    return Company(
        id="test-oracle",
        name="Test Oracle Co",
        category=CompanyCategory.BANKING,
        priority=1,
        career_page="https://example.com/careers",
        provider=Provider(
            type=ProviderType.ORACLE,
            status=ProviderStatus.PARTIAL,
            config=ProviderConfig(
                host="example.fa.oraclecloud.com",
                sites=[
                    {
                        "site_number": "CX_1",
                        "site_path": "careers",
                    }
                ],
            ),
        ),
    )


def _response(
    jobs,
    total,
):
    response = Mock()
    response.status_code = 200
    response.url = (
        "https://example.fa.oraclecloud.com/"
        "hcmRestApi/resources/latest/"
        "recruitingCEJobRequisitions"
    )
    response.raise_for_status.return_value = None
    response.json.return_value = {
        "items": [
            {
                "TotalJobsCount": total,
                "requisitionList": jobs,
            }
        ]
    }
    return response


@patch("src.providers.oracle.requests.get")
def test_oracle_paginates_using_finder_offset(
    mock_get,
):
    first_page = [
        {
            "Id": str(i),
            "Title": f"Job {i}",
            "PrimaryLocation": "Bengaluru",
        }
        for i in range(200)
    ]

    second_page = [
        {
            "Id": str(i),
            "Title": f"Job {i}",
            "PrimaryLocation": "Bengaluru",
        }
        for i in range(200, 250)
    ]

    mock_get.side_effect = [
        _response(first_page, 250),
        _response(second_page, 250),
    ]

    jobs = OracleAdapter().fetch_jobs(
        _company()
    )

    assert len(jobs) == 250
    assert mock_get.call_count == 2

    first_finder = (
        mock_get.call_args_list[0]
        .kwargs["params"]["finder"]
    )

    second_finder = (
        mock_get.call_args_list[1]
        .kwargs["params"]["finder"]
    )

    assert "limit=200" in first_finder
    assert "offset=0" in first_finder

    assert "limit=200" in second_finder
    assert "offset=200" in second_finder


@patch("src.providers.oracle.requests.get")
def test_oracle_detects_repeated_page(
    mock_get,
):
    page = [
        {
            "Id": str(i),
            "Title": f"Job {i}",
            "PrimaryLocation": "Bengaluru",
        }
        for i in range(200)
    ]

    mock_get.side_effect = [
        _response(page, 400),
        _response(page, 400),
    ]

    with pytest.raises(
        RuntimeError,
        match="pagination stalled",
    ):
        OracleAdapter().fetch_jobs(
            _company()
        )


@patch("src.providers.oracle.requests.get")
def test_oracle_validate_uses_single_record(
    mock_get,
):
    mock_get.return_value = _response(
        [
            {
                "Id": "123",
                "Title": "Software Engineer",
            }
        ],
        100,
    )

    assert OracleAdapter().validate(
        _company()
    )

    finder = (
        mock_get.call_args
        .kwargs["params"]["finder"]
    )

    assert "limit=1" in finder
    assert "offset=0" in finder

@patch("src.providers.oracle.requests.get")
def test_oracle_stops_at_total_even_with_duplicate_ids(
    mock_get,
):
    first_page = [
        {
            "Id": str(i),
            "Title": f"Job {i}",
            "PrimaryLocation": "Bengaluru",
        }
        for i in range(200)
    ]

    # One duplicate from page 1, plus 49 new jobs.
    second_page = [
        {
            "Id": "199",
            "Title": "Job 199",
            "PrimaryLocation": "Bengaluru",
        }
    ] + [
        {
            "Id": str(i),
            "Title": f"Job {i}",
            "PrimaryLocation": "Bengaluru",
        }
        for i in range(200, 249)
    ]

    mock_get.side_effect = [
        _response(first_page, 250),
        _response(second_page, 250),
    ]

    jobs = OracleAdapter().fetch_jobs(
        _company()
    )

    # Oracle reported 250 positions, but one requisition was duplicated.
    assert len(jobs) == 249

    # Most importantly, don't request a third page trying to make the
    # unique-ID count reach TotalJobsCount.
    assert mock_get.call_count == 2

def test_oracle_listing_url_uses_api_host_when_configured():
    company = _company()

    company.provider.config.host = (
        "careers.americanexpress.com"
    )

    company.provider.config.api_host = (
        "egug.fa.us2.oraclecloud.com"
    )

    url = OracleAdapter()._listing_url(
        company
    )

    assert url == (
        "https://egug.fa.us2.oraclecloud.com/"
        "hcmRestApi/resources/latest/"
        "recruitingCEJobRequisitions"
    )

def test_oracle_listing_url_falls_back_to_public_host():
    company = _company()

    company.provider.config.host = (
        "jpmc.fa.oraclecloud.com"
    )

    company.provider.config.api_host = None

    url = OracleAdapter()._listing_url(
        company
    )

    assert url == (
        "https://jpmc.fa.oraclecloud.com/"
        "hcmRestApi/resources/latest/"
        "recruitingCEJobRequisitions"
    )


@patch("src.providers.oracle.requests.get")
def test_oracle_detail_request_uses_candidate_experience_details_finder(mock_get):
    response = Mock()
    response.status_code = 200
    response.json.return_value = {"items": [{
        "Id": "210817306",
        "ExternalDescriptionStr": "Build Java services and APIs.",
    }]}
    mock_get.return_value = response
    company = _company()
    company.provider.config.sites[0].site_path = "careers"

    description = OracleAdapter()._request_job_detail(
        company, company.provider.config.sites[0], "210817306"
    )

    assert description == ("Build Java services and APIs.", False)
    assert mock_get.call_args.kwargs["params"]["finder"] == (
        'ById;Id="210817306",siteNumber=CX_1'
    )


def test_oracle_parse_keeps_listing_description_fields():
    company = _company()
    job = OracleAdapter().parse({"requisitions": [{
        "job": {
            "Id": "210817306",
            "Title": "Software Engineer II - Java",
            "PrimaryLocation": "Mumbai, Maharashtra, India",
            "ShortDescriptionStr": "Java engineering role.",
            "ExternalResponsibilitiesStr": "Build Java services.",
        },
        "site_path": "careers",
    }]}, company)[0]

    assert job.description == "Java engineering role.\n\nBuild Java services."
    assert job.description_incomplete


@patch.object(OracleAdapter, "_request_job_detail")
def test_oracle_enriches_unnotified_jobs_and_preserves_inventory_order(mock_detail):
    from models import Job

    company = _company()
    company.provider.config.sites[0].site_path = "careers"
    first = Job(
        id="210817306", title="Software Engineer II - Java",
        company=company.name, location="Mumbai, India",
        url="https://example.fa.oraclecloud.com/hcmUI/CandidateExperience/en/sites/careers/job/210817306",
    )
    second = Job(
        id="210805440", title="Software Engineer III",
        company=company.name, location="Mumbai, India",
        url="https://example.fa.oraclecloud.com/hcmUI/CandidateExperience/en/sites/careers/job/210805440",
    )
    mock_detail.side_effect = lambda company, site, job_id: (
        ("Java and React services.", False)
        if job_id == first.id else (None, True)
    )

    result = OracleAdapter().enrich_jobs([first, second], company)

    assert [job.id for job in result] == [first.id, second.id]
    assert result[0].description == "Java and React services."
    assert not result[0].description_incomplete
    assert result[1].description is None
    assert mock_detail.call_count == 2


@patch("src.providers.oracle.requests.get")
def test_oracle_detail_short_description_is_incomplete(mock_get):
    response = Mock(status_code=200)
    response.json.return_value = {"items": [{
        "Id": "210817306", "ShortDescriptionStr": "Engineering opportunity.",
    }]}
    mock_get.return_value = response
    company = _company()

    assert OracleAdapter()._request_job_detail(
        company, company.provider.config.sites[0], "210817306"
    ) == ("Engineering opportunity.", True)
