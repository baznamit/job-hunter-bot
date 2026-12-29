from __future__ import annotations

import html
import re
from urllib.parse import urlencode, urlsplit

import requests

from models import Job
from models.company import Company

from .base import ProviderAdapter
from .exceptions import ProviderError, ProviderTemporaryError

_TIMEOUT = (10, 30)
_GREENHOUSE_JOB_API = "https://boards-api.greenhouse.io/v1/boards/{board}/jobs/{job_id}"
_BOARD_TOKEN = re.compile(r"[A-Za-z0-9_-]+")
_DEFAULT_PAGE_SIZE = 100
_DEFAULT_MAX_PAGES = 20
_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/150.0.0.0 Safari/537.36"
)


class CapcoAdapter(ProviderAdapter):
    provider_name = "Capco"
    description_fetch = "provider"

    def fetch_description(
        self,
        company: Company,
        job: Job,
        remaining: int,
    ) -> tuple[str | None, int, float]:
        """Fetch the posting body from Capco's public Greenhouse board.

        The Capco jobs API has no description and the public job page is a
        Greenhouse embed shell, so the body comes from the Greenhouse job
        API for the board embedded on Capco's site. Failures return None so
        career focus defers the job instead of rejecting it.
        """
        board = (company.provider.config.board or "").strip()
        job_id = str(job.id).strip()
        if (
            remaining < 1
            or not _BOARD_TOKEN.fullmatch(board)
            or not job_id.isdigit()
        ):
            return None, 0, 0.0

        try:
            response = requests.get(
                _GREENHOUSE_JOB_API.format(board=board, job_id=job_id),
                headers={
                    "User-Agent": "Mozilla/5.0 (compatible; JobHunterBot/1.0)",
                    "Accept": "application/json",
                },
                timeout=_TIMEOUT,
            )
            self._check_response(response, company)
            body = response.json()
        except ProviderTemporaryError as exc:
            return None, 1, float(exc.retry_after_seconds or 0.0)
        except (ProviderError, requests.RequestException, ValueError):
            return None, 1, 0.0

        if not isinstance(body, dict) or str(body.get("id")) != job_id:
            return None, 1, 0.0

        content = body.get("content")
        if not isinstance(content, str) or not content.strip():
            return None, 1, 0.0

        # The Greenhouse job API returns the HTML body entity-escaped.
        return html.unescape(content).strip(), 1, 0.0

    @staticmethod
    def _settings(company: Company) -> tuple[str, str, int, int]:
        config = company.provider.config

        api_url = (config.api_url or "").rstrip("/")
        public_base_url = (
            config.public_base_url or ""
        ).rstrip("/")
        page_size = config.page_size or _DEFAULT_PAGE_SIZE
        max_pages = config.max_pages or _DEFAULT_MAX_PAGES

        missing = [
            name
            for name, value in (
                ("api_url", api_url),
                ("public_base_url", public_base_url),
            )
            if not value
        ]

        if missing:
            raise ValueError(
                f"{company.name}: Capco provider is missing "
                f"config fields: {', '.join(missing)}"
            )

        for name, url in (
            ("api_url", api_url),
            ("public_base_url", public_base_url),
        ):
            parsed = urlsplit(url)
            if parsed.scheme != "https" or not parsed.hostname:
                raise ValueError(
                    f"{company.name}: Capco {name} must be https"
                )

        if page_size < 1:
            raise ValueError(
                f"{company.name}: Capco page_size must be positive"
            )

        if max_pages < 1:
            raise ValueError(
                f"{company.name}: Capco max_pages must be positive"
            )

        return api_url, public_base_url, page_size, max_pages

    def _post_page(
        self,
        company: Company,
        api_url: str,
        page_size: int,
        offset: int,
    ) -> dict:
        response = requests.post(
            api_url,
            data={
                "JobsTake": page_size,
                "JobsSkip": offset,
                "Keyword": "",
                "ExactMatch": "false",
                "CategoryFields[address_country_s]": "",
                "CategoryFields[department_s]": "",
                "KeyWordFields": "title_t|description_t",
            },
            headers={
                "User-Agent": _USER_AGENT,
                "Accept": "application/json, text/javascript, */*; q=0.01",
                "X-Requested-With": "XMLHttpRequest",
            },
            timeout=_TIMEOUT,
        )

        self._check_response(response, company)

        try:
            body = response.json()
        except ValueError as exc:
            raise RuntimeError(
                f"{company.name}: Capco returned non-JSON "
                f"at offset={offset}"
            ) from exc

        if (
            not isinstance(body, dict)
            or not isinstance(body.get("TotalCount"), int)
            or isinstance(body.get("TotalCount"), bool)
            or body["TotalCount"] < 0
            or not isinstance(body.get("JobPosts"), list)
        ):
            raise RuntimeError(
                f"{company.name}: Capco returned an unexpected "
                f"response shape at offset={offset}"
            )

        return body

    def _fetch_raw(
        self,
        company: Company,
    ) -> list[dict]:
        api_url, _, page_size, max_pages = self._settings(
            company
        )
        records: dict[str, dict] = {}
        total: int | None = None

        for page_number in range(max_pages):
            offset = page_number * page_size
            body = self._post_page(
                company,
                api_url,
                page_size,
                offset,
            )
            page_total = body["TotalCount"]
            rows = body["JobPosts"]

            if total is None:
                total = page_total
            elif page_total != total:
                raise RuntimeError(
                    f"{company.name}: Capco inventory changed "
                    f"during pagination ({total} -> {page_total})"
                )

            if len(rows) > page_size:
                raise RuntimeError(
                    f"{company.name}: Capco returned more records "
                    "than the configured page size"
                )

            for row in rows:
                if not isinstance(row, dict):
                    raise RuntimeError(
                        f"{company.name}: Capco returned an "
                        "invalid job record"
                    )

                job_id = str(row.get("JobId") or "").strip()
                if not job_id:
                    raise RuntimeError(
                        f"{company.name}: Capco job record "
                        "has no JobId"
                    )

                if job_id in records:
                    raise RuntimeError(
                        f"{company.name}: Capco repeated job "
                        f"{job_id} while paginating"
                    )

                records[job_id] = row

            if len(records) >= total:
                break

            if not rows:
                raise RuntimeError(
                    f"{company.name}: Capco pagination ended early "
                    f"at {len(records)}/{total} jobs"
                )
        else:
            raise RuntimeError(
                f"{company.name}: Capco inventory incomplete: "
                f"{len(records)}/{total} jobs within {max_pages} pages"
            )

        if len(records) != total:
            raise RuntimeError(
                f"{company.name}: Capco inventory mismatch: "
                f"fetched {len(records)}, expected {total}"
            )

        return list(records.values())

    def parse(
        self,
        raw: list[dict],
        company: Company,
    ) -> list[Job]:
        _, public_base_url, _, _ = self._settings(company)
        jobs: list[Job] = []

        for item in raw:
            job_id = str(item.get("JobId") or "").strip()
            title = str(item.get("Title") or "").strip()
            location = (
                str(item.get("Country") or "")
                or str(item.get("City") or "")
            ).strip()

            if not job_id or not title:
                continue

            jobs.append(
                Job(
                    id=job_id,
                    title=title,
                    company=company.name,
                    location=location or "Unknown",
                    url=(
                        f"{public_base_url}?"
                        f"{urlencode({'gh_jid': job_id})}"
                    ),
                )
            )

        return jobs

    def validate(
        self,
        company: Company,
    ) -> bool:
        api_url, _, page_size, _ = self._settings(company)
        body = self._post_page(
            company,
            api_url,
            min(page_size, 1),
            0,
        )
        return bool(body["JobPosts"])
