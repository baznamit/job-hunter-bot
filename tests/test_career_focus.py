import json
from unittest.mock import patch

import pytest

from models import Job
from src.career_focus import (
    DETAIL_LIMIT,
    _tags,
    assess,
    classify_workday_candidate_title,
    minimum_required_years,
    select_jobs,
)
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


@pytest.mark.parametrize(("description", "expected"), [
    # Employer history is not a candidate requirement.
    ("We have over 25 years of experience serving clients. "
     "You need 3 years of experience in Java.", 3),
    ("Founded in 1998, our firm brings 25 years of industry experience.", None),
    ("The company has 30 years of experience in banking.", None),
    ("We've built 20 years of experience in payments.", None),
    # Organisation wording still counts when it states a candidate requirement.
    ("We are looking for someone with 8+ years of experience.", 8),
    ("Our ideal candidate has 7 years of experience in Java.", 7),
    ("We require a minimum of 6 years of experience.", 6),
    ("Your experience: 4+ years building our platform.", 4),
])
def test_experience_ignores_employer_history(description, expected):
    assert minimum_required_years("Java Developer", description) == expected


def test_employer_history_does_not_reject_eligible_role():
    result, reason = assess(
        job("Java Developer"),
        "<p>Our firm brings 25 years of experience in banking.</p>"
        "<p>Skills: Java, Spring Boot. 3 years experience required.</p>",
    )
    assert reason == "included"
    assert result.minimum_years == 3


@pytest.mark.parametrize(("title", "description", "rank"), [
    # Spring Boot is Java evidence in the title and in the description.
    ("Spring Boot Developer", None, 0),
    ("Software Engineer", "Spring Boot and React services.", 0),
    # Description-confirmed Java backend without frontend evidence.
    ("Software Engineer", "Build services in Java with Kafka.", 1),
    ("Backend Engineer", "Microservices using Spring Boot and Hibernate.", 1),
    # Unchanged: Java with frontend or full-stack evidence ranks first.
    ("Software Engineer", "Java and Angular.", 0),
    ("Software Engineer", "Java full stack development.", 0),
])
def test_java_and_spring_boot_evidence(title, description, rank):
    result, _ = assess(job(title), description)
    assert result is not None
    assert result.focus_rank == rank


def test_description_confirmed_java_backend_is_selected_not_rejected():
    candidate = job(
        "Software Engineer",
        description="Build Java and Spring Boot microservices. 3 years of experience.",
    )
    matching, _, _, report = select_jobs([candidate], JobFilter(career_focus=True))
    assert [match.focus_rank for match in matching] == [1]
    assert report.rejected_jobs == []


def test_javascript_backend_is_still_not_java_evidence():
    candidate = job("Software Engineer", description="Node.js and JavaScript services.")
    matching, _, _, report = select_jobs([candidate], JobFilter(career_focus=True))
    assert matching == []
    assert report.outcomes["stack_unconfirmed"] == 1


@pytest.mark.parametrize(("title", "tags"), [
    ("ASP.NET Developer", [".NET"]),
    ("VB.NET Developer", [".NET"]),
    (".NET Developer", [".NET"]),
    ("Dotnetnuke Admin", []),
    ("C# Developer", ["C#"]),
])
def test_dotnet_tags(title, tags):
    assert _tags(title) == tags


@pytest.mark.parametrize(("title", "expected"), [
    ("Java Software Engineer", "direct_title_possible"),
    ("Spring Boot Developer", "direct_title_possible"),
    ("Full Stack Developer", "direct_title_possible"),
    ("Computer Scientist II", "description_promotion_possible"),
    # Accepted by career-focus title rules, so location must still be resolved.
    ("Site Reliability Engineer", "description_promotion_possible"),
    ("SRE - Cloud Platform", "description_promotion_possible"),
    ("AI Engineer, Python", "direct_title_possible"),
    ("Programmer Analyst", "description_promotion_possible"),
    # Rejected by career-focus title rules regardless of location.
    ("Software Engineer Intern", "selection_inert"),
    ("Staff Backend Engineer", "selection_inert"),
    ("Account Executive", "selection_inert"),
    ("", "unknown"),
    (None, "unknown"),
])
def test_workday_candidate_title_classification(title, expected):
    assert classify_workday_candidate_title(title, JobFilter(career_focus=True)) == expected


def test_workday_classifier_never_skips_a_title_selection_could_accept():
    titles = [
        "Site Reliability Engineer", "AI Engineer, Python", "Programmer Analyst",
        "Data Engineer - Java", "Software Engineer", "Account Executive",
        "Software Engineer Intern", "Lead Software Engineer",
    ]
    job_filter = JobFilter(career_focus=True)
    for title in titles:
        inert = classify_workday_candidate_title(title, job_filter) == "selection_inert"
        _, _, _, report = select_jobs(
            [job(title, description="Java and React. 3 years of experience.")],
            job_filter,
        )
        selectable = report.outcomes["included"] > 0
        assert not (inert and selectable), title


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


def test_incomplete_description_does_not_confirm_missing_stack():
    candidate = job(description="Join our engineering team.").model_copy(
        update={"description_incomplete": True}
    )
    _, _, _, report = select_jobs([candidate], JobFilter())
    assert report.outcomes["stack_unconfirmed"] == 1
    assert report.rejected_jobs == []


def test_fetched_description_can_confirm_missing_stack_after_incomplete_inventory():
    candidate = job().model_copy(update={"description_incomplete": True})
    with patch("src.career_focus._fetch_description", return_value="COBOL applications"):
        _, _, _, report = select_jobs([candidate], JobFilter())
    assert report.rejected_jobs == [candidate]


def test_budget_deferred_jobs_are_not_confirmed_rejections(tmp_path, monkeypatch):
    from src.detail_queue import DetailQueue

    candidates = [job(index=i) for i in range(6)]
    monkeypatch.setattr("src.detail_queue.time", lambda: 100)
    queue = DetailQueue(tmp_path / "details.json")
    with patch("src.career_focus._fetch_description", return_value="COBOL applications"):
        _, _, _, report = select_jobs(candidates, JobFilter(), detail_queue=queue.company("a"))

    assert [candidate.id for candidate in report.rejected_jobs] == ["0", "1", "2", "3", "4"]
    assert report.detail_budget_exhausted == 1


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


def test_detail_queue_retries_deferred_job_after_restart(tmp_path, monkeypatch):
    from src.detail_queue import DetailQueue

    candidates = [job(index=i) for i in range(6)]
    state = tmp_path / "details.json"
    monkeypatch.setattr("src.detail_queue.time", lambda: 100)
    queue = DetailQueue(state)
    with patch("src.career_focus._fetch_description", return_value=None) as fetch:
        select_jobs(candidates, JobFilter(), detail_queue=queue.company("example"))
    assert fetch.call_count == 5
    queue.save()

    monkeypatch.setattr("src.detail_queue.time", lambda: 3700)
    queue = DetailQueue(state)
    with patch(
        "src.career_focus._fetch_description",
        side_effect=lambda candidate: "Java and React" if candidate.id == "5" else None,
    ) as fetch:
        matched, _, _, _ = select_jobs(
            candidates, JobFilter(), detail_queue=queue.company("example")
        )
    assert {call.args[0].id for call in fetch.call_args_list} == {"0", "1", "2", "3", "5"}
    assert [candidate.id for candidate in matched] == ["5"]


def test_detail_queue_does_not_promote_known_over_limit_role(tmp_path, monkeypatch):
    from src.detail_queue import DetailQueue

    candidate = job("Java Developer")
    state = tmp_path / "details.json"
    monkeypatch.setattr("src.detail_queue.time", lambda: 100)
    queue = DetailQueue(state)
    with patch("src.career_focus._fetch_description", return_value="8 years of experience"):
        matched, _, _, _ = select_jobs([candidate], JobFilter(), detail_queue=queue.company("a"))
    assert not matched
    queue.save()

    monkeypatch.setattr("src.detail_queue.time", lambda: 3700)
    queue = DetailQueue(state)
    with patch("src.career_focus._fetch_description") as fetch:
        matched, _, _, report = select_jobs([candidate], JobFilter(), detail_queue=queue.company("a"))
    fetch.assert_not_called()
    assert not matched
    assert report.outcomes["over_5"] == 1
