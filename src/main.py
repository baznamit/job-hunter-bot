"""
src.main
--------
Bot entrypoint. Fetches jobs from every resolved company, filters by
keyword / location / seniority, deduplicates against the seen store,
and pushes new matches to Telegram.

Run via the Job Hunter workflow:
    python -m src.main
"""

import json
import sys
import time
from concurrent.futures import (
    ThreadPoolExecutor,
    as_completed,
)
from dataclasses import dataclass
from datetime import (
    datetime,
    timezone,
)
from types import SimpleNamespace
from pathlib import Path

from models import Job
from models.company import ProviderType
from research.discovery import discover_provider
from research.loader import load_registry
from research.validator import validate_candidate
from src.career_focus import (
    candidate_jobs,
    classify_workday_candidate_title,
    select_jobs,
)
from src.detail_queue import CompanyDetailQueue, DetailQueue
from src.description_diagnostics import (
    DescriptionPromotionReport,
    enrich_near_misses,
    promotable_jobs,
)
from src.filters import (
    FilterDiagnostics,
    JobFilter,
)
from src.hcltech_urls import hcltech_seen_key
from src.notifier import (
    MAX_MESSAGE_LEN,
    TelegramNotifier,
    message_length,
)
from src.providers import (
    AlgoliaAdapter,
    AtlassianAdapter,
    AshbyAdapter,
    BankOfAmericaAdapter,
    CapcoAdapter,
    CognizantAdapter,
    EightfoldAdapter,
    FyndAdapter,
    GreenhouseAdapter,
    HCLTechAdapter,
    HigherAdapter,
    IBMAdapter,
    InfosysAdapter,
    KekaAdapter,
    KulaAdapter,
    LeverAdapter,
    OracleAdapter,
    PhenomAdapter,
    PhonePeAdapter,
    DarwinboxAdapter,
    TurboHireAdapter,
    PublicisSapientAdapter,
    RippleHireAdapter,
    SmartRecruitersAdapter,
    SuccessFactorsAdapter,
    TalentBrewAdapter,
    WorkdayAdapter,
    ZohoRecruitAdapter,
    ZwayamAdapter,
)
from src.providers.workday import WorkdayRequestPolicy
from src.providers.exceptions import (
    ProviderNotFoundError,
    ProviderTemporaryError,
)
from src.recovery_store import RecoveryStore
from src.run_result import CompanyRunResult
from src.store import SeenStore

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_SEEN_FILE = _PROJECT_ROOT / "data" / "seen.json"
_RECOVERY_FILE = (
    _PROJECT_ROOT
    / "data"
    / "recovery.json"
)
_SETTINGS_FILE = _PROJECT_ROOT / "config" / "settings.json"
# Confirmed 429s on two or more distinct Workday hosts indicate a
# cross-host pattern rather than a single-site/tenant rate-limit event.
_WORKDAY_MULTI_HOST_RATE_LIMIT_THRESHOLD = 2


def _print_diagnostic(*args, **kwargs) -> None:
    try:
        print(*args, **kwargs)
    except (OSError, ValueError):
        pass


_ADAPTERS = {
    ProviderType.GREENHOUSE: GreenhouseAdapter(),
    ProviderType.LEVER: LeverAdapter(),
    ProviderType.ASHBY: AshbyAdapter(),
    ProviderType.WORKDAY: WorkdayAdapter(),
    ProviderType.ATLASSIAN: AtlassianAdapter(),
    ProviderType.SMARTRECRUITERS: SmartRecruitersAdapter(),
    ProviderType.ORACLE: OracleAdapter(),
    ProviderType.HIGHER: HigherAdapter(),
    ProviderType.SUCCESSFACTORS: SuccessFactorsAdapter(),
    ProviderType.TALENTBREW: TalentBrewAdapter(),
    ProviderType.ALGOLIA: AlgoliaAdapter(),
    ProviderType.BANKOFAMERICA: BankOfAmericaAdapter(),
    ProviderType.PHONEPE: PhonePeAdapter(),
    ProviderType.DARWINBOX: DarwinboxAdapter(),
    ProviderType.TURBOHIRE: TurboHireAdapter(),
    ProviderType.KEKA: KekaAdapter(),
    ProviderType.KULA: KulaAdapter(),
    ProviderType.EIGHTFOLD: EightfoldAdapter(),
    ProviderType.COGNIZANT: CognizantAdapter(),
    ProviderType.CAPCO: CapcoAdapter(),
    ProviderType.PHENOM: PhenomAdapter(),
    ProviderType.ZOHO_RECRUIT: ZohoRecruitAdapter(),
    ProviderType.FYND: FyndAdapter(),
    ProviderType.INFOSYS: InfosysAdapter(),
    ProviderType.HCLTECH: HCLTechAdapter(),
    ProviderType.IBM: IBMAdapter(),
    ProviderType.PUBLICIS_SAPIENT: PublicisSapientAdapter(),
    ProviderType.RIPPLEHIRE: RippleHireAdapter(),
    ProviderType.ZWAYAM: ZwayamAdapter(),
}


def _recover_stale_provider(company):
    """
    Attempt to recover a stale ATS mapping.

    Recovery flow:
        official career page
        -> discover ATS
        -> validate discovered configuration
        -> return temporary recovered Company

    The registry and companies.json are not modified.
    """

    print(
        f"  [RECOVERY] {company.name}: attempting ATS rediscovery...",
        file=sys.stderr,
    )

    try:
        result = discover_provider(company)
    except Exception as exc:
        print(
            f"  [RECOVERY] {company.name}: discovery failed — {exc}",
            file=sys.stderr,
        )
        return None

    if result.provider == ProviderType.UNKNOWN:
        print(
            f"  [RECOVERY] {company.name}: no supported ATS discovered",
            file=sys.stderr,
        )
        return None

    print(
        f"  [RECOVERY] {company.name}: discovered "
        f"{result.provider.value} "
        f"(confidence={result.confidence:.0%})",
        file=sys.stderr,
    )

    try:
        candidate = validate_candidate(company, result)
    except Exception as exc:
        print(
            f"  [RECOVERY] {company.name}: candidate validation "
            f"failed — {exc}",
            file=sys.stderr,
        )
        return None

    if candidate is None:
        print(
            f"  [RECOVERY] {company.name}: discovered ATS "
            "failed validation",
            file=sys.stderr,
        )
        return None

    print(
        f"  [RECOVERY] {company.name}: recovered using "
        f"{candidate.provider.type.value}",
        file=sys.stderr,
    )

    return candidate


def _settings() -> dict:
    return json.loads(
        _SETTINGS_FILE.read_text(
            encoding="utf-8"
        )
    )


def _max_jobs(
    settings: dict,
) -> int:
    value = settings[
        "telegram"
    ][
        "max_jobs_per_message"
    ]
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(
            "telegram.max_jobs_per_message must be a positive integer"
        )
    return value


def _max_workers(
    settings: dict,
) -> int:
    return int(
        settings.get(
            "runtime",
            {},
        ).get(
            "max_workers",
            6,
        )
    )


def _performance_top_n(
    settings: dict,
) -> int:
    return int(
        settings.get(
            "runtime",
            {},
        ).get(
            "performance_top_n",
            10,
        )
    )


def _notification_location_rank(
    job: Job,
    settings: dict,
) -> int:
    """
    Rank an already-eligible job for presentation.

    Lower number = higher notification priority.

    Eligibility remains JobFilter's responsibility.
    This function affects ordering only.
    """

    location = (
        job.location
        or ""
    ).lower()

    groups = (
        settings.get(
            "locations",
            {},
        ).get(
            "notification_priority",
            [],
        )
    )

    for rank, group in enumerate(
        groups
    ):
        terms = group.get(
            "terms",
            []
        )

        if any(
            str(term).lower()
            in location
            for term in terms
        ):
            return rank

    # Explicit India listings come after
    # configured preferred-city groups.
    if "india" in location:
        return len(groups)

    # Generic remote comes last.
    if "remote" in location:
        return len(groups) + 1

    # Defensive fallback. Normally such a job
    # should already have been rejected by JobFilter.
    return len(groups) + 2


def _posted_timestamp(
    job: Job,
) -> float:
    posted_at = job.posted_at

    if posted_at is None:
        return 0.0

    if posted_at.tzinfo is None:
        posted_at = posted_at.replace(
            tzinfo=timezone.utc
        )

    return posted_at.timestamp()


def _sort_notification_jobs(
    jobs: list[Job],
    settings: dict,
) -> list[Job]:
    """
    Presentation ordering:

    1. configured location priority
    2. career focus
    3. experience requirement
    4. newest posting first
    5. deterministic company/title/URL fallback
    """

    return sorted(
        jobs,
        key=lambda job: (
            _notification_location_rank(
                job,
                settings,
            ),
            job.focus_rank,
            job.minimum_years is not None,
            job.minimum_years or 0,
            job.posted_at is None,
            -_posted_timestamp(job),
            job.company.casefold(),
            job.title.casefold(),
            str(job.url).casefold(),
        ),
    )


def _notification_location_group(
    job: Job,
    settings: dict,
) -> str:
    location = (
        job.location
        or ""
    ).lower()

    groups = (
        settings.get(
            "locations",
            {},
        ).get(
            "notification_priority",
            [],
        )
    )

    for group in groups:
        if any(
            str(term).lower()
            in location
            for term in group.get(
                "terms",
                []
            )
        ):
            return str(
                group.get(
                    "name",
                    "Preferred",
                )
            )

    if "remote" in location:
        return "India / Remote"

    return "Other India"


@dataclass(frozen=True)
class NotificationBatch:
    jobs: list[Job]
    message: str


def _compact_text(value: str, limit: int) -> str:
    if len(value) <= limit:
        return value
    return value[: max(1, limit - 1)] + "…"


def _job_lines(job: Job, *, compact: bool = False) -> list[str]:
    company = str(job.company)
    title = str(job.title)
    location = str(job.location)

    if compact:
        company = _compact_text(company, 120)
        title = _compact_text(title, 180)
        location = _compact_text(location, 120)

    details = []
    minimum_years = getattr(job, "minimum_years", None)
    if minimum_years is not None:
        details.append(f"Experience: {minimum_years:g}+ years required")
    elif getattr(job, "focus_rank", 2) < 2:
        details.append("Experience: unverified")
    tech_tags = getattr(job, "tech_tags", ())
    if tech_tags:
        details.append("Tech: " + " · ".join(tech_tags[:7]))

    return [
        f"{company}",
        f"💼 {title}",
        f"📍 {location}",
        *details,
        str(job.url),
        "",
    ]


def _render_message(
    jobs: list[Job],
    batch_number: int,
    start_number: int,
    settings: dict,
    *,
    compact: bool = False,
) -> str:
    lines = [
        "🤖 Job Hunter",
        f"📦 Batch {batch_number}",
        "",
        f"🆕 {len(jobs)} new job(s)",
        "",
    ]

    current_group = None

    for index, job in enumerate(jobs, start_number):
        group = (
            _notification_location_group(
                job,
                settings,
            )
        )

        if group != current_group:
            if current_group is not None:
                lines.append("")

            lines += [
                f"📌 {group}",
                "",
            ]

            current_group = group

        job_record = _job_lines(job, compact=compact)
        job_record[0] = f"{index}. {job_record[0]}"
        lines += job_record

    return "\n".join(lines)


def _build_message_batches(
    jobs: list[Job],
    limit: int,
    settings: dict,
) -> list[NotificationBatch]:
    """Build a complete, length-safe plan before any delivery starts."""
    if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0:
        raise ValueError(
            "telegram.max_jobs_per_message must be a positive integer"
        )

    if not jobs:
        return []

    batches: list[NotificationBatch] = []
    current: list[Job] = []

    def append_current() -> None:
        if not current:
            return
        batch_number = len(batches) + 1
        start_number = sum(len(batch.jobs) for batch in batches) + 1
        message = _render_message(
            current,
            batch_number,
            start_number,
            settings,
        )
        if message_length(message) > MAX_MESSAGE_LEN:
            raise ValueError(
                f"Notification batch {batch_number} exceeds "
                f"{MAX_MESSAGE_LEN} measured characters"
            )
        batches.append(NotificationBatch(list(current), message))
        current.clear()

    for job in jobs:
        if len(current) >= limit:
            append_current()

        candidate = current + [job]
        batch_number = len(batches) + 1
        start_number = sum(len(batch.jobs) for batch in batches) + 1
        candidate_message = _render_message(
            candidate,
            batch_number,
            start_number,
            settings,
        )

        if current and message_length(candidate_message) > MAX_MESSAGE_LEN:
            append_current()
            candidate = [job]
            batch_number = len(batches) + 1
            start_number = sum(len(batch.jobs) for batch in batches) + 1
            candidate_message = _render_message(
                candidate,
                batch_number,
                start_number,
                settings,
            )

        if message_length(candidate_message) > MAX_MESSAGE_LEN:
            candidate_message = _render_message(
                [job],
                batch_number,
                start_number,
                settings,
                compact=True,
            )
            if message_length(candidate_message) > MAX_MESSAGE_LEN:
                raise ValueError(
                    "A single job notification cannot fit within "
                    f"{MAX_MESSAGE_LEN} measured characters while preserving "
                    "its complete URL"
                )
            append_current()
            batches.append(NotificationBatch([job], candidate_message))
            continue

        current.append(job)

    append_current()
    return batches


def _build_message(
    jobs: list[Job],
    limit: int,
    settings: dict,
) -> str:
    """Compatibility wrapper for callers that require one message."""
    batches = _build_message_batches(jobs, limit, settings)
    if len(batches) != 1:
        raise ValueError(
            "Jobs require multiple notification batches; use "
            "_build_message_batches()"
        )
    return batches[0].message


def _fetch_adapter_inventory(
    adapter,
    company,
    notified_store: SeenStore | None = None,
) -> list[Job]:
    """Use a provider's lightweight inventory hook when it defines one."""
    inventory_method = getattr(
        type(adapter),
        "fetch_job_inventory",
        None,
    )
    if callable(inventory_method):
        return inventory_method(
            adapter,
            company,
            is_notified_url=(
                notified_store.contains_processed_url
                if notified_store is not None
                else None
            ),
        )
    return adapter.fetch_jobs(company)


def _fetch_jobs_with_recovery(
    company,
    adapter,
    recovery_store: RecoveryStore,
    recovery_settings: dict,
    *,
    include_report: bool = False,
    workday_policy: WorkdayRequestPolicy | None = None,
    notified_store: SeenStore | None = None,
):
    """
    Fetch jobs and recover stale ATS mappings.

    A company already recorded in the recovery store is known to have
    a stale provider mapping. While its recovery cooldown is active,
    skip the known-dead provider entirely.

    Once the cooldown expires, retry the configured provider first.
    If it is still stale, attempt rediscovery.
    """

    def result(jobs, report=None):
        if include_report:
            return jobs, report
        return jobs

    should_attempt, retry_at = (
        recovery_store.should_attempt(
            company.id
        )
    )

    if not should_attempt:
        print(
            f"  [STALE-COOLDOWN] "
            f"{company.name}: skipping known-stale "
            f"{company.provider.type.value} mapping — "
            f"retry after {retry_at.isoformat()}",
            file=sys.stderr,
        )

        return result(
            None,
            SimpleNamespace(
                coverage_status="skipped",
                listing_status="skipped",
                error="expected cooldown skip",
            ),
        )

    try:
        if (
            company.provider.type == ProviderType.WORKDAY
            and callable(getattr(adapter, "fetch_jobs_with_report", None))
        ):
            if notified_store is not None and isinstance(adapter, WorkdayAdapter):
                jobs, report = adapter.fetch_jobs_with_report(
                    company,
                    is_notified_url=notified_store.contains_processed_url,
                )
            else:
                jobs, report = adapter.fetch_jobs_with_report(company)
        else:
            jobs = _fetch_adapter_inventory(adapter, company, notified_store)
            report = SimpleNamespace(
                coverage_status="complete",
                listing_status="complete",
            )

        # The configured provider works again.
        recovery_store.clear(
            company.id
        )

        return result(jobs, report)

    except ProviderNotFoundError as exc:
        print(
            f"  [STALE] {company.name}: "
            f"ATS mapping appears invalid — {exc}",
            file=sys.stderr,
        )

        jobs = _recover_and_retry_fetch(
            company,
            workday_policy,
            notified_store,
        )

        if jobs is None:
            recovery_store.record_failure(
                company.id,
                base_hours=int(
                    recovery_settings.get(
                        "base_cooldown_hours",
                        6,
                    )
                ),
                max_hours=int(
                    recovery_settings.get(
                        "max_cooldown_hours",
                        72,
                    )
                ),
            )

            return result(
                None,
                SimpleNamespace(
                    coverage_status="failed",
                    listing_status="failed",
                    error="stale provider recovery failed",
                ),
            )

        recovery_store.clear(
            company.id
        )

        return result(
            jobs,
            SimpleNamespace(
                coverage_status="complete",
                listing_status="complete",
            ),
        )

    except ProviderTemporaryError as exc:
        print(
            f"  [WARN] {company.name}: "
            f"temporary ATS failure — {exc}",
            file=sys.stderr,
        )

        report = getattr(exc, "workday_report", None)
        if report is None:
            report = SimpleNamespace(
                coverage_status="failed",
                listing_status="failed",
            )
        report.error = str(exc)
        return result(None, report)

    except Exception as exc:
        print(
            f"  [WARN] {company.name}: "
            f"fetch failed — {exc}",
            file=sys.stderr,
        )

        report = getattr(exc, "workday_report", None)
        if report is not None:
            report = SimpleNamespace(
                **vars(report),
                coverage_status="failed",
                error=str(exc),
            )
            return result(None, report)

        return result(
            None,
            SimpleNamespace(
                coverage_status="failed",
                listing_status="failed",
                error=str(exc),
            ),
        )


def _recover_and_retry_fetch(
    company,
    workday_policy: WorkdayRequestPolicy | None = None,
    notified_store: SeenStore | None = None,
) -> list[Job] | None:
    """Attempt to recover from stale provider and retry fetching jobs."""
    recovered_company = _recover_stale_provider(company)

    if recovered_company is None:
        print(
            f"  [WARN] {company.name}: automatic ATS recovery failed",
            file=sys.stderr,
        )
        return None

    recovered_adapter = _ADAPTERS.get(recovered_company.provider.type)
    if (
        recovered_company.provider.type == ProviderType.WORKDAY
        and workday_policy is not None
    ):
        recovered_adapter = WorkdayAdapter(workday_policy)

    if recovered_adapter is None:
        print(
            f"  [WARN] {company.name}: recovered provider "
            f"{recovered_company.provider.type.value} "
            "has no adapter",
            file=sys.stderr,
        )
        return None

    try:
        if (
            notified_store is not None
            and isinstance(recovered_adapter, WorkdayAdapter)
        ):
            jobs, _ = recovered_adapter.fetch_jobs_with_report(
                recovered_company,
                is_notified_url=notified_store.contains_processed_url,
            )
        else:
            jobs = _fetch_adapter_inventory(
                recovered_adapter,
                recovered_company,
                notified_store,
            )
        print(
            f"  [RECOVERED] {company.name}: jobs fetched using "
            f"{recovered_company.provider.type.value}",
            file=sys.stderr,
        )
        return jobs
    except ProviderNotFoundError as exc:
        print(
            f"  [WARN] {company.name}: recovered ATS became "
            f"invalid during retry — {exc}",
            file=sys.stderr,
        )
        return None
    except ProviderTemporaryError as exc:
        print(
            f"  [WARN] {company.name}: recovered ATS had a "
            f"temporary failure — {exc}",
            file=sys.stderr,
        )
        return None
    except Exception as exc:
        print(
            f"  [WARN] {company.name}: recovered ATS fetch "
            f"failed — {exc}",
            file=sys.stderr,
        )
        return None


def _process_jobs_for_company(
    jobs,
    job_filter,
    *,
    fetch_missing_descriptions: bool = True,
    detail_queue: CompanyDetailQueue | None = None,
    fetch_detail=None,
    rejected_jobs: list[Job] | None = None,
) -> tuple[list[Job], int, int]:
    """Filter and promote jobs, returning matching jobs and counts."""
    if job_filter.career_focus is True:
        matching, direct, promoted, report = select_jobs(
            jobs,
            job_filter,
            fetch_missing_descriptions=fetch_missing_descriptions,
            detail_queue=detail_queue,
            fetch_detail=fetch_detail,
        )
        if rejected_jobs is not None:
            rejected_jobs.extend(report.rejected_jobs)
        if jobs:
            print(f"  [CAREER FOCUS] {jobs[0].company}: requests={report.detail_requests} "
                  f"cache_hits={report.cache_hits} "
                  f"budget_exhausted={report.detail_budget_exhausted} "
                  f"fetch_failures={report.description_fetch_failures} "
                  f"outcomes={dict(report.outcomes)} cooldown={report.detail_cooldown}")
        return matching, direct, promoted

    description_report = (
        DescriptionPromotionReport()
        if jobs and jobs[0].company == "Salesforce"
        else None
    )
    matching = [
        job
        for job in jobs
        if job_filter.should_include(job)
    ]

    enriched_near_misses = enrich_near_misses(
        jobs,
        job_filter,
        limit=8,
        report=description_report,
    )

    promoted = promotable_jobs(
        enriched_near_misses,
        job_filter,
    )

    direct_count = len(matching)
    matching_urls = {str(job.url) for job in matching}
    promoted_count = 0

    for job in promoted:
        if str(job.url) not in matching_urls:
            matching.append(job)
            matching_urls.add(str(job.url))
            promoted_count += 1

    if description_report is not None:
        description_report.promoted = promoted_count
        _print_diagnostic(
            "[DESCRIPTION] PROMOTION_ACCOUNTING "
            "company=salesforce "
            f"candidate_pool={description_report.candidate_pool} "
            f"shortlist={description_report.shortlist} "
            f"shortlist_limit={description_report.shortlist_limit} "
            f"requests={description_report.requests} "
            f"empty_responses={description_report.empty_responses} "
            f"no_signal_responses="
            f"{description_report.no_signal_responses} "
            f"enriched_candidates="
            f"{description_report.enriched_candidates} "
            f"strong_candidates={description_report.strong_candidates} "
            f"promoted={description_report.promoted}"
        )

    return matching, direct_count, promoted_count


def _print_company_stats(
    company,
    jobs_fetched,
    direct_count,
    promoted_count,
    total_matching,
    filter_diagnostics: FilterDiagnostics | None = None,
    elapsed_seconds: float | None = None,
    provider: str | None = None,
    skipped_notified: int = 0,
    duplicate_skipped: int = 0,
    assessed: int = 0,
    skipped_rejected: int = 0,
) -> None:
    """Print one compact result line for a company."""
    if promoted_count:
        summary = (
            f"  {company.name}: "
            f"{jobs_fetched} fetched, "
            f"{direct_count} direct + "
            f"{promoted_count} promoted = "
            f"{total_matching} matching"
        )
    else:
        summary = (
            f"  {company.name}: "
            f"{jobs_fetched} fetched, "
            f"{total_matching} matching"
        )

    if filter_diagnostics is not None:
        summary += (
            " | filter "
            f"include={filter_diagnostics.include_keyword} "
            f"excluded={filter_diagnostics.excluded_keyword} "
            f"location={filter_diagnostics.location} "
            f"seniority={filter_diagnostics.seniority}"
        )

    if skipped_notified or skipped_rejected or duplicate_skipped or assessed:
        summary += (
            " | pipeline "
            f"notified_skipped={skipped_notified} "
            f"duplicates_skipped={duplicate_skipped} "
            f"assessed={assessed} "
            f"rejected_skipped={skipped_rejected}"
        )

    if elapsed_seconds is not None and provider is not None:
        summary += f" | {elapsed_seconds:.1f}s via {provider}"

    _print_diagnostic(summary)


def _apply_coverage_report(result: CompanyRunResult, report) -> None:
    if report is None:
        return

    for name in (
        "coverage_status",
        "listing_status",
        "enrichment_candidates",
        "enrichment_attempted",
        "enrichment_resolved",
        "enrichment_unresolved",
        "enrichment_unstarted",
        "http_attempts",
        "http_retries",
        "http_429_responses_by_stage",
        "http_429_hosts",
        "deferred",
        "deferred_before_attempt",
        "deferred_after_attempt",
        "deferral_reasons",
        "failure_reasons",
        "coverage_note",
    ):
        if hasattr(report, name):
            setattr(result, name, getattr(report, name))

    if hasattr(report, "deferred") and report.deferred:
        result.coverage_note = (
            f"deferrals={report.deferred} "
            f"before_attempt={report.deferred_before_attempt} "
            f"after_attempt={report.deferred_after_attempt} "
            f"causes={report.deferral_reasons} "
            f"stop_reason={report.stop_reason}"
        )


def _send_notifications(
    store,
    notifier,
    new_jobs,
    max_jobs: int,
    settings: dict,
) -> None:
    """Send and persist one complete notification batch at a time."""
    try:
        ordered_jobs = (
            _sort_notification_jobs(
                new_jobs,
                settings,
            )
        )
        batches = _build_message_batches(
            ordered_jobs,
            max_jobs,
            settings,
        )
        print(
            f"Notification plan: {len(ordered_jobs)} unique new job(s), "
            f"{len(batches)} batch(es)."
        )

        for index, batch in enumerate(batches, 1):
            pending = len(ordered_jobs) - sum(
                len(previous.jobs)
                for previous in batches[:index - 1]
            )
            try:
                notifier.send_message(batch.message)
            except Exception as exc:
                print(
                    f"[ERROR] Delivery failed at batch {index}/{len(batches)} "
                    f"({len(batch.jobs)} job(s)); {pending} job(s) remain "
                    f"pending: {exc}",
                    file=sys.stderr,
                )
                sys.exit(1)

            try:
                store.mark_seen(batch.jobs)
            except Exception as exc:
                print(
                    f"[ERROR] State persistence failed after acknowledged "
                    f"batch {index}/{len(batches)}; {pending} job(s) remain "
                    "pending. Telegram may have accepted this batch; a "
                    f"retry can duplicate it: {exc}",
                    file=sys.stderr,
                )
                sys.exit(1)

            print(
                f"Telegram batch {index}/{len(batches)} acknowledged and "
                f"recorded ({len(batch.jobs)} job(s))."
            )
    except Exception as exc:
        print(
            f"[ERROR] Notification plan failed before delivery: {exc}",
            file=sys.stderr,
        )
        sys.exit(1)


def _run_company(
    company,
    adapter,
    job_filter: JobFilter,
    recovery_store: RecoveryStore,
    recovery_settings: dict,
    workday_policy: WorkdayRequestPolicy | None = None,
    notified_store: SeenStore | None = None,
    detail_queue: CompanyDetailQueue | None = None,
) -> CompanyRunResult:
    started = time.perf_counter()
    listing_completed = False

    result = CompanyRunResult(
        company_id=company.id,
        company_name=company.name,
        provider=(
            company.provider.type.value
        ),
    )

    try:
        jobs, report = _fetch_jobs_with_recovery(
            company,
            adapter,
            recovery_store,
            recovery_settings,
            include_report=True,
            workday_policy=workday_policy,
            notified_store=notified_store,
        )
        _apply_coverage_report(result, report)

        if jobs is None:
            result.success = False
            result.skipped = result.coverage_status == "skipped"
            result.error = getattr(report, "error", None)
            return result

        result.jobs_fetched = len(
            jobs
        )
        listing_completed = result.listing_status == "complete"
        if result.coverage_status == "failed":
            result.success = False
            result.error = getattr(report, "error", None)
            return result

        if notified_store is None:
            candidates = jobs
        else:
            (
                candidates,
                result.jobs_skipped_notified,
                result.jobs_skipped_rejected,
                result.duplicate_jobs_skipped,
            ) = notified_store.filter_unprocessed_with_counts(jobs)
        result.jobs_assessed = len(candidates)

        enrich_method = getattr(type(adapter), "enrich_jobs", None)
        uses_provider_enrichment = False
        if candidates and callable(enrich_method):
            enrichment_candidates = (
                candidate_jobs(
                    candidates,
                    job_filter,
                    require_location=getattr(
                        type(adapter),
                        "inventory_has_location",
                        True,
                    ),
                )
                if job_filter.career_focus
                else (
                    candidates
                    if not getattr(
                        type(adapter),
                        "inventory_has_location",
                        True,
                    )
                    else []
                )
            )
            if enrichment_candidates:
                enriched = enrich_method(
                    adapter,
                    enrichment_candidates,
                    company,
                )
                uses_provider_enrichment = True
            else:
                enriched = []
            enriched_by_url = {
                str(job.url): job
                for job in enriched
            }
            candidates = [
                enriched_by_url.get(str(job.url), job)
                for job in candidates
            ]

        description_fetch = getattr(type(adapter), "description_fetch", "page")
        (
            matching,
            direct_count,
            promoted_count,
        ) = _process_jobs_for_company(
            candidates,
            job_filter,
            fetch_missing_descriptions=(
                not uses_provider_enrichment and description_fetch != "none"
            ),
            fetch_detail=(
                lambda job, remaining: adapter.fetch_description(company, job, remaining)
            ) if description_fetch == "provider" else None,
            detail_queue=detail_queue,
            rejected_jobs=result.rejected_jobs,
        )

        result.matching = matching
        rejected_keys = {hcltech_seen_key(str(job.url)) for job in result.rejected_jobs}
        result.unrejected_urls = {
            str(job.url) for job in candidates
            if hcltech_seen_key(str(job.url)) not in rejected_keys
        }
        result.direct_count = (
            direct_count
        )
        result.promoted_count = (
            promoted_count
        )
        result.filter_diagnostics = job_filter.diagnose(
            candidates,
            sample_limit=2,
        )

        return result

    except Exception as exc:
        result.success = False
        result.skipped = False
        result.coverage_status = "failed"
        if not listing_completed:
            result.listing_status = "failed"
        result.error = (
            f"{type(exc).__name__}: {exc}"
        )

        print(
            f"  [WARN] {company.name}: "
            f"worker failed — {exc}",
            file=sys.stderr,
        )

        return result

    finally:
        result.elapsed_seconds = (
            time.perf_counter()
            - started
        )


def _print_performance_summary(
    results: list[CompanyRunResult],
    total_seconds: float,
    top_n: int,
) -> None:
    complete = [
        result for result in results
        if result.success and result.coverage_status == "complete"
    ]
    partial = [
        result for result in results
        if result.success and result.coverage_status == "partial"
    ]
    skipped = [
        result for result in results
        if result.skipped or result.coverage_status == "skipped"
    ]
    classified_ids = {
        id(result) for result in complete + partial + skipped
    }
    failed_coverage = [
        result for result in results
        if id(result) not in classified_ids
    ]
    successful = complete + partial

    jobs_fetched = sum(
        result.jobs_fetched
        for result in successful
    )

    matching = sum(
        len(result.matching)
        for result in successful
    )

    slowest = sorted(
        results,
        key=lambda item: (
            item.elapsed_seconds
        ),
        reverse=True,
    )[:top_n]

    print()
    print("Performance")
    print("-----------")

    print(
        f"Companies processed : "
        f"{len(results)}"
    )

    print(
        f"Successful          : "
        f"{len(successful)}"
    )

    print(f"Complete            : {len(complete)}")
    print(f"Partial enrichment  : {len(partial)}")
    print(f"Failed              : {len(failed_coverage)}")
    print(f"Skipped cooldown    : {len(skipped)}")
    print(
        "Tracked HTTP attempts/retries (Workday fetch paths only): "
        f"{sum(result.http_attempts for result in results)}/"
        f"{sum(result.http_retries for result in results)}"
    )
    print(
        "  Scope: Workday listing/pagination and detail requests, "
        "including failed attempts and retries."
    )
    print(
        "  Excludes other providers, validation/recovery requests, "
        "description enrichment, and Telegram delivery."
    )

    print(
        f"Jobs fetched        : "
        f"{jobs_fetched}"
    )

    print(
        f"Matching            : "
        f"{matching}"
    )

    print(
        f"Total runtime       : "
        f"{total_seconds:.1f}s"
    )

    print()
    print("Slowest companies:")

    for index, result in enumerate(
        slowest,
        1,
    ):
        status = result.coverage_status

        print(
            f"{index:>2}. "
            f"{result.company_name:<28} "
            f"{result.elapsed_seconds:>7.1f}s "
            f"{result.jobs_fetched:>6} jobs "
            f"[{result.provider}, {status}]"
        )
        if result.coverage_note:
            print(f"    [COVERAGE] {result.coverage_note}")

    _print_workday_health_summary(results)


def _positive_diagnostic_count(value) -> int:
    return (
        value
        if isinstance(value, int)
        and not isinstance(value, bool)
        and value > 0
        else 0
    )


def _workday_health_line(results: list[CompanyRunResult]) -> str:
    workday_results = [
        result
        for result in results
        if str(getattr(result, "provider", "")).casefold() == "workday"
        and not getattr(result, "skipped", False)
        and getattr(result, "coverage_status", None) != "skipped"
    ]

    complete = sum(
        result.coverage_status == "complete"
        for result in workday_results
    )
    partial = sum(
        result.coverage_status == "partial"
        for result in workday_results
    )
    failed = sum(
        result.coverage_status not in {"complete", "partial"}
        for result in workday_results
    )

    known_stages = (
        "initial_listing",
        "pagination",
        "detail_enrichment",
    )
    stage_responses = {
        stage: 0
        for stage in (*known_stages, "unknown")
    }
    stage_companies = {
        stage: 0
        for stage in (*known_stages, "unknown")
    }
    affected_hosts: set[str] = set()
    http_429_companies = 0
    unknown_host_429_companies = 0
    other_failures = 0

    for result in workday_results:
        raw_stages = getattr(
            result,
            "http_429_responses_by_stage",
            {},
        )
        if not isinstance(raw_stages, dict):
            raw_stages = {}

        result_stages: set[str] = set()
        for raw_stage, raw_count in raw_stages.items():
            count = _positive_diagnostic_count(raw_count)
            if not count:
                continue
            stage = (
                raw_stage
                if raw_stage in known_stages
                else "unknown"
            )
            stage_responses[stage] += count
            result_stages.add(stage)

        for stage in result_stages:
            stage_companies[stage] += 1

        result_hosts = getattr(result, "http_429_hosts", set())
        observed_hosts = {
            host.strip()
            for host in (
                result_hosts
                if isinstance(result_hosts, (set, list, tuple))
                else []
            )
            if isinstance(host, str) and host.strip()
        }
        affected_hosts.update(observed_hosts)

        failure_reasons = getattr(result, "failure_reasons", {})
        has_status_only_429 = (
            isinstance(failure_reasons, dict)
            and any(
                str(reason).casefold().endswith("rate_limit/429")
                and _positive_diagnostic_count(count)
                for reason, count in failure_reasons.items()
            )
        )
        if has_status_only_429 and not result_stages:
            stage_companies["unknown"] += 1
            result_stages.add("unknown")

        has_non_429_failure = (
            isinstance(failure_reasons, dict)
            and any(
                _positive_diagnostic_count(count)
                and not str(reason).casefold().endswith("rate_limit/429")
                for reason, count in failure_reasons.items()
            )
        )
        has_429 = bool(result_stages)
        if has_429:
            http_429_companies += 1
            if not observed_hosts:
                unknown_host_429_companies += 1
        if has_non_429_failure or (
            not has_429
            and result.coverage_status not in {"complete", "partial"}
        ):
            other_failures += 1

    http_429_responses = sum(stage_responses.values())
    host_count = len(affected_hosts)

    if not workday_results:
        classification = "no_workday_attempts"
    elif host_count >= _WORKDAY_MULTI_HOST_RATE_LIMIT_THRESHOLD:
        classification = "multi_host_rate_limit"
    elif http_429_companies:
        classification = "rate_limited"
    elif partial:
        classification = "partial_coverage"
    elif failed:
        classification = "degraded"
    else:
        classification = "healthy"

    hosts = (
        ",".join(sorted(affected_hosts))
        if affected_hosts
        else "unknown" if http_429_companies else "none"
    )

    return (
        "[WORKDAY-HEALTH] "
        f"classification={classification} "
        f"attempted_companies={len(workday_results)} "
        f"complete_companies={complete} "
        f"partial_companies={partial} "
        f"failed_companies={failed} "
        f"http_429_companies={http_429_companies} "
        f"http_429_responses={http_429_responses} "
        f"initial_listing_429_companies={stage_companies['initial_listing']} "
        f"initial_listing_429_responses={stage_responses['initial_listing']} "
        f"later_pagination_429_companies={stage_companies['pagination']} "
        f"later_pagination_429_responses={stage_responses['pagination']} "
        f"detail_enrichment_429_companies="
        f"{stage_companies['detail_enrichment']} "
        f"detail_enrichment_429_responses="
        f"{stage_responses['detail_enrichment']} "
        f"unknown_stage_429_companies={stage_companies['unknown']} "
        f"unknown_stage_429_responses={stage_responses['unknown']} "
        f"affected_host_count={host_count} "
        f"affected_hosts={hosts} "
        f"multi_host_threshold="
        f"{_WORKDAY_MULTI_HOST_RATE_LIMIT_THRESHOLD} "
        f"unknown_host_429_companies={unknown_host_429_companies} "
        f"other_failure_companies={other_failures}"
    )


def _print_workday_health_summary(
    results: list[CompanyRunResult],
) -> None:
    try:
        line = _workday_health_line(results)
    except Exception as exc:
        _print_diagnostic(
            "[WORKDAY-HEALTH] classification=unavailable "
            f"diagnostic_error={type(exc).__name__}",
            file=sys.stderr,
        )
        return
    _print_diagnostic(line)


def _record_selection_diagnostics(
    results: list[CompanyRunResult],
    store: SeenStore,
    new_jobs: list[Job],
) -> None:
    planned_urls = {str(job.url) for job in new_jobs}
    attributed_urls: set[str] = set()
    attributed_new_urls: set[str] = set()

    for result in results:
        if not result.success:
            continue

        urls = list(dict.fromkeys(str(job.url) for job in result.matching))
        result.unique_matching_urls = len(urls)
        result.duplicate_matching_records = (
            len(result.matching) - result.unique_matching_urls
        )
        result.seen_urls = sum(store.contains_url(url) for url in urls)

        for url in urls:
            if url in attributed_urls:
                result.cross_company_duplicate_urls += 1
            else:
                attributed_urls.add(url)

            if store.contains_url(url) or url not in planned_urls:
                continue
            if url in attributed_new_urls:
                result.duplicate_suppressed_urls += 1
                continue
            attributed_new_urls.add(url)
            result.new_unique_urls += 1


def _persist_rejections(results: list[CompanyRunResult], store: SeenStore) -> None:
    successful = [result for result in results if result.success]
    protected = {
        hcltech_seen_key(url)
        for result in successful
        for url in result.unrejected_urls
    }
    protected.update(
        hcltech_seen_key(str(job.url))
        for result in successful
        for job in result.matching
    )
    rejected = [
        job for result in successful for job in result.rejected_jobs
        if hcltech_seen_key(str(job.url)) not in protected
    ]
    store.mark_rejected(rejected)
    print(f"Confirmed rejections recorded: {len({hcltech_seen_key(str(job.url)) for job in rejected})}")


def _print_selection_summary(
    results: list[CompanyRunResult],
    all_matching: list[Job],
    store: SeenStore,
) -> None:
    successful = [result for result in results if result.success]
    unique_urls = {str(job.url) for job in all_matching}
    print(
        f"  [SELECTION] matching_records={len(all_matching)} "
        f"unique_matching_urls={len(unique_urls)} "
        f"company_unique_matching_urls="
        f"{sum(result.unique_matching_urls for result in successful)} "
        f"seen_urls={sum(store.contains_url(url) for url in unique_urls)} "
        f"company_seen_urls={sum(result.seen_urls for result in successful)} "
        f"new_unique_urls={sum(result.new_unique_urls for result in successful)} "
        f"within_company_duplicates="
        f"{sum(result.duplicate_matching_records for result in successful)} "
        f"cross_company_duplicate_urls="
        f"{sum(result.cross_company_duplicate_urls for result in successful)} "
        f"cross_company_duplicates_suppressed="
        f"{sum(result.duplicate_suppressed_urls for result in successful)}"
    )


def main() -> None:
    run_started = time.perf_counter()

    settings = _settings()
    max_jobs = _max_jobs(settings)
    workday_policy = WorkdayRequestPolicy.from_settings(
        settings.get("workday")
    )

    registry = load_registry()

    job_filter = JobFilter(career_focus=True)

    store = SeenStore(
        _SEEN_FILE
    )

    recovery_store = RecoveryStore(
        _RECOVERY_FILE
    )

    detail_queue = DetailQueue(_SEEN_FILE.with_name("detail_queue.json"))
    notifier = TelegramNotifier()

    recovery_settings = settings.get(
        "recovery",
        {},
    )

    max_workers = _max_workers(
        settings
    )

    companies = []

    for company in registry.companies:
        if not company.enabled:
            continue

        adapter = _ADAPTERS.get(
            company.provider.type
        )

        if adapter is None:
            continue
        if company.provider.type == ProviderType.WORKDAY:
            candidate_classifier = None
            if company.id == "salesforce":
                candidate_classifier = lambda title: (
                    classify_workday_candidate_title(
                        title,
                        job_filter,
                    )
                )
            adapter = WorkdayAdapter(
                workday_policy,
                candidate_classifier=candidate_classifier,
            )

        companies.append(
            (
                company,
                adapter,
            )
        )

    print()
    print(
        f"Processing "
        f"{len(companies)} companies "
        f"with {max_workers} workers..."
    )
    print()

    results: list[
        CompanyRunResult
    ] = []

    with ThreadPoolExecutor(
        max_workers=max_workers
    ) as executor:

        future_map = {
            executor.submit(
                _run_company,
                company,
                adapter,
                job_filter,
                recovery_store,
                recovery_settings,
                workday_policy,
                store,
                detail_queue.company(company.id),
            ): company
            for company, adapter
            in companies
        }

        for future in as_completed(
            future_map
        ):
            company = future_map[
                future
            ]

            try:
                result = future.result()

            except Exception as exc:
                print(
                    f"  [WARN] "
                    f"{company.name}: "
                    f"unexpected worker "
                    f"failure — {exc}",
                    file=sys.stderr,
                )
                result = CompanyRunResult(
                    company_id=company.id,
                    company_name=company.name,
                    provider=company.provider.type.value,
                    success=False,
                    coverage_status="failed",
                    listing_status="failed",
                    error=f"{type(exc).__name__}: {exc}",
                )

            results.append(
                result
            )

            if not result.success:
                continue

            _print_company_stats(
                company,
                result.jobs_fetched,
                result.direct_count,
                result.promoted_count,
                len(result.matching),
                result.filter_diagnostics,
                result.elapsed_seconds,
                result.provider,
                result.jobs_skipped_notified,
                result.duplicate_jobs_skipped,
                result.jobs_assessed,
                skipped_rejected=result.jobs_skipped_rejected,
            )

            if result.coverage_status == "partial":
                print(
                    f"    [COVERAGE] partial enrichment: "
                    f"resolved={result.enrichment_resolved}/"
                    f"{result.enrichment_candidates} "
                    f"unresolved={result.enrichment_unresolved} "
                    f"unstarted={result.enrichment_unstarted}"
                )

    detail_queue.save()

    order = {
        company.id: index
        for index, (
            company,
            _,
        ) in enumerate(companies)
    }

    results.sort(
        key=lambda result: order.get(
            result.company_id,
            10**9,
        )
    )

    all_matching = [
        job
        for result in results
        if result.success
        for job in result.matching
    ]

    _persist_rejections(results, store)

    new_jobs = store.filter_new(
        all_matching
    )
    _record_selection_diagnostics(
        results,
        store,
        new_jobs,
    )

    _print_selection_summary(results, all_matching, store)

    total_seconds = (
        time.perf_counter()
        - run_started
    )

    print()
    print(
        f"  Matching : "
        f"{len(all_matching)}"
    )
    print(
        f"  New      : "
        f"{len(new_jobs)}"
    )

    _print_performance_summary(
        results,
        total_seconds,
        _performance_top_n(
            settings
        ),
    )

    print()

    if not new_jobs:
        print(
            "No unseen matching URLs remained among successfully processed "
            "companies; no notification was planned."
        )
        partial = [
            result for result in results
            if result.success and result.coverage_status == "partial"
        ]
        failed = [
            result for result in results
            if not result.skipped
            and result.coverage_status != "skipped"
            and result not in partial
            and not (
                result.success
                and result.coverage_status == "complete"
            )
        ]
        if partial or failed:
            print(
                "Coverage warning: "
                f"failed={len(failed)} partial={len(partial)}."
            )
            for result in failed + partial:
                detail = result.error or result.coverage_note
                if detail:
                    print(
                        f"  {result.company_name}: "
                        f"{result.coverage_status} — {detail}"
                    )
        return

    _send_notifications(
        store,
        notifier,
        new_jobs,
        max_jobs,
        settings,
    )


if __name__ == "__main__":
    main()
