import json
import re
from datetime import datetime
from urllib.parse import quote, urljoin

import requests

from models import Job
from models.company import Company

from .base import ProviderAdapter


_TIMEOUT = 30
_DEFAULT_PAGE_SIZE = 10
_DEFAULT_MAX_PAGES = 20
_USER_AGENT = (
    "Mozilla/5.0 (compatible; JobHunterBot/1.0; "
    "+https://github.com/baznamit/job-hunter-bot)"
)


class PhenomAdapter(ProviderAdapter):
    provider_name = "Phenom"
    description_fetch = "page"

    @staticmethod
    def _settings(
        company: Company,
    ) -> tuple[str, int, int, list[str], str]:
        config = company.provider.config
        base_url = (config.base_url or "").rstrip("/")
        page_size = config.page_size or _DEFAULT_PAGE_SIZE
        max_pages = config.max_pages or _DEFAULT_MAX_PAGES
        search_terms = config.search_terms or [""]
        search_location = config.search_location or ""

        if not base_url:
            raise ValueError(
                f"{company.name}: Phenom provider requires base_url"
            )

        if page_size < 1:
            raise ValueError(
                f"{company.name}: Phenom page_size must be positive"
            )

        if max_pages < 1:
            raise ValueError(
                f"{company.name}: Phenom max_pages must be positive"
            )

        if not all(
            isinstance(term, str)
            for term in search_terms
        ):
            raise ValueError(
                f"{company.name}: Phenom search_terms must contain strings"
            )

        return (
            base_url,
            page_size,
            max_pages,
            list(dict.fromkeys(search_terms)),
            search_location,
        )

    @staticmethod
    def _extract_search_data(page_html: str) -> dict:
        marker = re.search(
            r'"eagerLoadRefineSearch"\s*:\s*',
            page_html,
        )

        if marker is None:
            raise ValueError(
                "Phenom search response is missing "
                "eagerLoadRefineSearch"
            )

        try:
            payload, _ = json.JSONDecoder().raw_decode(
                page_html,
                marker.end(),
            )
        except json.JSONDecodeError as exc:
            raise ValueError(
                "Phenom search response contains invalid job data"
            ) from exc

        if not isinstance(payload, dict):
            raise ValueError(
                "Phenom eagerLoadRefineSearch must be an object"
            )

        return payload

    def _fetch_page(
        self,
        company: Company,
        *,
        base_url: str,
        search_term: str,
        search_location: str,
        offset: int,
    ) -> tuple[list[dict], int]:
        params: dict[str, str | int] = {}

        if search_term:
            params["keywords"] = search_term
        if search_location:
            params["location"] = search_location
        if offset:
            params["from"] = offset

        response = requests.get(
            f"{base_url}/search-results",
            params=params,
            headers={
                "Accept": (
                    "text/html,application/xhtml+xml,"
                    "application/json;q=0.9,*/*;q=0.8"
                ),
                "User-Agent": _USER_AGENT,
            },
            timeout=_TIMEOUT,
        )

        self._check_response(response, company)
        search_data = self._extract_search_data(response.text)

        if search_data.get("status") != 200:
            raise ValueError(
                f"{company.name}: Phenom search returned "
                f"status {search_data.get('status')!r}"
            )

        data = search_data.get("data") or {}
        jobs = data.get("jobs") or []
        total = search_data.get("totalHits")

        if not isinstance(jobs, list):
            raise ValueError(
                f"{company.name}: Phenom jobs payload must be a list"
            )

        if not isinstance(total, int):
            total = len(jobs)

        return jobs, max(total, 0)

    def _fetch_raw(
        self,
        company: Company,
    ) -> list[dict]:
        (
            base_url,
            _page_size,
            max_pages,
            search_terms,
            search_location,
        ) = self._settings(company)

        records: list[dict] = []
        seen_ids: set[str] = set()

        for search_term in search_terms:
            offset = 0
            query_seen_ids: set[str] = set()
            filtered_total: int | None = None

            for _ in range(max_pages):
                page, total = self._fetch_page(
                    company,
                    base_url=base_url,
                    search_term=search_term,
                    search_location=search_location,
                    offset=offset,
                )

                if filtered_total is None:
                    filtered_total = total
                elif total != filtered_total:
                    self._emit_diagnostic(
                        f"  [PHENOM] {company.name}: "
                        "pagination dropped search filters; "
                        f"term={search_term!r} offset={offset} "
                        f"expected_total={filtered_total} "
                        f"actual_total={total}"
                    )
                    raise RuntimeError(
                        f"{company.name}: Phenom filtered inventory changed "
                        f"during pagination for search term "
                        f"{search_term!r} at offset={offset} "
                        f"(expected_total={filtered_total}, "
                        f"actual_total={total})"
                    )

                if not page:
                    if offset < total:
                        raise RuntimeError(
                            f"{company.name}: Phenom pagination returned "
                            f"an empty page before the filtered inventory "
                            f"was complete for search term {search_term!r} "
                            f"(offset={offset}, total={total})"
                        )
                    break

                new_on_page = 0

                for record in page:
                    job_id = str(
                        record.get("jobId")
                        or record.get("jobSeqNo")
                        or record.get("reqId")
                        or ""
                    )

                    if not job_id:
                        continue
                    if job_id in query_seen_ids:
                        continue

                    query_seen_ids.add(job_id)
                    new_on_page += 1

                    if job_id in seen_ids:
                        continue

                    seen_ids.add(job_id)
                    records.append(record)

                offset += len(page)

                if offset >= total:
                    break
                if new_on_page == 0:
                    raise RuntimeError(
                        f"{company.name}: Phenom pagination made no "
                        f"forward progress for search term {search_term!r} "
                        f"(offset={offset}, total={total})"
                    )
            else:
                raise RuntimeError(
                    f"{company.name}: Phenom pagination exceeded "
                    f"{max_pages} pages for search term "
                    f"{search_term!r}"
                )

        return records

    @staticmethod
    def _posted_at(value) -> datetime | None:
        if not isinstance(value, str) or not value.strip():
            return None

        try:
            return datetime.fromisoformat(
                value.strip().replace("Z", "+00:00")
            )
        except ValueError:
            return None

    @staticmethod
    def _slug(title: str) -> str:
        slug = re.sub(r"[^A-Za-z0-9]+", "-", title).strip("-")
        return slug or "job"

    @staticmethod
    def _location(record: dict) -> str:
        city = str(record.get("city") or "").strip()
        state = str(record.get("state") or "").strip()
        country = str(record.get("country") or "").strip()
        specific = ", ".join(
            part
            for part in (city, state, country)
            if part
        )

        if specific:
            return specific

        for key in (
            "cityStateCountry",
            "location",
            "multi_location",
        ):
            value = record.get(key)

            if isinstance(value, list):
                locations = [
                    str(location).strip()
                    for location in value
                    if str(location).strip()
                ]
                if locations:
                    return " / ".join(locations)
            elif value and str(value).strip():
                return str(value).strip()

        return "Unknown"

    def parse(
        self,
        raw: list[dict],
        company: Company,
    ) -> list[Job]:
        base_url = (company.provider.config.base_url or "").rstrip("/")

        if not base_url:
            raise ValueError(
                f"{company.name}: Phenom provider requires base_url"
            )

        jobs: list[Job] = []
        seen_ids: set[str] = set()

        for record in raw:
            if not isinstance(record, dict):
                continue

            job_id = str(
                record.get("jobId")
                or record.get("jobSeqNo")
                or record.get("reqId")
                or ""
            )
            title = str(record.get("title") or "").strip()

            if not job_id or not title or job_id in seen_ids:
                continue

            seen_ids.add(job_id)
            path = (
                f"job/{quote(job_id, safe='')}/"
                f"{quote(self._slug(title), safe='-')}"
            )
            remote_text = str(
                record.get("remote")
                or record.get("remoteType")
                or record.get("workLocation")
                or ""
            )
            tech_tags = record.get("ml_skills") or []

            jobs.append(
                Job(
                    id=job_id,
                    title=title,
                    company=company.name,
                    location=self._location(record),
                    url=urljoin(f"{base_url}/", path),
                    posted_at=self._posted_at(
                        record.get("postedDate")
                    ),
                    department=(
                        record.get("department")
                        or record.get("category")
                    ),
                    employment_type=record.get("type"),
                    remote="remote" in remote_text.casefold(),
                    description=(
                        record.get("descriptionTeaser")
                        or record.get("description")
                    ),
                    description_incomplete=bool(record.get("descriptionTeaser")),
                    tech_tags=[
                        str(tag)
                        for tag in tech_tags
                        if tag is not None
                    ],
                )
            )

        return jobs

    def validate(
        self,
        company: Company,
    ) -> bool:
        (
            base_url,
            _page_size,
            _max_pages,
            search_terms,
            search_location,
        ) = self._settings(company)

        page, _total = self._fetch_page(
            company,
            base_url=base_url,
            search_term=search_terms[0],
            search_location=search_location,
            offset=0,
        )

        return bool(self.parse(page, company))
