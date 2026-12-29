"""Company-independent alert selection and technology evidence."""

from collections import Counter
from dataclasses import dataclass, field
import json
import re
from urllib.parse import urlsplit
from typing import TYPE_CHECKING, Callable

import requests

from models import Job
from src.description_diagnostics import _strip_html
from src.detail_queue import CompanyDetailQueue

if TYPE_CHECKING:
    from src.filters import JobFilter

TECH = {
    "Java": r"java",
    "Spring Boot": r"spring[ -]?boot",
    "Angular": r"angular(?:js)?",
    "React": r"react(?:[. ]?js)?(?!\s+to\b)",
    "Python": r"python",
    "Django": r"django",
    "FastAPI": r"fastapi",
    "Flask": r"flask",
    "TypeScript": r"typescript",
    "AWS": r"aws|amazon web services",
    "Azure": r"azure",
    "GCP": r"gcp|google cloud(?: platform)?",
    "Kubernetes": r"kubernetes",
    "Terraform": r"terraform",
    ".NET": r"(?:asp|vb)?\.net",
    "C#": r"c\#",
}
TECH_PATTERNS = {
    name: re.compile(r"(?<![\w#])(?:" + pattern + r")(?![\w#])", re.I)
    for name, pattern in TECH.items()
}
# Spring Boot is a Java framework, so it is Java evidence even when the
# posting never names the language.
JAVA_EVIDENCE = {"Java", "Spring Boot"}
FRONTEND = {"Angular", "React"}
CLOUD = {"AWS", "Azure", "GCP", "Kubernetes", "Terraform"}
FULL_STACK = re.compile(r"\bfull[\s-]*stack\b", re.I)
ROLE = re.compile(
    r"\b(?:engineer(?:ing)?|developer|development|sde|full[ -]*stack|"
    r"devops|sre|computer scientist|programmer)\b", re.I
)
CLOUD_ROLE = re.compile(r"\b(?:cloud|platform|devops|sre|site reliability)\b", re.I)
YEARS = re.compile(
    r"(?<![\w.])(?P<minimum>\d{1,2}(?:\.\d+)?)\s*"
    r"(?:\+|(?:[-–—]|\bto\b)\s*\d{1,2}(?:\.\d+)?)?\s*"
    r"years?\s*(?:\(s\))?|(?<![\w.])(?P<short>\d{1,2})\+?\s*yrs?\b",
    re.I,
)
OPTIONAL = re.compile(r"\b(?:preferred|nice to have|desirable|bonus|good to have)\b", re.I)
REQUIRED = re.compile(r"\b(?:required|requirements|must have|mandatory|minimum|basic qualifications)\b", re.I)
EXPERIENCE = re.compile(
    r"\b(?:experience|minimum|hands-on|applied|relevant|professional|required)\b",
    re.I,
)
# Sentences about the employer's own history ("we have 25 years of experience
# serving clients") are not candidate requirements.
ORGANIZATION_HISTORY = re.compile(
    r"\b(?:we|we've|we're|our|founded|established|legacy|heritage|track record)\b"
    r"|\b(?:company|firm|organi[sz]ation|group|bank)\s+(?:has|have|with|brings)\b",
    re.I,
)
CANDIDATE_REQUIREMENT = re.compile(
    r"\b(?:you|your|candidates?|applicants?|someone|individual|ideal|"
    r"looking for|seeking|require[sd]?|requirements?|must|minimum|at least|"
    r"qualifications?)\b",
    re.I,
)
WORKDAY = re.compile(r"(?P<tenant>[\w-]+)\.wd\d+\.myworkdayjobs\.com")
SMARTRECRUITERS = re.compile(r"(?:www\.)?jobs\.smartrecruiters\.com", re.I)
DETAIL_LIMIT = 5
DETAIL_TIMEOUT = (2, 3)
MAX_BYTES = 250_000


@dataclass
class FocusReport:
    detail_requests: int = 0
    cache_hits: int = 0
    detail_budget_exhausted: int = 0
    detail_cooldown: int = 0
    description_fetch_failures: int = 0
    outcomes: Counter = field(default_factory=Counter)
    rejected_jobs: list[Job] = field(default_factory=list)


def _plain(text: str) -> str:
    # Preserve requirements and preferred-skills sections for experience parsing.
    lines = re.split(r"\n|</(?:p|li|div|h[1-6])>|<br\s*/?>", text[:MAX_BYTES], flags=re.I)
    return "\n".join(filter(None, map(_strip_html, lines)))


def minimum_required_years(title: str, description: str) -> float | None:
    values = [float(m["minimum"] or m["short"]) for m in YEARS.finditer(title)]
    optional_section = False
    for line in re.split(r"\n|;|(?<=[.!?])\s+", description):
        if REQUIRED.search(line) and not OPTIONAL.search(line):
            optional_section = False
        elif OPTIONAL.search(line) and not YEARS.search(line):
            optional_section = True
        if optional_section or OPTIONAL.search(line):
            continue
        if re.search(r"\byears?\s+(?:of\s+)?(?:full[ -]time\s+)?education\b", line, re.I):
            continue
        if not EXPERIENCE.search(line):
            continue
        if ORGANIZATION_HISTORY.search(line) and not CANDIDATE_REQUIREMENT.search(line):
            continue
        # Degree or experience is an alternative route.
        if re.search(r"\b(?:degree|bachelor|master)\b.{0,100}\bor\b", line, re.I):
            continue
        values.extend(float(m["minimum"] or m["short"]) for m in YEARS.finditer(line))
    return max(values, default=None)


def _tags(text: str) -> list[str]:
    return [name for name, pattern in TECH_PATTERNS.items() if pattern.search(text)]


def assess(job: Job, description: str | None) -> tuple[Job | None, str]:
    title_tags = set(_tags(job.title))
    text = _plain(description) if description else ""
    tags = _tags(job.title + "\n" + text)
    found = set(tags)
    # A technology named in the title is positive evidence on its own. Requiring
    # a description to confirm a title-tagged Java role can drop genuine jobs
    # when an ATS page does not expose its description.
    explicit_java = bool(JAVA_EVIDENCE & title_tags)
    described_java = bool(JAVA_EVIDENCE & found)
    java_full_stack = explicit_java or (
        described_java and (FRONTEND & found or FULL_STACK.search(text))
    )
    if java_full_stack:
        rank = 0
    elif described_java:
        # Description-confirmed Java backend role without frontend evidence.
        rank = 1
    elif FULL_STACK.search(job.title):
        # Preserve explicit full-stack roles when ATS descriptions are absent
        # or only expose a generic excerpt. Technology fit remains unverified.
        rank = 1
    elif (
        "Python" in found or "React" in found
        or (CLOUD & found and CLOUD_ROLE.search(job.title))
    ):
        rank = 1
    else:
        return None, "stack_unconfirmed"

    years = minimum_required_years(job.title, text)
    source_years = job.source_minimum_years
    conflict = (
        source_years is not None and years is not None
        and (source_years > 5) != (years > 5)
    )
    if conflict:
        years = None
    elif source_years is not None:
        years = max(years, source_years) if years is not None else source_years
    if years is not None and years > 5:
        return None, "over_5"
    return job.model_copy(update={
        "tech_tags": tags, "minimum_years": years, "focus_rank": rank,
    }), ("experience_conflict" if conflict else
         "included" if years is not None else "experience_unverified")


def _fetch_description(job: Job) -> str | None:
    url = urlsplit(str(job.url))
    workday = WORKDAY.fullmatch(url.hostname or "")
    path = re.fullmatch(r"/(?:[a-z]{2}-[A-Z]{2}/)?([^/]+)(/job/.+)", url.path)
    smartrecruiters = SMARTRECRUITERS.fullmatch(url.hostname or "")
    smartrecruiters_path = re.fullmatch(
        r"/([^/]+)/(?P<posting_id>\d+)(?:-[^/]*)?/?",
        url.path,
    )
    if workday and path:
        target = f"https://{url.hostname}/wday/cxs/{workday['tenant']}/{path[1]}{path[2]}"
    elif smartrecruiters and smartrecruiters_path:
        company_identifier = smartrecruiters_path[1]
        posting_id = smartrecruiters_path["posting_id"]
        target = (
            "https://api.smartrecruiters.com/v1/companies/"
            f"{company_identifier}/postings/{posting_id}"
        )
    else:
        target = str(job.url)
    try:
        request_kwargs = {
            "timeout": DETAIL_TIMEOUT,
            "stream": True,
        }
        if smartrecruiters and smartrecruiters_path:
            request_kwargs["headers"] = {"Accept": "application/json"}
        with requests.get(target, **request_kwargs) as response:
            response.raise_for_status()
            data = bytearray()
            for chunk in response.iter_content(chunk_size=16_384):
                data.extend(chunk[:MAX_BYTES - len(data)])
                if len(data) >= MAX_BYTES:
                    break
            body = bytes(data)
            if workday and path:
                info = json.loads(body).get("jobPostingInfo", {})
                return info.get("jobDescription") if info.get("canApply") is not False else None
            if smartrecruiters and smartrecruiters_path:
                detail = json.loads(body)
                if not isinstance(detail, dict):
                    return None
                job_ad = detail.get("jobAd") or {}
                if not isinstance(job_ad, dict):
                    return None
                sections = job_ad.get("sections") or {}
                if not isinstance(sections, dict):
                    return None
                return "\n".join(
                    f"{section.get('title', '')}\n{section.get('text', '')}"
                    for section in sections.values()
                    if isinstance(section, dict) and section.get("text")
                ) or None
            # Use the posting description when the page exposes a JobPosting record.
            for script in re.findall(
                rb'<script\b[^>]*type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
                body, re.I | re.S,
            ):
                try:
                    record = json.loads(script)
                except ValueError:
                    continue
                nodes = record if isinstance(record, list) else [record]
                for node in nodes:
                    if isinstance(node, dict) and node.get("@type") == "JobPosting":
                        return node.get("description")
            return None
    except (requests.RequestException, OSError, ValueError):
        return None


def _title_rejection(
    title: str,
    role_designation: str | None,
    job_filter: "JobFilter",
) -> str | None:
    if not (
        ROLE.search(title)
        or (role_designation and (
            ROLE.search(role_designation)
            or (
                re.search(r"\b(?:consultant|technologist)\b", title, re.I)
                and set(_tags(title)) & (JAVA_EVIDENCE | {"Python", "React"})
            )
        ))
    ):
        return (
            "title_unverified"
            if not title.strip() or title.strip().casefold() in {"unknown", "n/a"}
            else "role"
        )
    if not job_filter._exclude_keyword_match(title):
        return "excluded"
    if not job_filter._seniority_match(title):
        return "seniority"
    return None


def classify_workday_candidate_title(
    title: object,
    job_filter: "JobFilter",
) -> str:
    """Classify a Workday title before location enrichment.

    Uses the same title rules as selection, so enrichment is skipped only
    for titles that selection would reject regardless of location.
    """
    if not isinstance(title, str) or not title.strip():
        return "unknown"
    if _title_rejection(title, None, job_filter) is not None:
        return "selection_inert"
    if _tags(title) or FULL_STACK.search(title):
        return "direct_title_possible"
    return "description_promotion_possible"


def _preliminary_rejection(
    job: Job,
    job_filter: "JobFilter",
    *,
    require_location: bool = True,
) -> str | None:
    reason = _title_rejection(job.title, job.role_designation, job_filter)
    if reason is not None:
        return reason
    if require_location and not job_filter._location_match(job.location):
        location = job.location.strip()
        if (
            job.location_unresolved
            or not location
            or re.search(
                r"\b(?:unknown|unspecified|unavailable|multiple|various|"
                r"worldwide|global|tbd|not specified|not available|"
                r"not disclosed)\b|\bn/?a\b|^\d+\s+locations?\s*$",
                location,
                re.I,
            )
        ):
            return "location_unverified"
        return "location"
    return None


def _partition_candidates(
    jobs: list[Job],
    job_filter: "JobFilter",
    *,
    require_location: bool = True,
) -> tuple[list[Job], list[Job]]:
    candidates = []
    rejected = []
    for job in jobs:
        reason = _preliminary_rejection(
            job, job_filter, require_location=require_location,
        )
        if reason is None:
            candidates.append(job)
        elif reason in {"role", "excluded", "seniority", "location"}:
            rejected.append(job)
    candidates.sort(key=lambda job: (
        not ("Java" in _tags(job.title) and FULL_STACK.search(job.title)),
        not bool(_tags(job.title)),
    ))
    return candidates, rejected


def candidate_jobs(
    jobs: list[Job],
    job_filter: "JobFilter",
    *,
    require_location: bool = True,
) -> list[Job]:
    """Return ordered role candidates that may need provider detail."""
    candidates, _ = _partition_candidates(
        jobs, job_filter, require_location=require_location,
    )
    return candidates


def select_jobs(
    jobs: list[Job],
    job_filter: "JobFilter",
    *,
    fetch_missing_descriptions: bool = True,
    detail_queue: CompanyDetailQueue | None = None,
    fetch_detail: Callable[[Job, int], tuple[str | None, int, float]] | None = None,
) -> tuple[list[Job], int, int, FocusReport]:
    report = FocusReport()
    candidates, report.rejected_jobs = _partition_candidates(jobs, job_filter)
    scheduled = (
        detail_queue.select([str(job.url) for job in candidates if not job.description], DETAIL_LIMIT)
        if detail_queue is not None and fetch_missing_descriptions else None
    )
    cache: dict[str, str | None] = {}
    matching = []
    direct = 0
    for job in candidates:
        key = str(job.url)
        description = job.description
        description_incomplete = job.description_incomplete
        fetched_now = False
        retry_after = 0.0
        if not description and fetch_missing_descriptions:
            if key in cache:
                report.cache_hits += 1
                description = cache[key]
                if description:
                    description_incomplete = False
            elif report.detail_requests < DETAIL_LIMIT and (scheduled is None or key in scheduled):
                if fetch_detail is None:
                    description, attempts = _fetch_description(job), 1
                else:
                    description, attempts, retry_after = fetch_detail(
                        job, DETAIL_LIMIT - report.detail_requests,
                    )
                report.detail_requests += attempts
                cache[key] = description
                fetched_now = True
                if description:
                    description_incomplete = False
                if not description:
                    report.description_fetch_failures += 1
            elif detail_queue is not None and detail_queue.cooling_down(key):
                report.detail_cooldown += 1
            else:
                report.detail_budget_exhausted += 1
        if not description:
            report.outcomes["description_unavailable"] += 1
        enriched, reason = assess(job, description)
        if detail_queue is not None:
            if fetched_now:
                detail_queue.record(
                    key,
                    fetched=bool(description),
                    over_limit=reason == "over_5",
                    matched=enriched is not None,
                    retry_after=retry_after,
                )
            if not description and detail_queue.recent_over_limit(key):
                enriched, reason = None, "over_5"
        report.outcomes[reason] += 1
        if enriched is not None:
            matching.append(enriched)
            direct += job_filter.should_include(job)
        elif reason == "over_5" or (
            reason == "stack_unconfirmed" and not description_incomplete
            and description and _plain(description).strip()
        ):
            report.rejected_jobs.append(job)
    return matching, direct, len(matching) - direct, report
