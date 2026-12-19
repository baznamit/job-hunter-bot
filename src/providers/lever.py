from datetime import datetime, timezone

import requests

from models import Job
from models.company import Company

from .base import ProviderAdapter

# Returns a JSON array of postings.
_BASE_URL = "https://api.lever.co/v0/postings/{slug}?mode=json"
_TIMEOUT = 20


class LeverAdapter(ProviderAdapter):

    provider_name = "Lever"

    def _fetch_raw(self, company: Company) -> list:
        slug = company.provider.config.board
        url = _BASE_URL.format(slug=slug)
        response = requests.get(url, timeout=_TIMEOUT)
        self._check_response(response, company)
        return response.json()

    def parse(self, raw: list, company: Company) -> list[Job]:
        jobs = []
        for item in raw:
            job = self._parse_item(item, company)
            if job is not None:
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
                    item["createdAt"] / 1000, tz=timezone.utc
                )

            department = categories.get("department")

            return Job(
                id=item["id"],
                title=item["text"],
                company=company.name,
                location=location,
                url=item["hostedUrl"],
                posted_at=posted_at,
                department=department,
                remote=item.get("workplaceType") == "remote",
                description="\n".join(description_parts) or None,
            )
        except Exception:
            return None
