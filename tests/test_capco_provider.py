from unittest.mock import Mock, patch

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
