from abc import ABC, abstractmethod
from collections.abc import Callable

import requests

from models import Job
from models.company import Company

from .exceptions import (
    ProviderNotFoundError,
    ProviderTemporaryError,
    parse_retry_after,
)


class ProviderAdapter(ABC):
    """
    Base class for ATS provider adapters.

    Subclasses implement:
    - `_fetch_raw()` for provider-specific API calls
    - `parse()` for converting provider responses into Job objects

    Adapters with expensive per-posting data may also implement
    `fetch_job_inventory()` for lightweight listing records and
    `enrich_jobs()` for details. The runner invokes enrichment only after
    it has removed previously notified jobs.

    Common HTTP failure classification is handled here.
    """

    provider_name = "ATS"

    @staticmethod
    def _emit_diagnostic(*args, **kwargs) -> None:
        try:
            print(*args, **kwargs)
        except (OSError, ValueError):
            pass

    def fetch_jobs(self, company: Company) -> list[Job]:
        raw = self._fetch_raw(company)
        return self.parse(raw, company)

    def fetch_job_inventory(
        self,
        company: Company,
        *,
        is_notified_url: Callable[[str], bool] | None = None,
    ) -> list[Job]:
        """Fetch normalized jobs; staged adapters may use the predicate.

        Providers can override this hook to avoid detail requests for jobs
        already notified. The default keeps existing adapter behavior.
        """
        return self.fetch_jobs(company)

    def validate(self, company: Company) -> bool:
        """
        Validate that this provider configuration is reachable.

        Providers may override this with a cheaper request when normal
        fetching is expensive.
        """
        self._fetch_raw(company)
        return True

    def _check_response(
    self,
    response: requests.Response,
    company: Company,
    ) -> None:
        """
        Classify provider HTTP failures.

        404 / 422:
            The configured ATS mapping is probably stale.

            Workday may return 422 when the tenant exists but the
            configured career-site board is invalid or stale.

        429 / 5xx:
            Temporary provider failure. This must NOT trigger ATS
            rediscovery.

        Other 4xx:
            Let requests raise its standard HTTPError.
        """

        if response.status_code in (404, 422):
            raise ProviderNotFoundError(
                company=company.name,
                provider=self.provider_name,
                url=response.url,
            )

        if response.status_code == 429 or response.status_code >= 500:
            category = (
                "rate_limit"
                if response.status_code == 429
                else "server_error"
            )
            retry_after = response.headers.get("Retry-After")
            raise ProviderTemporaryError(
                company=company.name,
                provider=self.provider_name,
                message=(
                    f"HTTP {response.status_code} "
                    f"from {response.url}"
                ),
                status=response.status_code,
                category=category,
                retry_after=retry_after,
                retry_after_seconds=parse_retry_after(retry_after),
                endpoint=response.url,
            )

        response.raise_for_status()

    @abstractmethod
    def _fetch_raw(self, company: Company) -> dict | list:
        raise NotImplementedError

    @abstractmethod
    def parse(
        self,
        raw: dict | list,
        company: Company,
    ) -> list[Job]:
        raise NotImplementedError
