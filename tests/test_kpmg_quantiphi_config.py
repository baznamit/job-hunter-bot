import json
from unittest.mock import patch

import requests

from models.company import CompanyCategory
from research.loader import load_registry
from src.providers.oracle import OracleAdapter
from src.providers.workday import WorkdayAdapter


def _response(url, payload):
    response = requests.Response()
    response.status_code = 200
    response.url = url
    response.headers = {"Content-Type": "application/json"}
    response._content = json.dumps(payload).encode("utf-8")
    response.encoding = "utf-8"
    return response


def _companies_by_id():
    return {
        company.id: company
        for company in load_registry().companies
    }


def test_kpmg_and_quantiphi_registry_configurations():
    companies = _companies_by_id()
    kpmg = companies["kpmg_india"]
    quantiphi = companies["quantiphi"]

    assert kpmg.category is CompanyCategory.CONSULTING
    assert kpmg.provider.type.value == "oracle"
    assert kpmg.provider.status.value == "tested"
    assert kpmg.provider.config.host == "ejgk.fa.em2.oraclecloud.com"
    assert [
        (site.site_number, site.site_path)
        for site in kpmg.provider.config.sites
    ] == [("CX_3", "CX_3"), ("CX_3001", "CX_3001")]

    assert quantiphi.category is CompanyCategory.AI
    assert quantiphi.provider.type.value == "workday"
    assert quantiphi.provider.status.value == "tested"
    assert quantiphi.provider.config.tenant == "quantiphi"
    assert quantiphi.provider.config.cluster == "wd1"
    assert quantiphi.provider.config.board == "Careers_at_Quantiphi"


@patch("src.providers.workday.requests.post")
def test_quantiphi_workday_configuration_validates(mock_post):
    companies = _companies_by_id()
    quantiphi = companies["quantiphi"]
    endpoint = (
        "https://quantiphi.wd1.myworkdayjobs.com/"
        "wday/cxs/quantiphi/Careers_at_Quantiphi/jobs"
    )
    mock_post.return_value = _response(
        endpoint,
        {
            "total": 1,
            "jobPostings": [
                {
                    "title": "Software Engineer",
                    "externalPath": "/job/IN-KA-Bengaluru/Software-Engineer_JR1",
                }
            ],
        },
    )

    assert WorkdayAdapter().validate(quantiphi)

    assert mock_post.call_args.args[0] == endpoint
    assert mock_post.call_args.kwargs["json"] == {
        "appliedFacets": {},
        "limit": 1,
        "offset": 0,
        "searchText": "",
    }


@patch("src.providers.oracle.requests.get")
def test_kpmg_oracle_sites_fetch_and_deduplicate_requisitions(mock_get):
    companies = _companies_by_id()
    kpmg = companies["kpmg_india"]
    endpoint = (
        "https://ejgk.fa.em2.oraclecloud.com/"
        "hcmRestApi/resources/latest/recruitingCEJobRequisitions"
    )
    mock_get.side_effect = [
        _response(
            endpoint,
            {
                "items": [
                    {
                        "TotalJobsCount": 2,
                        "requisitionList": [
                            {
                                "Id": "100",
                                "Title": "KGS Engineer",
                                "PrimaryLocation": "Bengaluru, India",
                            },
                            {
                                "Id": "200",
                                "Title": "Shared KGS Role",
                                "PrimaryLocation": "Mumbai, India",
                            },
                        ],
                    }
                ]
            },
        ),
        _response(
            endpoint,
            {
                "items": [
                    {
                        "TotalJobsCount": 2,
                        "requisitionList": [
                            {
                                "Id": "200",
                                "Title": "Shared KDN Role",
                                "PrimaryLocation": "Mumbai, India",
                            },
                            {
                                "Id": "300",
                                "Title": "KDN Engineer",
                                "PrimaryLocation": "Bengaluru, India",
                            },
                        ],
                    }
                ]
            },
        ),
    ]

    jobs = OracleAdapter().fetch_jobs(kpmg)

    assert [job.id for job in jobs] == ["100", "200", "300"]
    assert jobs[1].title == "Shared KGS Role"
    assert str(jobs[0].url).endswith("/sites/CX_3/job/100")
    assert str(jobs[2].url).endswith("/sites/CX_3001/job/300")
    assert [
        call.kwargs["params"]["finder"]
        for call in mock_get.call_args_list
    ] == [
        "findReqs;siteNumber=CX_3,limit=200,offset=0",
        "findReqs;siteNumber=CX_3001,limit=200,offset=0",
    ]
