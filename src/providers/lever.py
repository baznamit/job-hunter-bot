from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup

from models import Job
from models.company import Company

from .base import ProviderAdapter

_INVENTORY_URL = "https://api.lever.co/v0/postings/{slug}?mode=html"
_DETAIL_URL = "https://api.lever.co/v0/postings/{slug}/{posting_id}?mode=json"
_TIMEOUT = 20
_DETAIL_WORKERS = 4


class LeverAdapter(ProviderAdapter):

    provider_name = "Lever"
    description_fetch = "page"
    inventory_has_location = False

    def _fetch_raw(self, company: Company) -> list[dict]:
        slug = company.provider.config.board
        url = _INVENTORY_URL.format(slug=slug)
        response = requests.get(
            url,
            headers={"Accept": "text/html"},
            timeout=_TIMEOUT,
        )
        self._check_response(response, company)

        soup = BeautifulSoup(response.text, "html.parser")
        postings = []
        for anchor in soup.select("div.lever li a[href]"):
            title = anchor.get_text(" ", strip=True)
            hosted_url = anchor.get("href", "").strip()
            path_parts = [part for part in urlparse(hosted_url).path.split("/") if part]
            if not title or len(path_parts) < 2 or path_parts[0] != slug:
                continue
            postings.append({
                "id": path_parts[-1],
                "text": title,
                "hostedUrl": hosted_url,
            })
        return postings

    def fetch_job_inventory(
        self,
        company: Company,
        *,
        is_notified_url=None,
    ) -> list[Job]:
        """Return title/URL inventory without posting descriptions or details."""
        return self.parse(self._fetch_raw(company), company)

    def fetch_jobs(self, company: Company) -> list[Job]:
        """Preserve the adapter's complete-fetch behavior for non-staged callers."""
        return self.enrich_jobs(self.fetch_job_inventory(company), company)

    def enrich_jobs(
        self,
        jobs: list[Job],
        company: Company,
    ) -> list[Job]:
        """Fetch posting detail only for the caller's unseen role candidates."""
        if not jobs:
            return jobs

        enriched_by_index: dict[int, Job] = {}
        failures = 0
        with ThreadPoolExecutor(max_workers=_DETAIL_WORKERS) as executor:
            futures = {
                executor.submit(self._fetch_posting_detail, job, company): index
                for index, job in enumerate(jobs)
            }
            for future in as_completed(futures):
                index = futures[future]
                try:
                    enriched_by_index[index] = future.result()
                except Exception:
                    failures += 1

        self._emit_diagnostic(
            f"[LEVER] company={company.id} "
            f"detail_requests={len(futures)} "
            f"detail_failures={failures} workers={_DETAIL_WORKERS}"
        )
        return [
            enriched_by_index.get(index, job)
            for index, job in enumerate(jobs)
        ]

    def _fetch_posting_detail(self, job: Job, company: Company) -> Job:
        slug = company.provider.config.board
        url = _DETAIL_URL.format(slug=slug, posting_id=job.id)
        response = requests.get(
            url,
            headers={"Accept": "application/json"},
            timeout=_TIMEOUT,
        )
        self._check_response(response, company)
        item = response.json()
        if not isinstance(item, dict):
            raise ValueError("Lever posting detail must be a JSON object")
        enriched = self._parse_item(item, company)
        if enriched is None:
            raise ValueError("Lever posting detail is missing required fields")
        return enriched

    def parse(self, raw: list, company: Company) -> list[Job]:
        jobs = []
        seen_ids = set()
        for item in raw:
            job = self._parse_item(item, company)
            if job is None or job.id in seen_ids:
                continue
            seen_ids.add(job.id)
            jobs.append(job)
        return jobs

    def _parse_item(self, item: dict, company: Company) -> Job | None:
        try:
            categories = item.get("categories") or {}

            description_parts = []
            opening = item.get("openingPlain") or item.get("opening")
            body = (
                item.get("descriptionBodyPlain")
                or item.get("descriptionPlain")
                or item.get("descriptionBody")
                or item.get("description")
            )
            if opening:
                description_parts.append(str(opening))
            if body:
                description_parts.append(str(body))
            for section in item.get("lists") or []:
                if not isinstance(section, dict):
                    continue
                title = section.get("text")
                content = section.get("content")
                if title:
                    description_parts.append(str(title))
                if content:
                    description_parts.append(str(content))

            location = categories.get("location") or "Unknown"
            if location == "Unknown" and item.get("workplaceType") == "remote":
                location = "Remote"

            posted_at = None
            if item.get("createdAt"):
                posted_at = datetime.fromtimestamp(
                    item["createdAt"] / 1000,
                    tz=timezone.utc,
                )

            return Job(
                id=item["id"],
                title=item["text"],
                company=company.name,
                location=location,
                url=item["hostedUrl"],
                posted_at=posted_at,
                department=categories.get("department"),
                remote=item.get("workplaceType") == "remote",
                description="\n".join(description_parts) or None,
            )
        except Exception:
            return None
