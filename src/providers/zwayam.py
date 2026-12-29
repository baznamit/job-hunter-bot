"""Zwayam careers-site adapter (public candidate search API).

Verified with CRISIL (https://career.crisil.com/crisil/), an Angular single
page application whose listing is served by ``POST {base}/jobs/search``.
Job detail pages are SPA shells without server-rendered markup or JSON-LD, so
description evidence is derived from the structured fields in the listing.
"""

from __future__ import annotations

import base64
import json
import re
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from urllib.parse import quote, urlsplit

import requests

from models import Job
from models.company import Company

from .base import ProviderAdapter
from .exceptions import ProviderTemporaryError

_TIMEOUT = (10, 30)
_DEFAULT_PAGE_SIZE = 10
_DEFAULT_MAX_PAGES = 100
_PACING_SECONDS = 0.3
_RETRY_DELAY_SECONDS = 5.0
_MAX_ATTEMPTS = 2
_SLUG = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")
_BROWSER_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/150.0.0.0 Safari/537.36"
)
_WHITESPACE = re.compile(r"\s+")
_LOCATION_SEPARATOR = re.compile(r"\s*/\s*")


class _InventoryDrift(RuntimeError):
    """The inventory changed while it was being paginated."""


@dataclass(frozen=True)
class _Settings:
    api_url: str
    company_id: str
    company_token: str
    domain: str
    public_base_url: str
    origin: str
    page_size: int
    max_pages: int


class ZwayamAdapter(ProviderAdapter):
    provider_name = "Zwayam"
    description_fetch = "page"

    def __init__(
        self,
        *,
        sleeper=time.sleep,
        pacing_seconds: float = _PACING_SECONDS,
        retry_delay_seconds: float = _RETRY_DELAY_SECONDS,
    ) -> None:
        self._sleep = sleeper
        self._pacing_seconds = pacing_seconds
        self._retry_delay_seconds = retry_delay_seconds

    @staticmethod
    def _text(value) -> str:
        if value is None or isinstance(value, (bool, dict, list)):
            return ""
        return _WHITESPACE.sub(" ", str(value)).strip()

    @classmethod
    def _positive_int(cls, value, default: int, name: str, company: Company) -> int:
        if value is None:
            return default
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise ValueError(f"{company.name}: {name} must be a positive integer")
        return value

    @classmethod
    def _settings(cls, company: Company) -> _Settings:
        config = company.provider.config
        extras = config.model_extra or {}

        base_url = cls._text(config.base_url).rstrip("/")
        company_id = cls._text(config.company_identifier)
        domain = cls._text(extras.get("domain"))
        public_base_url = cls._text(config.public_base_url).rstrip("/")

        missing = [
            name
            for name, value in (
                ("base_url", base_url),
                ("company_identifier", company_id),
                ("domain", domain),
                ("public_base_url", public_base_url),
            )
            if not value
        ]
        if missing:
            raise ValueError(
                f"{company.name}: Zwayam provider is missing config "
                f"fields: {', '.join(missing)}"
            )
        if not company_id.isdigit():
            raise ValueError(
                f"{company.name}: Zwayam company_identifier must be numeric"
            )

        for name, url in (("base_url", base_url), ("public_base_url", public_base_url)):
            parts = urlsplit(url)
            if parts.scheme != "https" or not parts.hostname:
                raise ValueError(f"{company.name}: Zwayam {name} must be https")

        public = urlsplit(public_base_url)
        return _Settings(
            api_url=f"{base_url}/jobs/search",
            company_id=company_id,
            company_token=base64.b64encode(company_id.encode("ascii")).decode("ascii"),
            domain=domain,
            public_base_url=public_base_url,
            origin=f"{public.scheme}://{public.netloc}",
            page_size=cls._positive_int(
                config.page_size, _DEFAULT_PAGE_SIZE, "page_size", company
            ),
            max_pages=cls._positive_int(
                config.max_pages, _DEFAULT_MAX_PAGES, "max_pages", company
            ),
        )

    @staticmethod
    def _headers(settings: _Settings) -> dict[str, str]:
        # The portal sits behind Akamai bot management, which silently
        # stalls clients that identify as scripts (verified from GitHub
        # Actions: default and JobHunterBot user agents time out, a browser
        # user agent is served in ~1s). Mirror the portal's own XHR headers.
        return {
            "User-Agent": _BROWSER_USER_AGENT,
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "en-US,en;q=0.9",
            "Origin": settings.origin,
            "Referer": settings.public_base_url + "/",
            "Sec-Fetch-Dest": "empty",
            "Sec-Fetch-Mode": "cors",
            "Sec-Fetch-Site": "cross-site",
        }

    def _post_page(
        self,
        session: requests.Session,
        company: Company,
        settings: _Settings,
        offset: int,
    ) -> dict:
        filter_criteria = json.dumps(
            {
                "paginationStartNo": offset,
                "selectedCall": "sort",
                "sortCriteria": {"name": "modifiedDate", "isAscending": False},
                "anyOfTheseWords": "",
            },
            separators=(",", ":"),
        )
        try:
            response = session.post(
                settings.api_url,
                files={
                    "filterCri": (None, filter_criteria),
                    "domain": (None, settings.domain),
                    "companyId": (None, settings.company_token),
                },
                timeout=_TIMEOUT,
            )
        except (requests.Timeout, requests.ConnectionError) as exc:
            category = (
                "timeout"
                if isinstance(exc, requests.Timeout)
                else "connection_error"
            )
            raise ProviderTemporaryError(
                company=company.name,
                provider=self.provider_name,
                message=(
                    f"{category.upper()} offset={offset} "
                    f"endpoint={settings.api_url} ({type(exc).__name__})"
                ),
                category=category,
                endpoint=settings.api_url,
                operation="listing",
            ) from exc

        # Akamai answers automated bursts with 403. It is a transient
        # access challenge, not evidence of a stale provider mapping.
        if response.status_code == 403:
            raise ProviderTemporaryError(
                company=company.name,
                provider=self.provider_name,
                message=f"ACCESS_CHALLENGE offset={offset} endpoint={settings.api_url}",
                status=403,
                category="access_challenge",
                endpoint=settings.api_url,
                operation="listing",
            )
        self._check_response(response, company)

        try:
            body = response.json()
        except ValueError as exc:
            raise RuntimeError(
                f"{company.name}: Zwayam returned non-JSON at offset={offset}"
            ) from exc

        data = body.get("data") if isinstance(body, dict) else None
        if (
            not isinstance(body, dict)
            or body.get("code") != 200
            or not isinstance(data, dict)
            or not isinstance(data.get("data"), list)
        ):
            raise RuntimeError(
                f"{company.name}: Zwayam returned an unexpected response "
                f"shape at offset={offset}"
            )

        total = data.get("totalCount")
        if isinstance(total, bool) or not isinstance(total, int) or total < 0:
            raise RuntimeError(
                f"{company.name}: Zwayam invalid totalCount at offset={offset}"
            )
        if not isinstance(data.get("hasMoreData"), bool):
            raise RuntimeError(
                f"{company.name}: Zwayam invalid hasMoreData at offset={offset}"
            )
        return data

    def _record(self, row, company: Company) -> tuple[str, dict]:
        source = row.get("_source") if isinstance(row, dict) else None
        if not isinstance(source, dict):
            raise RuntimeError(f"{company.name}: Zwayam record has no _source")

        key = self._text(source.get("id")) or self._text(
            source.get("referenceNumber")
        )
        if not key:
            raise RuntimeError(f"{company.name}: Zwayam record has no identifier")
        return key, source

    def _crawl(self, company: Company, settings: _Settings) -> list[dict]:
        records: dict[str, dict] = {}
        total = None
        pages = 0
        status = "failed"

        try:
            with requests.Session() as session:
                session.headers.update(self._headers(settings))

                offset = 0
                while True:
                    if pages >= settings.max_pages:
                        raise RuntimeError(
                            f"{company.name}: Zwayam inventory incomplete: "
                            f"{len(records)}/{total} records within "
                            f"{settings.max_pages} pages"
                        )
                    if pages:
                        self._sleep(self._pacing_seconds)

                    data = self._post_page(session, company, settings, offset)
                    pages += 1
                    rows = data["data"]

                    if total is None:
                        total = data["totalCount"]
                    elif data["totalCount"] != total:
                        raise _InventoryDrift(
                            f"{company.name}: Zwayam total changed during "
                            f"pagination ({total} -> {data['totalCount']})"
                        )

                    if len(rows) > settings.page_size:
                        raise RuntimeError(
                            f"{company.name}: Zwayam returned more records "
                            "than the page size"
                        )

                    for row in rows:
                        key, source = self._record(row, company)
                        if key in records:
                            raise _InventoryDrift(
                                f"{company.name}: Zwayam repeated record {key}"
                            )
                        records[key] = source

                    if not data["hasMoreData"]:
                        break
                    if not rows:
                        if len(records) == total:
                            break
                        raise RuntimeError(
                            f"{company.name}: Zwayam returned an empty page "
                            f"before inventory completion ({len(records)}/{total})"
                        )
                    offset += settings.page_size

            if len(records) != total:
                raise _InventoryDrift(
                    f"{company.name}: Zwayam inventory mismatch: "
                    f"received {len(records)}, reported {total}"
                )
            status = "complete"
            return list(records.values())
        finally:
            self._emit_diagnostic(
                f"  [ZWAYAM] {company.name}: status={status} pages={pages} "
                f"records={len(records)} total={total}"
            )

    def _fetch_raw(self, company: Company) -> list[dict]:
        settings = self._settings(company)
        last_error: _InventoryDrift | None = None

        for attempt in range(1, _MAX_ATTEMPTS + 1):
            try:
                return self._crawl(company, settings)
            except _InventoryDrift as exc:
                last_error = exc
                if attempt < _MAX_ATTEMPTS:
                    self._sleep(self._retry_delay_seconds)

        raise RuntimeError(str(last_error)) from last_error

    def validate(self, company: Company) -> bool:
        settings = self._settings(company)
        with requests.Session() as session:
            session.headers.update(self._headers(settings))
            self._post_page(session, company, settings, 0)
        return True

    @classmethod
    def _posted_at(cls, source: dict) -> datetime | None:
        for field in ("createdDate", "jobCreatedDate"):
            value = source.get(field)
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                continue
            try:
                return datetime.fromtimestamp(value / 1000, tz=timezone.utc)
            except (OverflowError, OSError, ValueError):
                continue
        return None

    @classmethod
    def _evidence(cls, source: dict) -> str | None:
        """Describe structured requisition data in the bot's evidence format.

        Only the minimum experience is emitted: the career-focus parser takes
        the maximum of every year figure it finds, so a range's upper bound
        would wrongly raise the requirement.
        """
        lines = []

        skills = source.get("skillsToEvaluateList")
        if isinstance(skills, list):
            names = [cls._text(skill) for skill in skills]
            names = [name for name in dict.fromkeys(names) if name]
            if names:
                lines.append("Skills: " + ", ".join(names))

        minimum = source.get("minYearOfExperience")
        if isinstance(minimum, str) and re.fullmatch(r"\d{1,2}(?:\.\d+)?", minimum.strip()):
            minimum = float(minimum)
        if (
            not isinstance(minimum, bool)
            and isinstance(minimum, (int, float))
            and 0 <= minimum <= 60
        ):
            lines.append(f"Minimum experience: {minimum:g} years")

        return "\n".join(lines) or None

    def parse(self, raw: dict | list, company: Company) -> list[Job]:
        if not isinstance(raw, list):
            raise ValueError("Expected Zwayam record list")

        settings = self._settings(company)
        jobs: list[Job] = []
        seen: set[str] = set()
        skipped = 0

        for source in raw:
            if not isinstance(source, dict):
                skipped += 1
                continue

            job_id = self._text(source.get("id")) or self._text(
                source.get("referenceNumber")
            )
            title = (
                self._text(source.get("jobTitle"))
                or self._text(source.get("Business Title"))
                or self._text(source.get("Requisition Title"))
            )
            slug = self._text(source.get("jobUrl"))

            if (
                not job_id
                or not title
                or job_id in seen
                or not _SLUG.fullmatch(slug)
            ):
                skipped += 1
                continue
            seen.add(job_id)

            location = _LOCATION_SEPARATOR.sub(
                " / ",
                self._text(source.get("locationSeparatedbySlash"))
                or self._text(source.get("locationDisplayForManageJobs")),
            )

            try:
                jobs.append(
                    Job(
                        id=job_id,
                        title=title,
                        company=company.name,
                        location=location or "Unknown",
                        url=(
                            f"{settings.public_base_url}/jobview/"
                            f"{quote(slug, safe='-_')}?id={quote(job_id, safe='')}"
                        ),
                        posted_at=self._posted_at(source),
                        department=self._text(source.get("Dept")) or None,
                        remote="remote" in self._text(source.get("workMode")).lower(),
                        description=self._evidence(source),
                        description_incomplete=True,
                    )
                )
            except (TypeError, ValueError):
                skipped += 1

        if skipped:
            self._emit_diagnostic(
                f"  [ZWAYAM] {company.name}: skipped_invalid_records={skipped}"
            )
        return jobs
