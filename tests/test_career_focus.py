import json
from unittest.mock import patch

import pytest

from models import Job
from src.career_focus import DETAIL_LIMIT, assess, select_jobs
from src.filters import JobFilter
from src.main import _job_lines, _sort_notification_jobs


def job(title="Software Development Engineer", description=None, index=0):
    return Job(
        id=str(index), title=title, company="Example", location="Mumbai, India",
        url=f"https://example.com/{index}", description=description,
    )


@pytest.mark.parametrize(("experience", "expected"), [
    ("4+ years of experience", 4),
    ("5–8 years of experience", 5),
    ("Minimum 5 year(s) of experience", 5),
    ("6+ years of experience", None),
    ("5 years of experience. 15 years full time education is required.", 5),
    ("3+ years overall experience; minimum 6 years of Java experience", None),
    ("4 years of experience. 6 years of experience preferred.", 4),
])
def test_java_experience_boundaries(experience, expected):
    result, reason = assess(job(), f"Build Java Spring Boot APIs and React components. {experience}")
    if expected is None:
        assert result is None and reason == "over_5"
    else:
        assert result.minimum_years == expected
        assert result.focus_rank == 0


def test_secondary_and_notification_tags():
    secondary, _ = assess(job(), "Build Python and React applications. Requires 3 years of experience.")
    primary, _ = assess(job("Java Full-stack Engineer"), None)
    assert secondary.focus_rank == 1
    assert "Tech: React · Python" in _job_lines(secondary)
    assert "Experience: 3+ years required" in _job_lines(secondary)
    assert "Experience: unverified" in _job_lines(primary)
    assert _sort_notification_jobs([secondary, primary], {}) == [primary, secondary]


def test_full_stack_title_survives_missing_or_generic_description():
    candidate = job("Application Developer-Experience Fullstack")
    matching, reason = assess(candidate, "Generic company overview.")

    assert matching is not None
    assert matching.focus_rank == 1
    assert matching.minimum_years is None
    assert reason == "experience_unverified"


def test_javascript_is_not_java():
    result, _ = assess(job(), "Build JavaScript and React applications. 5 years of experience.")
    assert result.focus_rank == 1
    assert "Java" not in result.tech_tags


def test_feed_description_and_detail_budget():
    jobs = [job(description="Java and Angular. 4 years of experience.")]
    jobs.extend(job(index=i) for i in range(1, 15))
    jobs.insert(2, jobs[1])
    with patch("src.career_focus._fetch_description", return_value=None) as fetch:
        matching, _, _, report = select_jobs(jobs, JobFilter())
    assert len(matching) == 1
    assert fetch.call_count == report.detail_requests == DETAIL_LIMIT
    assert report.cache_hits == 1
    assert report.detail_budget_exhausted == 9
    assert report.description_fetch_failures == DETAIL_LIMIT


def test_failed_description_fetch_leaves_unseen_job_retryable(tmp_path):
    candidate = job("Software Development Engineer", index=77)
    from src.store import SeenStore

    store = SeenStore(tmp_path / "seen.json")
    with patch("src.career_focus._fetch_description", return_value=None) as fetch:
        matching, _, _, report = select_jobs([candidate], JobFilter(career_focus=True))

    assert matching == []
    assert report.description_fetch_failures == 1
    assert report.detail_budget_exhausted == 0
    assert store.filter_new([candidate]) == [candidate]
    fetch.assert_called_once_with(candidate)


def test_smartrecruiters_description_uses_public_posting_detail_api():
    job = Job(
        id="744000167593609",
        title="Java Developer",
        company="Sutherland",
        location="Mumbai, MH, in",
        url=(
            "https://jobs.smartrecruiters.com/Sutherland/"
            "744000167593609"
        ),
    )
    response = {
        "jobAd": {
            "sections": {
                "jobDescription": {
                    "title": "Job Description",
                    "text": "Build Java and Spring Boot services.",
                },
                "qualifications": {
                    "title": "Qualifications",
                    "text": "Python experience is useful.",
                },
            }
        }
    }

    with patch("src.career_focus.requests.get") as get:
        get.return_value.__enter__.return_value.json.return_value = response
        get.return_value.__enter__.return_value.iter_content.return_value = [
            json.dumps(response).encode()
        ]
        matching, direct, promoted, report = select_jobs(
            [job],
            JobFilter(career_focus=True),
        )

    assert len(matching) == 1
    assert matching[0].tech_tags == ["Java", "Spring Boot", "Python"]
    assert direct == 1
    assert promoted == 0
    assert report.outcomes["description_unavailable"] == 0
    assert get.call_args.args[0] == (
        "https://api.smartrecruiters.com/v1/companies/"
        "Sutherland/postings/744000167593609"
    )
