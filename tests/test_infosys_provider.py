from unittest.mock import Mock, patch

import pytest

from models.company import Company
from src.providers.infosys import InfosysAdapter


def _company():
    return Company.model_validate({
        "id": "infosys",
        "name": "Infosys",
        "category": "Product",
        "priority": 2,
        "career_page": "https://career.infosys.com/jobs",
        "provider": {
            "type": "infosys",
            "status": "verified",
            "config": {
                "source_id": "1,21",
            },
        },
    })


def _sample(
    reference="INFSYS-EXTERNAL-255274",
    location="BANGALORE",
):
    return {
        "referenceCode": reference,
        "postingTitle": "Application Security",
        "location": location,
        "createdOn": "2026-10-14T11:08:54.685",
        "unit": "Global Delivery",
        "sourceId": 1,
    }


def test_parse_job():
    jobs = InfosysAdapter().parse(
        [_sample() | {"postingDescription": "  Build Python applications.  "}],
        _company(),
    )

    assert len(jobs) == 1
    assert jobs[0].id == "INFSYS-EXTERNAL-255274"
    assert jobs[0].title == "Application Security"
    assert jobs[0].location == "BANGALORE"
    assert jobs[0].department == "Global Delivery"
    assert jobs[0].description == "Build Python applications."
    assert not jobs[0].description_incomplete
    assert jobs[0].posted_at.year == 2026

    assert str(jobs[0].url) == (
        "https://career.infosys.com/jobdesc"
        "?jobReferenceCode=INFSYS-EXTERNAL-255274"
    )


def test_location_whitespace():
    jobs = InfosysAdapter().parse(
        [_sample(location="PUNE          ")],
        _company(),
    )

    assert jobs[0].location == "PUNE"


def test_structured_evidence_without_posting_description_is_incomplete():
    [job] = InfosysAdapter().parse([_sample() | {"skills": "COBOL"}], _company())
    assert job.description == "Skills\nCOBOL"
    assert job.description_incomplete


def test_navi_mumbai():
    jobs = InfosysAdapter().parse(
        [_sample(location="NAVI MUMBAI(MA)")],
        _company(),
    )

    assert jobs[0].location == "NAVI MUMBAI(MA)"


def test_duplicate_reference():
    item = _sample()

    jobs = InfosysAdapter().parse(
        [item, item],
        _company(),
    )

    assert len(jobs) == 1


def test_missing_reference_fails():
    item = _sample()
    item.pop("referenceCode")

    with pytest.raises(ValueError):
        InfosysAdapter().parse(
            [item],
            _company(),
        )


def test_invalid_api_base():
    with pytest.raises(ValueError):
        InfosysAdapter._validate_api_base(
            "https://example.com/api/"
        )


def test_valid_api_base():
    base = InfosysAdapter._validate_api_base(
        "https://intapgateway.infosysapps.com/"
        "careersci/search/intapjbsrch/"
    )

    assert base.endswith(
        "/careersci/search/intapjbsrch/"
    )


@patch("src.providers.infosys.requests.Session")
def test_configured_api_skips_environment(
    mock_session_class,
):
    company = _company()

    company.provider.config.api_url = (
        "https://intapgateway.infosysapps.com/"
        "careersci/search/intapjbsrch/"
    )

    response = Mock()
    response.status_code = 200
    response.headers = {
        "Content-Type": "application/json"
    }
    response.iter_content.return_value = [
        __import__("json").dumps(
            [_sample()]
        ).encode("utf-8")
    ]

    session = (
        mock_session_class.return_value
        .__enter__.return_value
    )

    session.get.return_value = response

    jobs = InfosysAdapter().fetch_jobs(company)

    assert len(jobs) == 1

    assert session.get.call_count == 1

    args, kwargs = session.get.call_args

    assert args[0] == (
        "https://intapgateway.infosysapps.com/"
        "careersci/search/intapjbsrch/"
        "getCareerSearchJobs"
    )

    assert kwargs["params"] == {
        "sourceId": "1,21",
        "searchText": "ALL",
    }


def test_reject_untrusted_configured_api():
    company = _company()

    company.provider.config.api_url = (
        "https://example.com/other-api/"
    )

    with pytest.raises(
        ValueError,
        match="unexpected JobsUnAuthUrl",
    ):
        InfosysAdapter().fetch_jobs(company)

def test_infosys_uses_listing_evidence_with_seen_filter(tmp_path):
    from src.career_focus import select_jobs
    from src.filters import JobFilter
    from src.store import SeenStore

    row = _sample(reference="INFSYS-EXTERNAL-253072") | {
        "postingTitle": "Specialist Programmer",
        "roleDesignation": "Specialist Programmer",
        "postingDescription": "",
        "rolesResponsibilities": "Build Java services and React applications.",
        "technicalRequirement": "Spring Boot and Angular",
        "minExperienceLevel": 5,
        "maxExperienceLevel": 8,
        "preferredSkills": "AWS",
        "educationalRequirement": "Bachelor's degree",
    }
    already = row | {"referenceCode": "INFSYS-EXTERNAL-123456"}
    jobs = InfosysAdapter().parse([already, {}, row], _company())
    store = SeenStore(tmp_path / "seen.json")
    store.mark_seen(jobs[:1])
    with patch("src.career_focus._fetch_description") as fetch:
        selected, _, _, _ = select_jobs(store.filter_new(jobs), JobFilter(career_focus=True))
    fetch.assert_not_called()
    assert [job.id for job in selected] == [row["referenceCode"]]
    assert selected[0].minimum_years == 5
    assert selected[0].source_metadata["preferredSkills"] == "AWS"
    assert selected[0].source_metadata["educationalRequirement"] == "Bachelor's degree"
    assert "Spring Boot" in selected[0].tech_tags


@pytest.mark.parametrize(("minimum", "prose", "expected"), [
    (4, "", "included"),
    (8, "Requires 8 years of experience.", "over_5"),
    (8, "Requires 4 years of experience.", "experience_conflict"),
])
def test_infosys_consultant_with_explicit_stack_and_structured_experience(minimum, prose, expected):
    from src.career_focus import select_jobs
    from src.filters import JobFilter

    row = _sample() | {
        "postingTitle": "AI/Python Consultant",
        "roleDesignation": "Consultant",
        "rolesResponsibilities": f"Develop Python applications. {prose}",
        "minExperienceLevel": minimum,
        "maxExperienceLevel": 15,
    }
    jobs = InfosysAdapter().parse([row], _company())
    selected, _, _, report = select_jobs(jobs, JobFilter(career_focus=True))
    assert report.outcomes[expected] == 1
    assert bool(selected) == (expected != "over_5")
