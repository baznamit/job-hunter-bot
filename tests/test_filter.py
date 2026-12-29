import pytest

from models import Job
from src.filters import JobFilter, RejectionReason


def _job(title: str, location: str) -> Job:
    return Job(
        id="1",
        title=title,
        company="Acme",
        location=location,
        url="https://example.com/jobs/1",
    )


@pytest.fixture
def f() -> JobFilter:
    return JobFilter()


# ── include keyword ───────────────────────────────────────────────────────────

def test_includes_backend_engineer(f):
    assert f.should_include(_job("Backend Engineer", "Bangalore, India"))


def test_includes_java_developer(f):
    assert f.should_include(_job("Java Developer", "Bangalore, India"))


def test_includes_software_engineer(f):
    assert f.should_include(_job("Software Engineer", "Bengaluru"))


@pytest.mark.parametrize(
    ("title", "location", "reason"),
    [
        ("Software Development Engineer", "Bengaluru - GS, India", None),
        ("Specialist, Software Development Engineering", "Mumbai, India", None),
        ("Lead Software Development Engineer", "Mumbai, India", RejectionReason.SENIORITY),
        ("Software Development Engineer in Test", "Mumbai, India", RejectionReason.EXCLUDED_KEYWORD),
        ("Software Development Engineer", "Pune, India", RejectionReason.LOCATION),
    ],
)
def test_software_development_engineer_filter(f, title, location, reason):
    result = f.evaluate(_job(title, location))
    assert result.included == (reason is None)
    assert result.reason == reason


def test_excludes_no_keyword_match(f):
    assert not f.should_include(_job("Product Designer", "Bangalore"))


# ── exclude keyword ───────────────────────────────────────────────────────────

def test_excludes_intern(f):
    assert not f.should_include(_job("Software Engineer Intern", "Bangalore"))


def test_excludes_qa_engineer(f):
    assert not f.should_include(_job("Backend QA Engineer", "Pune"))


def test_excludes_ml_engineer(f):
    assert not f.should_include(_job("Backend ML Engineer", "Bangalore"))


# ── location ──────────────────────────────────────────────────────────────────

def test_includes_bangalore_india(f):
    assert f.should_include(_job("Backend Engineer", "Bangalore, India"))


def test_includes_bengaluru(f):
    assert f.should_include(_job("Platform Engineer", "Bengaluru, Karnataka, India"))


def test_includes_mumbai(f):
    assert f.should_include(_job("Software Engineer", "Mumbai"))


def test_includes_mumbai_india(f):
    assert f.should_include(_job("Software Engineer", "Mumbai, India"))


def test_includes_remote_bangalore(f):
    # "Remote - Bangalore" is an India-based remote role and should match.
    assert f.should_include(_job("Backend Engineer", "Remote - Bangalore"))


def test_includes_hybrid_bengaluru(f):
    assert f.should_include(_job("Backend Engineer", "Hybrid - Bengaluru"))


def test_includes_generic_remote(f):
    assert f.should_include(_job("Backend Engineer", "Remote")
    )

def test_excludes_remote_canada(f):
    assert not f.should_include(_job("Backend Engineer", "Remote - Canada"))


def test_excludes_remote_brazil(f):
    assert not f.should_include(_job("Software Engineer", "Remote - Brazil"))


def test_excludes_us_location(f):
    assert not f.should_include(_job("Software Engineer", "San Francisco, CA"))


def test_excludes_new_york(f):
    assert not f.should_include(_job("Backend Engineer", "New York, NY"))


def test_remote_indiana_is_not_remote_india(f):
    job = _job("Backend Engineer", "Remote - Indiana, USA")

    result = f.evaluate(job)

    assert not result.included
    assert result.reason == RejectionReason.LOCATION


def test_multi_location_pipe_accepts_a_supported_city(f):
    assert f.should_include(
        _job("Backend Engineer", "London | Bengaluru, India")
    )


def test_multi_location_spaced_slash_accepts_a_supported_city(f):
    assert f.should_include(
        _job(
            "Backend Engineer",
            "Hyderabad, TS, IN / Bangalore, Karnataka, India",
        )
    )


def test_multi_location_does_not_make_unsupported_city_eligible(f):
    assert not f.should_include(
        _job("Backend Engineer", "Hyderabad, TS, IN / Pune, India")
    )


def test_target_city_with_foreign_country_is_rejected(f):
    assert not f.should_include(
        _job("Backend Engineer", "Bengaluru, USA")
    )


def test_city_name_must_not_be_a_substring(f):
    assert not f.should_include(
        _job("Backend Engineer", "Mumbaitown, India")
    )


def test_unverified_workday_site_code_does_not_match_city(f):
    assert not f._location_match("IN-MH-MUMBAI-SITE")


def test_location_flags_remain_independent(f):
    f.allow_india = False
    f.allow_remote_india = False
    f.allow_plain_remote = False

    assert not f._location_match("India")
    assert not f._location_match("Remote - India")
    assert not f._location_match("Remote")
    assert f._location_match("Bengaluru")


def test_includes_senior_software_engineer(f):
    assert f.should_include(_job("Senior Software Engineer","Bangalore",))


def test_excludes_lead(f):
    assert not f.should_include(_job("Lead Backend Engineer", "Pune"))


def test_excludes_vp(f):
    assert not f.should_include(_job("VP of Engineering", "India"))

def test_diagnostic_reports_missing_include(f):
    job = _job(
        "Engineer II",
        "Bengaluru",
    )

    result = f.evaluate(job)

    assert not result.included
    assert result.reason == RejectionReason.INCLUDE_KEYWORD


def test_diagnostic_reports_excluded_keyword(f):
    job = _job(
        "Software Engineer Android",
        "Bengaluru",
    )

    result = f.evaluate(job)

    assert not result.included
    assert result.reason == RejectionReason.EXCLUDED_KEYWORD


def test_includes_india_location(f):
    job = _job(
        "Software Engineer",
        "India",
    )

    result = f.evaluate(job)

    assert result.included
    assert result.reason is None


def test_lead_is_still_rejected_by_seniority(f):
    job = _job(
        "Lead Software Engineer",
        "Bengaluru",
    )

    result = f.evaluate(job)

    assert not result.included
    assert result.reason == RejectionReason.SENIORITY


@pytest.mark.parametrize(
    "title",
    [
        "Lead Software Engineer",
        "Tech Lead - Java",
        "Team Leader, Java Development",
        "Java Developer - Senior/Lead",
        "Staff Software Engineer",
        "Principal Engineer",
        "Head of Engineering",
        "Engineering Manager",
        "Sr.Manager - Technology",
        "Solution Architect",
        "Software Architects",
        "Director, Software Engineering",
        "VP of Engineering",
        "AVP - Java Developer",
        "SVP, Platform Engineering",
        "Assistant Vice President - Java",
    ],
)
def test_seniority_rejects_excluded_levels_as_words(f, title):
    assert not f._seniority_match(title)


@pytest.mark.parametrize(
    "title",
    [
        "Java Developer - Cloud Architecture Team",
        "Headless CMS Java Developer",
        "Java Developer, Staffing Platform",
        "Software Engineer - Directory Services",
        "Java Developer - Leadership Development Program",
        "Senior Software Engineer",
    ],
)
def test_seniority_ignores_level_words_inside_other_words(f, title):
    assert f._seniority_match(title)


def test_engineer_ii_is_useful_near_miss(f):
    job = _job(
        "Engineer II",
        "Bengaluru",
    )

    assert f.is_useful_near_miss(
        job,
        RejectionReason.INCLUDE_KEYWORD,
    )


def test_senior_software_engineer_is_useful_near_miss(f):
    job = _job(
        "Senior Software Engineer",
        "Mumbai",
    )

    assert f.is_useful_near_miss(
        job,
        RejectionReason.SENIORITY,
    )


def test_marketing_role_is_not_useful_near_miss(f):
    job = _job(
        "Marketing Manager",
        "Bengaluru",
    )

    assert not f.is_useful_near_miss(
        job,
        RejectionReason.INCLUDE_KEYWORD,
    )


def test_diagnostic_counts_add_up(f):
    jobs = [
        _job(
            "Software Engineer",
            "Bengaluru",
        ),
        _job(
            "Engineer II",
            "Bengaluru",
        ),
        _job(
            "Software Engineer Android",
            "Bengaluru",
        ),
        _job(
            "Software Engineer",
            "Pune, India",
        ),
        _job(
            "Lead Software Engineer",
            "Mumbai",
        ),
    ]

    diagnostics = f.diagnose(jobs)

    assert diagnostics.total == 5
    assert diagnostics.matched == 1
    assert diagnostics.include_keyword == 1
    assert diagnostics.excluded_keyword == 1
    assert diagnostics.location == 1
    assert diagnostics.seniority == 1

    assert (
        diagnostics.matched
        + diagnostics.include_keyword
        + diagnostics.excluded_keyword
        + diagnostics.location
        + diagnostics.seniority
        == diagnostics.total
    )

def test_internal_does_not_match_intern_exclusion(f):
    job = _job(
        "Software Engineer, Internal Systems",
        "Bengaluru",
    )

    assert f.should_include(job)


def test_intern_is_still_excluded(f):
    job = _job(
        "Software Engineer, Intern",
        "Bengaluru",
    )

    assert not f.should_include(job)


def test_ml_word_is_excluded(f):
    job = _job(
        "Backend ML Engineer",
        "Bengaluru",
    )

    assert not f.should_include(job)


def test_remote_india_is_included(f):
    job = _job(
        "Software Engineer",
        "Remote - India",
    )

    assert f.should_include(job)


def test_india_remote_is_included(f):
    job = _job(
        "Software Engineer",
        "India - Remote",
    )

    assert f.should_include(job)


def test_remote_usa_remains_excluded(f):
    job = _job(
        "Software Engineer",
        "Remote - USA",
    )

    assert not f.should_include(job)


def test_pune_india_remains_excluded(f):
    job = _job(
        "Software Engineer",
        "Pune, India",
    )

    assert not f.should_include(job)


def test_hyderabad_india_remains_excluded(f):
    job = _job(
        "Software Engineer",
        "Hyderabad, India",
    )

    assert not f.should_include(job)


def test_staff_software_engineer_remains_excluded(f):
    job = _job(
        "Staff Software Engineer",
        "Bengaluru",
    )

    assert not f.should_include(job)


def test_principal_software_engineer_remains_excluded(f):
    job = _job(
        "Principal Software Engineer",
        "Bengaluru",
    )

    assert not f.should_include(job)


def test_hyphenated_full_stack_title_matches():
    from src.filters import JobFilter

    job_filter = JobFilter()

    assert job_filter._include_keyword_match(
        "Senior Full-Stack Developer"
    )

    assert job_filter._include_keyword_match(
        "Full Stack Developer"
    )

    assert job_filter._include_keyword_match(
        "Fullstack Developer"
    )

    assert job_filter._include_keyword_match(
        "Java_Full_Stack_Developer"
    )

    assert job_filter.should_include(
        _job(
            "Java Full-Stack Developer",
            "Bengaluru",
        )
    )

    assert job_filter.should_include(
        _job(
            "Java_Full_Stack_Developer",
            "Bengaluru",
        )
    )


def test_unrelated_title_still_rejected():
    from src.filters import JobFilter

    job_filter = JobFilter()

    assert not job_filter._include_keyword_match(
        "Senior Sales Executive"
    )


def test_generic_unrelated_engineering_title_remains_rejected(f):
    result = f.evaluate(
        _job(
            "Electrical Engineer",
            "Bengaluru",
        )
    )

    assert not result.included
    assert result.reason == RejectionReason.INCLUDE_KEYWORD


def test_ambiguous_location_not_automatically_accepted():
    from src.filters import JobFilter

    job_filter = JobFilter()

    assert not job_filter._location_match("2 Locations")
    assert not job_filter._location_match("3 Locations")