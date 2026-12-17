from datetime import (
    datetime,
    timezone,
)

from models import Job
from src.main import (
    _sort_notification_jobs,
)


def _job(
    job_id: str,
    location: str,
    posted_at: datetime | None = None,
    *,
    focus_rank: int = 2,
    minimum_years: float | None = None,
    company: str = "Test Company",
    title: str = "Software Engineer",
) -> Job:
    return Job(
        id=job_id,
        title=title,
        company=company,
        location=location,
        url=(
            f"https://example.com/"
            f"jobs/{job_id}"
        ),
        posted_at=posted_at,
        focus_rank=focus_rank,
        minimum_years=minimum_years,
    )


_SETTINGS = {
    "locations": {
        "notification_priority": [
            {
                "name": "Mumbai",
                "terms": [
                    "Mumbai",
                    "Navi Mumbai",
                ],
            },
            {
                "name": "Bengaluru",
                "terms": [
                    "Bangalore",
                    "Bengaluru",
                ],
            },
        ]
    }
}


def test_notification_order_prioritizes_location():
    jobs = [
        _job(
            "india",
            "India",
            datetime(
                2026,
                9,
                22,
                tzinfo=timezone.utc,
            ),
        ),
        _job(
            "bengaluru",
            "Bengaluru, KA, IN",
            datetime(
                2026,
                9,
                22,
                tzinfo=timezone.utc,
            ),
        ),
        _job(
            "mumbai-old",
            "Mumbai, MH, IN",
            datetime(
                2026,
                9,
                20,
                tzinfo=timezone.utc,
            ),
        ),
        _job(
            "mumbai-new",
            "Navi Mumbai, Maharashtra, India",
            datetime(
                2026,
                9,
                21,
                tzinfo=timezone.utc,
            ),
        ),
    ]

    ordered = (
        _sort_notification_jobs(
            jobs,
            _SETTINGS,
        )
    )

    assert [
        job.id
        for job in ordered
    ] == [
        "mumbai-new",
        "mumbai-old",
        "bengaluru",
        "india",
    ]


def test_location_priority_precedes_career_focus():
    jobs = [
        _job(
            "bengaluru-primary",
            "Bengaluru, KA, IN",
            focus_rank=0,
        ),
        _job(
            "mumbai-secondary",
            "Mumbai, MH, IN",
            focus_rank=1,
        ),
    ]

    ordered = (
        _sort_notification_jobs(
            jobs,
            _SETTINGS,
        )
    )

    assert [
        job.id
        for job in ordered
    ] == [
        "mumbai-secondary",
        "bengaluru-primary",
    ]


def test_notification_order_uses_focus_experience_and_freshness_within_location():
    jobs = [
        _job(
            "primary-five-years",
            "Mumbai, MH, IN",
            datetime(
                2026,
                12,
                17,
                tzinfo=timezone.utc,
            ),
            focus_rank=0,
            minimum_years=5,
        ),
        _job(
            "secondary-one-year",
            "Mumbai, MH, IN",
            focus_rank=1,
            minimum_years=1,
        ),
        _job(
            "primary-three-years-new",
            "Mumbai, MH, IN",
            datetime(
                2026,
                12,
                16,
                tzinfo=timezone.utc,
            ),
            focus_rank=0,
            minimum_years=3,
        ),
        _job(
            "primary-three-years-old",
            "Mumbai, MH, IN",
            datetime(
                2026,
                12,
                15,
                tzinfo=timezone.utc,
            ),
            focus_rank=0,
            minimum_years=3,
        ),
        _job(
            "primary-unverified",
            "Mumbai, MH, IN",
            focus_rank=0,
        ),
    ]

    ordered = (
        _sort_notification_jobs(
            jobs,
            _SETTINGS,
        )
    )

    assert [
        job.id
        for job in ordered
    ] == [
        "primary-unverified",
        "primary-three-years-new",
        "primary-three-years-old",
        "primary-five-years",
        "secondary-one-year",
    ]


def test_known_posting_dates_precede_unknown_dates():
    jobs = [
        _job(
            "unknown",
            "Mumbai, MH, IN",
            focus_rank=0,
            minimum_years=3,
        ),
        _job(
            "known",
            "Mumbai, MH, IN",
            datetime(
                2026,
                1,
                1,
                tzinfo=timezone.utc,
            ),
            focus_rank=0,
            minimum_years=3,
        ),
    ]

    ordered = (
        _sort_notification_jobs(
            jobs,
            _SETTINGS,
        )
    )

    assert [
        job.id
        for job in ordered
    ] == [
        "known",
        "unknown",
    ]
