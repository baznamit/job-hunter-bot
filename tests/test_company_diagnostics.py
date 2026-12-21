from types import SimpleNamespace
from unittest.mock import patch

from models import Job
from models.company import ProviderType
from src.filters import JobFilter
from src.main import (
    _persist_rejections,
    _print_company_stats,
    _process_jobs_for_company,
    _record_selection_diagnostics,
    _run_company,
)
from src.providers.greenhouse import GreenhouseAdapter
from src.providers.lever import LeverAdapter
from src.run_result import CompanyRunResult
from src.store import SeenStore


def _job(title: str, location: str) -> Job:
    return Job(
        id=title,
        title=title,
        company="Acme",
        location=location,
        url=f"https://example.com/{title.replace(' ', '-')}",
    )


def test_zero_match_company_prints_one_compact_summary(capsys):
    jobs = [
        _job("Engineer II", "Bengaluru"),
        _job("Software Engineer Intern", "Bengaluru"),
        _job("Backend Engineer", "Pune, India"),
        _job("Lead Software Engineer", "Mumbai"),
    ]
    diagnostics = JobFilter().diagnose(jobs, sample_limit=2)

    _print_company_stats(
        SimpleNamespace(name="Acme"),
        jobs_fetched=len(jobs),
        direct_count=0,
        promoted_count=0,
        total_matching=0,
        filter_diagnostics=diagnostics,
        elapsed_seconds=1.25,
        provider="workday",
    )

    output = capsys.readouterr().out
    lines = output.splitlines()
    assert len(lines) == 1
    assert lines[0].startswith("  Acme: 4 fetched, 0 matching")
    assert (
        "filter include=1 excluded=1 "
        "location=1 seniority=1"
    ) in output
    assert "1.2s via workday" in output
    assert "sample " not in output


def test_company_stats_without_diagnostics_do_not_print_filter_output(capsys):
    _print_company_stats(
        SimpleNamespace(name="Acme"),
        jobs_fetched=0,
        direct_count=0,
        promoted_count=0,
        total_matching=0,
    )

    assert "[FILTER]" not in capsys.readouterr().out


def test_salesforce_promotion_accounting_is_preserved(capsys):
    jobs = [
        Job(
            id="engineer",
            title="Computer Scientist II",
            company="Salesforce",
            location="Bengaluru, India",
            url="https://example.com/engineer",
        )
    ]

    with patch(
        "src.description_diagnostics.fetch_description_text",
        return_value="Java Spring Boot backend",
    ):
        matching, direct, promoted = _process_jobs_for_company(
            jobs,
            JobFilter(),
        )

    output = capsys.readouterr().out
    assert len(matching) == 1
    assert direct == 0
    assert promoted == 1
    assert "[DESCRIPTION] PROMOTION_ACCOUNTING company=salesforce" in output
    assert "candidate_pool=1 shortlist=1 shortlist_limit=8 requests=1" in output


def test_salesforce_promotion_diagnostic_failure_is_nonfatal(capsys):
    job = Job(
        id="engineer",
        title="Computer Scientist II",
        company="Salesforce",
        location="Bengaluru, India",
        url="https://example.com/engineer",
    )

    with (
        patch(
            "src.description_diagnostics.fetch_description_text",
            return_value=None,
        ),
        patch("builtins.print", side_effect=OSError("closed")),
    ):
        matching, direct, promoted = _process_jobs_for_company(
            [job],
            JobFilter(),
        )

    assert matching == []
    assert direct == promoted == 0


def test_run_company_attaches_diagnostics_only_after_successful_fetch():
    company = SimpleNamespace(
        id="acme",
        name="Acme",
        provider=SimpleNamespace(type=ProviderType.WORKDAY),
    )
    rejected_job = _job("Backend Engineer", "Remote - Indiana, USA")

    with patch(
        "src.main._fetch_jobs_with_recovery",
        return_value=([rejected_job], None),
    ):
        result = _run_company(
            company,
            adapter=None,
            job_filter=JobFilter(),
            recovery_store=None,
            recovery_settings={},
        )

    assert result.success
    assert result.filter_diagnostics is not None
    assert result.filter_diagnostics.location == 1

    with patch(
        "src.main._fetch_jobs_with_recovery",
        return_value=(None, None),
    ):
        failed_result = _run_company(
            company,
            adapter=None,
            job_filter=JobFilter(),
            recovery_store=None,
            recovery_settings={},
        )

    assert not failed_result.success
    assert failed_result.filter_diagnostics is None


def test_run_company_skips_notified_jobs_before_career_focus(tmp_path):
    company = SimpleNamespace(
        id="acme",
        name="Acme",
        provider=SimpleNamespace(type=ProviderType.WORKDAY),
    )
    old = _job("Java Software Engineer", "Bengaluru, India")
    old.description = "Java and Spring Boot. 4 years of experience."
    old_duplicate = old.model_copy(deep=True)
    new = _job("Java Software Engineer", "Bengaluru, India")
    new.id = "new-job"
    new.url = "https://example.com/new-job"
    new_duplicate = new.model_copy(deep=True)
    store = SeenStore(tmp_path / "seen.json")
    store.mark_seen([old])

    with (
        patch(
            "src.main._fetch_jobs_with_recovery",
            return_value=([old, old_duplicate, new, new_duplicate], None),
        ),
        patch(
            "src.career_focus._fetch_description",
            return_value="Java, Angular, and Spring Boot. 4 years of experience.",
        ) as fetch_description,
    ):
        result = _run_company(
            company,
            adapter=None,
            job_filter=JobFilter(career_focus=True),
            recovery_store=None,
            recovery_settings={},
            notified_store=store,
        )

    fetch_description.assert_called_once_with(new)
    assert result.jobs_fetched == 4
    assert result.jobs_skipped_notified == 1
    assert result.duplicate_jobs_skipped == 2
    assert result.jobs_assessed == 1
    assert len(result.matching) == 1
    assert result.filter_diagnostics is not None
    assert store.filter_new([old]) == []
    assert store.filter_new([new]) == [new]

    # Model a successful notification: only then is the new posting added to
    # the notified store. On the next run, both postings bypass enrichment.
    store.mark_seen(result.matching)
    with (
        patch(
            "src.main._fetch_jobs_with_recovery",
            return_value=([old, old_duplicate, new, new_duplicate], None),
        ),
        patch("src.career_focus._fetch_description") as second_run_fetch,
    ):
        second_run = _run_company(
            company,
            adapter=None,
            job_filter=JobFilter(career_focus=True),
            recovery_store=None,
            recovery_settings={},
            notified_store=store,
        )

    second_run_fetch.assert_not_called()
    assert second_run.jobs_fetched == 4
    assert second_run.jobs_skipped_notified == 2
    assert second_run.duplicate_jobs_skipped == 2
    assert second_run.jobs_assessed == 0
    assert second_run.matching == []


def test_confirmed_rejections_are_skipped_but_incomplete_jobs_retry(tmp_path):
    company = SimpleNamespace(
        id="acme", name="Acme",
        provider=SimpleNamespace(type=ProviderType.WORKDAY),
    )
    role_rejected = _job("Marketing Specialist", "Mumbai")
    location_rejected = _job("Java Developer", "London, United Kingdom")
    seniority_rejected = _job("Lead Java Engineer", "Mumbai")
    stack_rejected = _job("Software Engineer", "Mumbai")
    stack_rejected.description = "Maintain COBOL applications."
    experience_rejected = _job("Java Developer", "Mumbai")
    experience_rejected.url = "https://example.com/experienced"
    experience_rejected.description = "Java development. Requires 8 years of experience."
    missing_description = _job("Software Developer", "Mumbai")
    unknown_location = _job("Java Engineer", "Unknown")
    ambiguous_location = _job("Python Developer", "2 Locations")
    unresolved_location = _job("React Developer", "IN-MH-MUMBAI-SITE")
    unresolved_location.location_unresolved = True
    matching = _job("Java Engineer", "Mumbai")
    matching.url = "https://example.com/matching"
    matching.description = "Java services. Requires 3 years of experience."
    jobs = [
        role_rejected, location_rejected, seniority_rejected, stack_rejected,
        experience_rejected, missing_description, unknown_location,
        ambiguous_location, unresolved_location, matching,
    ]
    path = tmp_path / "seen.json"
    store = SeenStore(path)
    with (
        patch("src.main._fetch_jobs_with_recovery", return_value=(jobs, None)),
        patch("src.career_focus._fetch_description", return_value=None),
    ):
        result = _run_company(
            company, None, JobFilter(career_focus=True), None, {},
            notified_store=store,
        )
    _persist_rejections([result], store)

    fresh = SeenStore(path)
    pending, notified_count, rejected_count, _ = fresh.filter_unprocessed_with_counts(jobs)
    assert pending == [
        missing_description, unknown_location, ambiguous_location,
        unresolved_location, matching,
    ]
    assert notified_count == 0
    assert rejected_count == 5
    assert result.matching[0].url == matching.url
    assert fresh.count == 0

    missing_description.description = "Java and React. 3 years of experience."
    with (
        patch("src.main._fetch_jobs_with_recovery", return_value=(jobs, None)),
        patch("src.career_focus._fetch_description") as fetch,
    ):
        second = _run_company(
            company, None, JobFilter(career_focus=True), None, {},
            notified_store=fresh,
        )
    fetch.assert_not_called()
    assert second.jobs_skipped_rejected == 5
    assert {str(job.url) for job in second.matching} == {
        str(missing_description.url), str(matching.url),
    }


def test_rejection_is_not_persisted_if_another_company_has_a_pending_or_matching_url(tmp_path):
    store = SeenStore(tmp_path / "seen.json")
    rejected = _job("Marketing Specialist", "Mumbai")
    shared = str(rejected.url)
    rejected_result = CompanyRunResult("a", "A", "other", rejected_jobs=[rejected])
    pending_result = CompanyRunResult("b", "B", "other", unrejected_urls={shared})

    _persist_rejections([rejected_result, pending_result], store)

    assert not store.contains_processed_url(shared)


def test_main_persists_rejections_even_without_notifications(tmp_path, monkeypatch, capsys):
    import src.main as main_module

    company = SimpleNamespace(
        id="acme", name="Acme", enabled=True,
        provider=SimpleNamespace(type=ProviderType.GREENHOUSE),
    )
    rejected = _job("Marketing Specialist", "Mumbai")
    seen_path = tmp_path / "seen.json"
    monkeypatch.setattr(main_module, "_SEEN_FILE", seen_path)
    monkeypatch.setattr(main_module, "_RECOVERY_FILE", tmp_path / "recovery.json")
    monkeypatch.setattr(main_module, "_ADAPTERS", {ProviderType.GREENHOUSE: object()})
    monkeypatch.setattr(main_module, "load_registry", lambda: SimpleNamespace(companies=[company]))
    monkeypatch.setattr(
        main_module, "_fetch_jobs_with_recovery",
        lambda *args, **kwargs: ([rejected], None),
    )
    with patch.object(main_module.TelegramNotifier, "send_message") as send:
        main_module.main()
        main_module.main()
    send.assert_not_called()
    assert SeenStore(seen_path).contains_processed_url(str(rejected.url))
    assert "rejected_skipped=1" in capsys.readouterr().out


def test_provider_enrichment_hook_receives_only_unnotified_jobs(tmp_path):
    company = SimpleNamespace(
        id="acme",
        name="Acme",
        provider=SimpleNamespace(type=ProviderType.GREENHOUSE),
    )
    seen = _job("Previously Notified Engineer", "Mumbai")
    unseen = _job("New Engineer", "Mumbai")
    unseen.url = "https://example.com/new"
    store = SeenStore(tmp_path / "seen.json")
    store.mark_seen([seen])

    with (
        patch(
            "src.main._fetch_jobs_with_recovery",
            return_value=([seen, unseen], None),
        ),
        patch.object(
            GreenhouseAdapter,
            "_fetch_job_description",
            side_effect=lambda job, _company: (
                "Java, Angular, and Spring Boot. 4 years of experience."
                if job.url == unseen.url
                else pytest.fail("notified job description was fetched")
            ),
        ) as fetch_description,
    ):
        result = _run_company(
            company,
            adapter=GreenhouseAdapter(),
            job_filter=JobFilter(career_focus=True),
            recovery_store=None,
            recovery_settings={},
            notified_store=store,
        )

    assert result.jobs_skipped_notified == 1
    assert result.jobs_assessed == 1
    assert len(result.matching) == 1
    fetch_description.assert_called_once()


def test_greenhouse_detail_failure_is_not_retried_as_page_scrape(tmp_path):
    company = SimpleNamespace(
        id="acme",
        name="Acme",
        provider=SimpleNamespace(type=ProviderType.GREENHOUSE),
    )
    unseen = _job("Software Development Engineer", "Mumbai")
    store = SeenStore(tmp_path / "seen.json")

    with (
        patch(
            "src.main._fetch_jobs_with_recovery",
            return_value=([unseen], None),
        ),
        patch.object(
            GreenhouseAdapter,
            "_fetch_job_description",
            return_value=None,
        ) as greenhouse_fetch,
        patch(
            "src.career_focus._fetch_description",
        ) as generic_fetch,
    ):
        result = _run_company(
            company,
            adapter=GreenhouseAdapter(),
            job_filter=JobFilter(career_focus=True),
            recovery_store=None,
            recovery_settings={},
            notified_store=store,
        )

    greenhouse_fetch.assert_called_once()
    generic_fetch.assert_not_called()
    assert result.success
    assert result.matching == []
    assert store.filter_new([unseen]) == [unseen]


def test_lever_details_are_fetched_only_after_notified_filter(tmp_path):
    company = SimpleNamespace(
        id="cred",
        name="CRED",
        provider=SimpleNamespace(
            type=ProviderType.LEVER,
            config=SimpleNamespace(board="cred"),
        ),
    )
    seen = _job("Backend Engineer", "Mumbai")
    unseen = _job("Software Development Engineer", "Unknown")
    unseen.url = "https://jobs.lever.co/cred/new"
    store = SeenStore(tmp_path / "seen.json")
    store.mark_seen([seen])
    detailed = unseen.model_copy(update={
        "location": "Mumbai, India",
        "description": "Build React services. Requires 4 years of experience.",
    })

    with (
        patch(
            "src.main._fetch_jobs_with_recovery",
            return_value=([seen, unseen], None),
        ),
        patch.object(
            LeverAdapter,
            "_fetch_posting_detail",
            side_effect=lambda job, _company: (
                detailed
                if job.url == unseen.url
                else pytest.fail("notified Lever detail was fetched")
            ),
        ) as fetch_detail,
    ):
        result = _run_company(
            company,
            adapter=LeverAdapter(),
            job_filter=JobFilter(career_focus=True),
            recovery_store=None,
            recovery_settings={},
            notified_store=store,
        )

    fetch_detail.assert_called_once()
    assert result.jobs_skipped_notified == 1
    assert result.jobs_assessed == 1
    assert len(result.matching) == 1
    assert result.matching[0].location == "Mumbai, India"


def test_lever_resolves_inventory_location_without_career_focus(tmp_path):
    company = SimpleNamespace(
        id="cred",
        name="CRED",
        provider=SimpleNamespace(
            type=ProviderType.LEVER,
            config=SimpleNamespace(board="cred"),
        ),
    )
    unseen = _job("Backend Engineer", "Unknown")
    unseen.url = "https://jobs.lever.co/cred/new"
    store = SeenStore(tmp_path / "seen.json")
    detailed = unseen.model_copy(update={"location": "Mumbai, India"})

    with (
        patch(
            "src.main._fetch_jobs_with_recovery",
            return_value=([unseen], None),
        ),
        patch.object(
            LeverAdapter,
            "_fetch_posting_detail",
            return_value=detailed,
        ) as fetch_detail,
    ):
        result = _run_company(
            company,
            adapter=LeverAdapter(),
            job_filter=JobFilter(),
            recovery_store=None,
            recovery_settings={},
            notified_store=store,
        )

    fetch_detail.assert_called_once_with(unseen, company)
    assert result.jobs_assessed == 1


def test_pipeline_summary_reports_early_skip_counts(capsys):
    _print_company_stats(
        SimpleNamespace(name="Acme"),
        jobs_fetched=4,
        direct_count=1,
        promoted_count=0,
        total_matching=1,
        skipped_notified=1,
        duplicate_skipped=2,
        assessed=1,
    )

    output = capsys.readouterr().out
    assert "4 fetched, 1 matching" in output
    assert "notified_skipped=1 duplicates_skipped=2 assessed=1" in output


def test_run_selection_summary_distinguishes_global_and_company_counts(tmp_path, capsys):
    from src.main import _print_selection_summary

    seen = _job("Seen Engineer", "Mumbai")
    first = _job("First Engineer", "Mumbai")
    second = _job("Second Engineer", "Mumbai")
    ignored = _job("Failed Engineer", "Mumbai")
    store = SeenStore(tmp_path / "seen.json")
    store.mark_seen([seen])
    state_before = (tmp_path / "seen.json").read_bytes()
    results = [
        CompanyRunResult("a", "A", "IBM", matching=[seen, first, first]),
        CompanyRunResult("b", "B", "HCLTech", matching=[seen, first, second]),
        CompanyRunResult("failed", "Failed", "Other", success=False, matching=[ignored]),
    ]
    all_matching = [job for result in results if result.success for job in result.matching]
    new_jobs = store.filter_new(all_matching)
    _record_selection_diagnostics(results, store, new_jobs)

    _print_selection_summary(results, all_matching, store)

    assert new_jobs == [first, second]
    assert (tmp_path / "seen.json").read_bytes() == state_before
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 1
    assert "[SELECTION]" in lines[0]
    assert "matching_records=6 " in lines[0]
    assert "unique_matching_urls=3 " in lines[0]
    assert "company_unique_matching_urls=5 " in lines[0]
    assert "seen_urls=1 " in lines[0]
    assert "company_seen_urls=2 " in lines[0]
    assert "new_unique_urls=2 " in lines[0]
    assert "within_company_duplicates=1 " in lines[0]
    assert "cross_company_duplicate_urls=2 " in lines[0]
    assert "cross_company_duplicates_suppressed=1" in lines[0]
