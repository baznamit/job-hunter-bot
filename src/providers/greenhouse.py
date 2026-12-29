from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime

import requests

from models import Job
from models.company import Company

from .base import ProviderAdapter

_BASE_URL = "https://boards-api.greenhouse.io/v1/boards/{board}/jobs"
_TIMEOUT = 20
_DETAIL_WORKERS = 4


class GreenhouseAdapter(ProviderAdapter):

    provider_name = "Greenhouse"
    description_fetch = "page"

    def _fetch_raw(self, company: Company) -> dict:
        board = company.provider.config.board
        url = _BASE_URL.format(board=board)
        response = requests.get(url, timeout=_TIMEOUT)
        self._check_response(response, company)
        return response.json()

    def fetch_job_inventory(
        self,
        company: Company,
        *,
        is_notified_url=None,
    ) -> list[Job]:
        """Fetch lightweight listing records before notified-state filtering."""
        return self.parse(self._fetch_raw(company), company)

    def enrich_jobs(
        self,
        jobs: list[Job],
        company: Company,
    ) -> list[Job]:
        """Fetch descriptions only for jobs that survived the notified check."""
        if not jobs:
            return jobs

        enriched_by_index: dict[int, Job] = {}
        failures = 0
        with ThreadPoolExecutor(max_workers=_DETAIL_WORKERS) as executor:
            futures = {
                executor.submit(self._fetch_job_description, job, company): index
                for index, job in enumerate(jobs)
                if not job.description
            }
            for future in as_completed(futures):
                index = futures[future]
                try:
                    description = future.result()
                except Exception:
                    description = None
                if description:
                    enriched_by_index[index] = jobs[index].model_copy(
                        update={"description": description}
                    )
                else:
                    failures += 1

        if futures:
            self._emit_diagnostic(
                f"[GREENHOUSE] company={company.id} "
                f"description_requests={len(futures)} "
                f"description_failures={failures} "
                f"workers={_DETAIL_WORKERS}"
            )
        return [
            enriched_by_index.get(index, job)
            for index, job in enumerate(jobs)
        ]

    def _fetch_job_description(
        self,
        job: Job,
        company: Company,
    ) -> str | None:
        board = company.provider.config.board
        url = f"{_BASE_URL.format(board=board)}/{job.id}"
        response = requests.get(
            url,
            timeout=_TIMEOUT,
        )
        self._check_response(response, company)
        data = response.json()
        content = data.get("content") if isinstance(data, dict) else None
        return content if isinstance(content, str) and content.strip() else None

    def parse(self, raw: dict, company: Company) -> list[Job]:
        jobs = []
        for item in raw.get("jobs", []):
            job = self._parse_item(item, company)
            if job is not None:
                jobs.append(job)
        return jobs

    def _parse_item(self, item: dict, company: Company) -> Job | None:
        try:
            location = "Unknown"
            if item.get("location"):
                location = item["location"].get("name") or "Unknown"

            posted_at = None
            if item.get("updated_at"):
                posted_at = datetime.fromisoformat(
                    item["updated_at"].replace("Z", "+00:00")
                )

            department = None
            departments = item.get("departments") or []
            if departments:
                department = departments[0].get("name")

            return Job(
                id=str(item["id"]),
                title=item["title"],
                company=company.name,
                location=location,
                url=item["absolute_url"],
                posted_at=posted_at,
                department=department,
                description=item.get("content") or None,
            )
        except Exception:
            return None
