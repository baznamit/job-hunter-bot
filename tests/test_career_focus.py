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
