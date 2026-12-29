import uuid
from concurrent.futures import (
    ThreadPoolExecutor,
    as_completed,
)
from datetime import datetime
from urllib.parse import urlsplit

import requests

from models import Job
from models.company import (
    Company,
    OracleSiteConfig,
)

from .base import ProviderAdapter


_TIMEOUT = 30
_PAGE_SIZE = 200
_MAX_PAGES = 100
_PAGE_WORKERS = 3
_DETAIL_WORKERS = 4


class OracleAdapter(ProviderAdapter):

    provider_name = "Oracle Recruiting Cloud"
    description_fetch = "page"

    def _headers(self) -> dict[str, str]:
        return {
            "Accept": "application/json",
            "User-Agent": "JobHunterBot/1.0",
            "ora-irc-language": "en",
            "ora-irc-cx-userid": str(uuid.uuid4()),
        }

    def _listing_url(
        self,
        company: Company,
    ) -> str:
        config = company.provider.config

        api_host = (
            config.api_host
            or config.host
        )
        return (
            f"https://{api_host}/"
            "hcmRestApi/resources/latest/"
            "recruitingCEJobRequisitions"
        )

    @staticmethod
    def _description_from_posting(item: dict) -> str | None:
        parts = []
        for field in (
            "ShortDescriptionStr",
            "ExternalDescriptionStr",
            "ExternalResponsibilitiesStr",
            "ExternalQualificationsStr",
        ):
            value = item.get(field)
            if isinstance(value, str) and value.strip() and value.strip() not in parts:
                parts.append(value.strip())
        return "\n\n".join(parts) or None

    @staticmethod
    def _description_incomplete(item: dict) -> bool:
        description = item.get("ExternalDescriptionStr")
        return not isinstance(description, str) or not description.strip()

    def _request_job_detail(
        self,
        company: Company,
        site: OracleSiteConfig,
        job_id: str,
    ) -> tuple[str | None, bool]:
        api_host = company.provider.config.api_host or company.provider.config.host
        url = (
            f"https://{api_host}/hcmRestApi/resources/latest/"
            "recruitingCEJobRequisitionDetails"
        )
        finder = f'ById;Id="{job_id}",siteNumber={site.site_number}'
        response = requests.get(
            url,
            params={"expand": "all", "onlyData": "true", "finder": finder},
            headers=self._headers(),
            timeout=_TIMEOUT,
        )
        self._check_response(response, company)
        data = response.json()
        items = data.get("items") if isinstance(data, dict) else None
        if not isinstance(items, list) or not items:
            return None, True
        item = items[0]
        if not isinstance(item, dict) or str(item.get("Id")) != job_id:
            return None, True
        return self._description_from_posting(item), self._description_incomplete(item)

    def enrich_jobs(
        self,
        jobs: list[Job],
        company: Company,
    ) -> list[Job]:
        """Enrich only unnotified career-focus candidates via Oracle's detail API."""
        if not jobs:
            return jobs

        config = company.provider.config
        sites_by_path = {
            site.site_path: site
            for site in config.sites
            if site.enabled
        }

        def fetch(index: int, job: Job):
            path_parts = [part for part in urlsplit(str(job.url)).path.split("/") if part]
            try:
                site_index = path_parts.index("sites")
                site = sites_by_path.get(path_parts[site_index + 1])
            except (ValueError, IndexError):
                site = None
            if site is None:
                return index, None, True
            description, incomplete = self._request_job_detail(company, site, job.id)
            return index, description, incomplete

        enriched = list(jobs)
        with ThreadPoolExecutor(max_workers=_DETAIL_WORKERS) as executor:
            futures = [executor.submit(fetch, index, job) for index, job in enumerate(jobs)]
            for future in as_completed(futures):
                try:
                    index, description, incomplete = future.result()
                except Exception as exc:
                    self._emit_diagnostic(
                        f"[ORACLE] company={company.id} phase=detail "
                        f"status=failed error_type={type(exc).__name__}"
                    )
                    continue
                if description:
                    enriched[index] = enriched[index].model_copy(
                        update={
                            "description": description,
                            "description_incomplete": incomplete,
                        }
                    )
        return enriched

    def _request_site_page(
        self,
        company: Company,
        site: OracleSiteConfig,
        offset: int,
    ) -> tuple[list[dict], int | None]:
        url = self._listing_url(
            company
        )

        finder = (
            "findReqs;"
            f"siteNumber={site.site_number},"
            f"limit={_PAGE_SIZE},"
            f"offset={offset}"
        )

        response = requests.get(
            url,
            params={
                "onlyData": "true",
                "expand": "requisitionList",
                "finder": finder,
            },
            headers=self._headers(),
            timeout=_TIMEOUT,
        )

        self._check_response(
            response,
            company,
        )

        try:
            data = response.json()

        except requests.exceptions.JSONDecodeError as exc:
            content_type = (
                response.headers.get(
                    "Content-Type",
                    "unknown",
                )
            )

            body_preview = (
                response.text[:500]
                .replace("\n", " ")
            )

            raise RuntimeError(
                f"{company.name}: Oracle API "
                "returned non-JSON response "
                f"(status={response.status_code}, "
                f"content_type={content_type}, "
                f"url={response.url}, "
                f"body={body_preview!r})"
            ) from exc

        items = data.get("items") or []

        if not items:
            return [], None

        root = items[0]

        postings = (
            root.get("requisitionList")
            or []
        )

        reported_total = root.get(
            "TotalJobsCount"
        )

        total = (
            reported_total
            if isinstance(
                reported_total,
                int,
            )
            and reported_total >= 0
            else None
        )

        return postings, total

    def _fetch_site(
        self,
        company: Company,
        site: OracleSiteConfig,
    ) -> list[dict]:
        first_postings, total = (
            self._request_site_page(
                company,
                site,
                0,
            )
        )

        if not first_postings:
            return []

        # Never guess pagination when Oracle doesn't
        # provide an authoritative total.
        if total is None or total <= 0:
            return self._fetch_site_sequential(
                company,
                site,
                first_postings,
            )

        pages: dict[
            int,
            list[dict],
        ] = {
            0: first_postings,
        }

        offsets = range(
            _PAGE_SIZE,
            total,
            _PAGE_SIZE,
        )

        with ThreadPoolExecutor(
            max_workers=_PAGE_WORKERS
        ) as executor:

            future_offsets = {
                executor.submit(
                    self._request_site_page,
                    company,
                    site,
                    offset,
                ): offset
                for offset in offsets
            }

            for future in as_completed(
                future_offsets
            ):
                offset = future_offsets[
                    future
                ]

                postings, _ = (
                    future.result()
                )

                pages[offset] = postings

        all_jobs: list[dict] = []
        seen_ids: set[str] = set()

        # Restore original Oracle ordering and verify
        # that every fetched page actually advances
        # pagination.
        for offset in sorted(pages):
            postings = pages[offset]

            previous_count = len(
                seen_ids
            )

            for posting in postings:
                job_id = posting.get("Id")

                if job_id is None:
                    continue

                job_id = str(job_id)

                if job_id in seen_ids:
                    continue

                seen_ids.add(job_id)

                all_jobs.append(
                    {
                        "job": posting,
                        "site_path":
                            site.site_path,
                        "public_url_prefix":
                            site.public_url_prefix,
                    }
                )

            # Page zero establishes the initial inventory.
            # Any later non-empty page containing no new
            # IDs means Oracle repeated a previous page
            # instead of advancing the requested offset.
            if (
                offset > 0
                and postings
                and len(seen_ids)
                == previous_count
            ):
                raise RuntimeError(
                    f"{company.name}: Oracle "
                    "pagination stalled at "
                    f"offset {offset} for site "
                    f"{site.site_number}"
                )

        return all_jobs

    def _fetch_site_sequential(
        self,
        company: Company,
        site: OracleSiteConfig,
        first_postings: list[dict],
    ) -> list[dict]:
        all_jobs: list[dict] = []
        seen_ids: set[str] = set()

        def add_postings(
            postings: list[dict],
        ) -> None:
            for posting in postings:
                job_id = posting.get("Id")

                if job_id is None:
                    continue

                job_id = str(job_id)

                if job_id in seen_ids:
                    continue

                seen_ids.add(job_id)

                all_jobs.append(
                    {
                        "job": posting,
                        "site_path":
                            site.site_path,
                        "public_url_prefix":
                            site.public_url_prefix,
                    }
                )

        add_postings(first_postings)

        offset = len(first_postings)

        for _ in range(
            1,
            _MAX_PAGES,
        ):
            postings, _ = (
                self._request_site_page(
                    company,
                    site,
                    offset,
                )
            )

            if not postings:
                break

            previous_count = len(
                seen_ids
            )

            add_postings(postings)

            if len(seen_ids) == previous_count:
                raise RuntimeError(
                    f"{company.name}: Oracle "
                    "pagination stalled at "
                    f"offset {offset}"
                )

            offset += len(postings)

        else:
            raise RuntimeError(
                f"{company.name}: Oracle "
                "pagination exceeded "
                f"{_MAX_PAGES} pages"
            )

        return all_jobs

    def _fetch_raw(
        self,
        company: Company,
    ) -> dict:
        config = company.provider.config

        all_jobs: list[dict] = []
        seen_ids: set[str] = set()

        for site in config.sites:
            if not site.enabled:
                continue

            site_jobs = self._fetch_site(
                company,
                site,
            )

            for wrapped in site_jobs:
                posting = wrapped["job"]
                job_id = str(posting["Id"])

                # A requisition may appear on more than one Candidate
                # Experience site. Keep only the first occurrence.
                if job_id in seen_ids:
                    continue

                seen_ids.add(job_id)
                all_jobs.append(wrapped)

        return {
            "requisitions": all_jobs,
        }

    def _build_public_url(
        self,
        company: Company,
        site_path: str,
        public_url_prefix: str | None,
        job_id: str,
    ) -> str:
        if public_url_prefix:
            return (
                f"{public_url_prefix.rstrip('/')}/"
                f"{job_id}"
            )

        host = company.provider.config.host

        return (
            f"https://{host}/"
            "hcmUI/CandidateExperience/en/sites/"
            f"{site_path}/job/{job_id}"
        )

    def _parse_date(
        self,
        value: str | None,
    ) -> datetime | None:
        if not value:
            return None

        try:
            return datetime.fromisoformat(
                value.replace("Z", "+00:00")
            )
        except ValueError:
            return None

    def parse(
        self,
        raw: dict,
        company: Company,
    ) -> list[Job]:
        jobs: list[Job] = []

        for wrapped in raw.get(
            "requisitions",
            [],
        ):
            try:
                item = wrapped["job"]

                job_id = str(item["Id"])
                title = item["Title"]

                location = (
                    item.get("PrimaryLocation")
                    or "Unknown"
                )

                department = (
                    item.get("Department")
                    or item.get("JobFamily")
                    or item.get("JobFunction")
                )

                url = self._build_public_url(
                    company=company,
                    site_path=wrapped["site_path"],
                    public_url_prefix=wrapped.get(
                        "public_url_prefix"
                    ),
                    job_id=job_id,
                )

                jobs.append(
                    Job(
                        id=job_id,
                        title=title,
                        company=company.name,
                        location=location,
                        url=url,
                        posted_at=self._parse_date(
                            item.get("PostedDate")
                        ),
                        department=department,
                        description=self._description_from_posting(item),
                        description_incomplete=self._description_incomplete(item),
                    )
                )

            except (
                KeyError,
                TypeError,
                ValueError,
            ):
                continue

        return jobs

    def validate(
        self,
        company: Company,
    ) -> bool:
        config = company.provider.config

        if not config.host:
            return False

        enabled_sites = [
            site
            for site in config.sites
            if site.enabled
        ]

        if not enabled_sites:
            return False

        site = enabled_sites[0]

        url = self._listing_url(company)

        finder = (
            "findReqs;"
            f"siteNumber={site.site_number},"
            "limit=1,"
            "offset=0"
        )

        response = requests.get(
            url,
            params={
                "onlyData": "true",
                "expand": "requisitionList",
                "finder": finder,
            },
            headers=self._headers(),
            timeout=_TIMEOUT,
        )

        self._check_response(
            response,
            company,
        )

        try:
            data = response.json()
        except requests.exceptions.JSONDecodeError as exc:
            content_type = response.headers.get(
                "Content-Type",
                "unknown",
            )

            body_preview = response.text[:500].replace(
                "\n",
                " ",
            )

            raise RuntimeError(
                f"{company.name}: Oracle API returned "
                f"non-JSON response "
                f"(status={response.status_code}, "
                f"content_type={content_type}, "
                f"url={response.url}, "
                f"body={body_preview!r})"
            ) from exc
        items = data.get("items") or []

        if not items:
            return False

        root = items[0]

        return (
            "TotalJobsCount" in root
            and "requisitionList" in root
        )
