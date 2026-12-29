import html
import re
import time
from concurrent.futures import (
    ThreadPoolExecutor,
    as_completed,
)
from threading import local
from urllib.parse import (
    urlencode,
    urljoin,
    urlparse,
)

import requests
from bs4 import BeautifulSoup
from soupsieve.util import SelectorSyntaxError

from models import Job
from models.company import Company

from .base import ProviderAdapter
from .exceptions import ProviderError, ProviderTemporaryError


_TIMEOUT = 30
_MAX_PAGES = 100
_DETAIL_WORKERS = 8
_LISTING_FACET_WORKERS = 3


class SuccessFactorsAdapter(ProviderAdapter):
    provider_name = "SuccessFactors"
    description_fetch = "provider"

    def __init__(self) -> None:
        self._thread_local = local()

    def _headers(self) -> dict[str, str]:
        return {
            "User-Agent": (
                "Mozilla/5.0 "
                "(compatible; JobHunterBot/1.0)"
            ),
            "Accept": (
                "text/html,application/xhtml+xml,"
                "application/xml;q=0.9,*/*;q=0.8"
            ),
        }

    def _listing_url(
        self,
        company: Company,
        offset: int,
        search_location: str | None = None,
    ) -> str:
        config = company.provider.config

        if not config.base_url:
            raise ValueError(
                f"{company.name}: SuccessFactors provider "
                "requires base_url"
            )

        if not config.listing_path:
            raise ValueError(
                f"{company.name}: SuccessFactors provider "
                "requires listing_path"
            )

        base_url = config.base_url.rstrip("/")

        listing_path = (
            "/"
            + config.listing_path.strip("/")
            + "/"
        )

        listing_url = (
            f"{base_url}{listing_path}"
        )

        pagination_mode = (
            config.pagination_mode
            or "path"
        )

        query_params: dict[str, str | int] = {}

        if search_location and config.search_location_param:
            query_params[config.search_location_param] = search_location

        search_params = getattr(config, "search_params", None) or {}

        if not isinstance(search_params, dict):
            raise ValueError(
                f"{company.name}: search_params must be an object"
            )

        for key, value in search_params.items():
            if (
                not isinstance(key, str)
                or not key
                or not isinstance(value, (str, int))
                or isinstance(value, bool)
            ):
                raise ValueError(
                    f"{company.name}: invalid search parameter"
                )

            if key in query_params or key == (
                config.pagination_param or "startrow"
            ):
                raise ValueError(
                    f"{company.name}: conflicting search parameter {key!r}"
                )

            query_params[key] = value

        if offset:
            if pagination_mode == "path":
                listing_url = f"{listing_url}{offset}/"
            elif pagination_mode == "query":
                pagination_param = config.pagination_param or "startrow"
                query_params[pagination_param] = offset
            else:
                raise ValueError(
                    f"{company.name}: unsupported "
                    f"SuccessFactors pagination_mode="
                    f"{pagination_mode!r}"
                )

        if query_params:
            return f"{listing_url}?{urlencode(query_params)}"

        return listing_url

    def _extract_job_urls(
        self,
        page_html: str,
        base_url: str,
        job_link_selector: str | None = None,
    ) -> list[str]:
        if job_link_selector is None:
            hrefs = re.findall(
                r'href=["\']([^"\']+)["\']',
                page_html,
                flags=re.IGNORECASE,
            )
        else:
            if (
                not isinstance(job_link_selector, str)
                or not job_link_selector.strip()
            ):
                raise ValueError(
                    "job_link_selector must be a non-empty CSS selector"
                )

            soup = BeautifulSoup(page_html, "html.parser")

            try:
                selected = soup.select(job_link_selector)
            except SelectorSyntaxError as exc:
                raise ValueError(
                    "Invalid job_link_selector CSS selector"
                ) from exc

            hrefs = [
                a.get("href", "")
                for a in selected
                if a.name == "a"
            ]

        jobs: list[str] = []
        seen: set[str] = set()

        for href in hrefs:
            href = html.unescape(href)

            if "/job/" not in href:
                continue

            url = urljoin(base_url, href)

            if url in seen:
                continue

            seen.add(url)
            jobs.append(url)

        return jobs

    def _extract_listing_records(
        self,
        page_html: str,
        company: Company,
    ) -> dict[str, tuple[str, str]]:
        config = company.provider.config
        row_selector = config.listing_row_selector
        title_selector = config.job_title_selector
        location_selector = config.job_location_selector

        if not all((row_selector, title_selector, location_selector)):
            return {}

        soup = BeautifulSoup(page_html, "html.parser")
        try:
            rows = soup.select(row_selector)
            records: dict[str, tuple[str, str]] = {}
            for row in rows:
                title_link = row.select_one(title_selector)
                location_node = row.select_one(location_selector)
                if title_link is None or location_node is None:
                    continue

                href = html.unescape(title_link.get("href", ""))
                if "/job/" not in href:
                    continue

                url = urljoin(config.base_url or "", href)
                title = title_link.get_text(" ", strip=True)
                location_text = location_node.get_text(" ", strip=True)
                location_text = re.sub(
                    r"\s*\+\s*\d+\s+more\b.*$",
                    "",
                    location_text,
                    flags=re.IGNORECASE,
                )
                primary_location = location_text.split(",", 1)[0].strip()

                if title and primary_location:
                    records.setdefault(url, (title, primary_location))

            return records
        except SelectorSyntaxError as exc:
            raise ValueError(
                "Invalid SuccessFactors listing row/title/location selector"
            ) from exc

    def _location_from_job_url(
        self,
        url: str,
    ) -> str | None:
        """
        Extract the leading location component from an RMK
        canonical job URL.

        Examples:

        /job/Mumbai-SAP-Concur/1389183133/
            -> Mumbai

        /job/Bengaluru-Senior-Software-Engineer-Karn/679605001/
            -> Bengaluru

        /Nomura/job/Mumbai-Software-Engineer/1421393100/
            -> Mumbai
        """

        match = re.search(
            r"/job/([^/]+)/\d+/?$",
            url,
            flags=re.IGNORECASE,
        )

        if not match:
            return None

        slug = html.unescape(
            match.group(1)
        )

        slug_parts = slug.split("-")

        if (
            len(slug_parts) >= 2
            and slug_parts[0].lower() == "navi"
            and slug_parts[1].lower() == "mumbai"
        ):
            return "Navi Mumbai"

        first_part = (
            slug_parts[0]
            .replace("_", " ")
            .strip()
        )

        return first_part or None

    def _matches_search_locations(
        self,
        url: str,
        search_locations: list[str],
    ) -> bool:
        if not search_locations:
            return True

        location = (
            self._location_from_job_url(
                url
            )
        )

        # Do not discard jobs whose location cannot safely be
        # determined from the canonical URL. Let the detail
        # parser make the final decision.
        if not location:
            return True

        normalized = location.lower()

        return any(
            normalized
            == candidate.lower().strip()
            for candidate in search_locations
            if candidate.strip()
        )

    def _fetch_html(
        self,
        url: str,
        company: Company,
    ) -> str:
        session = getattr(self._thread_local, "session", None)
        if session is None:
            session = requests.Session()
            session.headers.update(self._headers())
            self._thread_local.session = session

        response = session.get(
            url,
            timeout=_TIMEOUT,
            allow_redirects=True,
        )

        self._check_response(
            response,
            company,
        )

        return response.text

    def _extract_text(
        self,
        page_html: str,
    ) -> str:
        text = re.sub(
            r"<script\b[^>]*>.*?</script>",
            " ",
            page_html,
            flags=(
                re.IGNORECASE
                | re.DOTALL
            ),
        )

        text = re.sub(
            r"<style\b[^>]*>.*?</style>",
            " ",
            text,
            flags=(
                re.IGNORECASE
                | re.DOTALL
            ),
        )

        text = re.sub(
            r"<[^>]+>",
            " ",
            text,
        )

        text = html.unescape(text)

        return re.sub(
            r"\s+",
            " ",
            text,
        ).strip()

    def _extract_title(
        self,
        page_html: str,
    ) -> str | None:
        patterns = (
            r'<meta[^>]+property=["\']og:title["\']'
            r'[^>]+content=["\']([^"\']+)["\']',

            r'<meta[^>]+content=["\']([^"\']+)["\']'
            r'[^>]+property=["\']og:title["\']',

            r"<title>(.*?)</title>",
        )

        for pattern in patterns:
            match = re.search(
                pattern,
                page_html,
                flags=(
                    re.IGNORECASE
                    | re.DOTALL
                ),
            )

            if not match:
                continue

            title = html.unescape(
                re.sub(
                    r"<[^>]+>",
                    "",
                    match.group(1),
                )
            ).strip()

            # SAP title commonly looks like:
            #
            # Software Engineer Job Details |
            # Nomura Holdings, inc.
            title = re.sub(
                r"\s+Job Details\s*\|.*$",
                "",
                title,
                flags=re.IGNORECASE,
            ).strip()

            if title:
                return title

        return None

    def _extract_location(
        self,
        page_html: str,
        url: str,
    ) -> str:
        soup = BeautifulSoup(
            page_html,
            "html.parser",
        )

        # SuccessFactors job pages expose the primary city as a structured
        # property. Prefer it over flattened page text, which can mix the
        # location with adjacent fields such as "Other locations" and
        # "Salary".
        city_property = soup.select_one(
            '[data-careersite-propertyid="city"]'
        )

        if city_property is not None:
            location = city_property.get_text(
                " ",
                strip=True,
            )

            if location:
                return location

        # Some SuccessFactors pages render job fields as adjacent label and
        # value elements without the structured city property.
        for label in soup.select(".joblayouttoken-label"):
            label_text = (
                label.get_text(" ", strip=True)
                .strip(":\u00a0 ")
                .casefold()
            )

            if label_text not in {
                "location",
                "primary location",
            }:
                continue

            value_element = label.find_next_sibling()
            if (
                value_element is None
                or "joblayouttoken-label"
                in value_element.get("class", [])
            ):
                continue

            value = value_element.get_text(
                " ",
                strip=True,
            )

            if value:
                return value

        text = self._extract_text(
            page_html
        )

        patterns = (
            r"Primary Location\s*:?\s*"
            r"(.{1,120}?)"
            r"(?=\s+(?:Job Code|"
            r"Requisition|Other locations|"
            r"Salary|Division|Department|Job Type|"
            r"Date|Apply|$))",

            r"(?<!\w)Location\b\s*:?\s*"
            r"(.{1,120}?)"
            r"(?=\s+(?:Job Code|"
            r"Requisition|Other locations|"
            r"Salary|Division|Department|Job Type|"
            r"Date|Apply|$))",
        )

        for pattern in patterns:
            match = re.search(
                pattern,
                text,
                flags=re.IGNORECASE,
            )

            if not match:
                continue

            # In flattened EY pages, "Primary Location" can appear as the
            # value of the separate "Other locations" field. Do not treat
            # that value as the primary location label.
            other_locations = re.search(
                r"\bOther locations\b",
                text[:match.start()],
                flags=re.IGNORECASE,
            )

            if other_locations:
                continue

            location = (
                match.group(1)
                .strip(" :-|")
            )

            # Only trust short, plausible location values.
            if (
                location
                and len(location) <= 80
                and not any(
                    marker in location.lower()
                    for marker in (
                        "knowledge of",
                        "experience in",
                        "responsibilities",
                        "requirements",
                        "python",
                        "java",
                        "spring",
                        "other locations",
                        "salary:",
                        "date:",
                    )
                )
                and location.casefold() != "only"
            ):
                return location

        url_location = (
            self._location_from_job_url(
                url
            )
        )

        if url_location:
            return url_location

        return "Unknown"

    def _extract_job_code(
        self,
        page_html: str,
        url: str,
    ) -> str:
        text = self._extract_text(
            page_html
        )

        patterns = (
            r"Job Code\s*:?\s*"
            r"([A-Za-z0-9_-]+)",

            r"Requisition\s+(?:ID|No\.?)"
            r"\s*:?\s*"
            r"([A-Za-z0-9_-]+)",
        )

        for pattern in patterns:
            match = re.search(
                pattern,
                text,
                flags=re.IGNORECASE,
            )

            if match:
                return match.group(1)

        # Stable fallback: SAP internal numeric ID in the URL.
        match = re.search(
            r"/(\d+)/?$",
            url,
        )

        if match:
            return match.group(1)

        return url

    def _extract_department(
        self,
        page_html: str,
    ) -> str | None:
        text = self._extract_text(
            page_html
        )

        for label in (
            "Division",
            "Department",
            "Skill Category",
        ):
            match = re.search(
                rf"{re.escape(label)}\s*:?\s*"
                r"(.{1,100}?)"
                r"(?=\s+(?:Division|"
                r"Department|Skill Category|"
                r"Job Code|Requisition|"
                r"Location|Apply|$))",
                text,
                flags=re.IGNORECASE,
            )

            if match:
                return (
                    match.group(1)
                    .strip(" :-|")
                )

        return None

    def _fetch_raw(
        self,
        company: Company,
        search_location: str | None = None,
        diagnostics: dict[str, int] | None = None,
        listing_records: dict[str, tuple[str, str]] | None = None,
    ) -> list[str]:
        """
        Fetch all unique job-detail URLs from the configured
        SuccessFactors RMK listing pages.

        SuccessFactors RMK exposes server-rendered HTML rather than
        the JSON payload used by most other provider adapters.
        """
        config = company.provider.config

        if not config.base_url:
            raise ValueError(
                f"{company.name}: SuccessFactors provider "
                "requires base_url"
            )

        page_size = (
            config.page_size
            or 100
        )

        job_urls: list[str] = []
        seen_urls: set[str] = set()
        seen_page_signatures: set[
            tuple[str, ...]
        ] = set()
        pages_fetched = 0
        if diagnostics is not None:
            diagnostics["pages"] = 0
            diagnostics["urls"] = 0

        search_locations = (
            []
            if search_location and config.search_location_param
            else config.search_locations
        )

        for page_number in range(_MAX_PAGES):
            offset = page_number * page_size

            listing_url = self._listing_url(
                company,
                offset,
                search_location,
            )

            page_html = self._fetch_html(
                listing_url,
                company,
            )
            pages_fetched += 1
            if diagnostics is not None:
                diagnostics["pages"] = pages_fetched
            if listing_records is not None:
                listing_records.update(
                    self._extract_listing_records(
                        page_html,
                        company,
                    )
                )

            urls = self._extract_job_urls(
                page_html,
                config.base_url,
                config.job_link_selector,
            )

            if not urls:
                if page_number == 0:
                    page_text = BeautifulSoup(
                        page_html, "html.parser"
                    ).get_text(" ", strip=True).casefold()
                    explicit_empty_markers = (
                        "no jobs found",
                        "no jobs currently",
                        "no results found",
                        "no results to display",
                    )
                    if any(marker in page_text for marker in explicit_empty_markers):
                        break
                    raise RuntimeError(
                        f"{company.name}: SuccessFactors first listing page "
                        "contained no job links and no explicit empty-state "
                        "marker; refusing to report a complete inventory"
                    )
                break

            signature = tuple(urls)

            if signature in seen_page_signatures:
                raise RuntimeError(
                    f"{company.name}: SuccessFactors "
                    "pagination stalled on a repeated page"
                )

            seen_page_signatures.add(
                signature
            )

            new_urls = [
                url
                for url in urls
                if (
                    url not in seen_urls
                    and self._matches_search_locations(
                        url,
                        search_locations,
                    )
                )
            ]

            if not new_urls:
                # The listing page itself was valid. It simply contained
                # no jobs in our provider-side candidate locations.
                # Continue pagination unless the upstream listing has
                # actually ended.
                if len(urls) < page_size:
                    break

                continue

            for url in new_urls:
                seen_urls.add(url)
                job_urls.append(url)

            if len(urls) < page_size:
                break

        else:
            raise RuntimeError(
                f"{company.name}: SuccessFactors "
                f"pagination exceeded "
                f"{_MAX_PAGES} pages"
            )

        if diagnostics is not None:
            diagnostics["pages"] = pages_fetched
            diagnostics["urls"] = len(job_urls)

        return job_urls

    @staticmethod
    def _extract_description(
        page_html: str,
    ) -> str | None:
        description_node = BeautifulSoup(page_html, "html.parser").select_one(
            '[itemprop="description"], .jobdescription'
        )
        if description_node is None:
            return None
        return description_node.decode_contents().strip() or None

    def fetch_description(
        self,
        company: Company,
        job: Job,
        remaining: int,
    ) -> tuple[str | None, int, float]:
        """Fetch the posting body for a job built from a listing row.

        Listing rows carry only title and location; the detail page holds
        the full body in the same element _fetch_job_detail reads. Failures
        return None so career focus defers the job instead of rejecting it.
        """
        url = str(job.url)
        base_host = urlparse(company.provider.config.base_url or "").hostname
        if remaining < 1 or not base_host or urlparse(url).hostname != base_host:
            return None, 0, 0.0

        try:
            page_html = self._fetch_html(url, company)
        except ProviderTemporaryError as exc:
            return None, 1, float(exc.retry_after_seconds or 0.0)
        except (ProviderError, requests.RequestException):
            return None, 1, 0.0

        return self._extract_description(page_html), 1, 0.0

    def _fetch_job_detail(
        self,
        company: Company,
        url: str,
    ) -> tuple[Job | None, str]:
        try:
            page_html = self._fetch_html(
                url,
                company,
            )

            title = self._extract_title(
                page_html
            )

            if not title:
                return None, "missing_title"

            description = self._extract_description(page_html)

            return Job(
                id=self._extract_job_code(
                    page_html,
                    url,
                ),
                title=title,
                company=company.name,
                location=self._extract_location(
                    page_html,
                    url,
                ),
                url=url,
                description=description or None,
                department=(
                    self._extract_department(
                        page_html
                    )
                ),
            ), "parsed"

        except requests.RequestException:
            return None, "request_failure"

    @staticmethod
    def _merge_facet_locations(
        job: Job,
        url: str,
        matched_locations: dict[str, list[str]],
    ) -> Job:
        if url not in matched_locations:
            return job

        locations = [job.location] if job.location != "Unknown" else []
        locations.extend(
            location
            for location in matched_locations[url]
            if location.lower() not in job.location.lower()
        )
        return job.model_copy(
            update={"location": ", ".join(locations)}
        )

    def fetch_jobs(
        self,
        company: Company,
        *,
        is_notified_url=None,
    ) -> list[Job]:
        config = company.provider.config
        matched_locations: dict[str, list[str]] = {}
        listing_records: dict[str, tuple[str, str]] = {}
        all_listing_urls: set[str] = set()
        listing_elapsed = 0.0
        listing_pages = 0
        facet_count = 1

        if config.search_location_param and config.search_locations:
            locations = list(dict.fromkeys(config.search_locations))
            facet_count = len(locations)
            listing_started = time.perf_counter()

            def fetch_location(location: str):
                listing_diagnostics: dict[str, int] = {}
                facet_records: dict[str, tuple[str, str]] = {}
                listing_started = time.perf_counter()
                try:
                    urls = self._fetch_raw(
                        company,
                        location,
                        listing_diagnostics,
                        facet_records,
                    )
                except Exception as exc:
                    elapsed = time.perf_counter() - listing_started
                    self._emit_diagnostic(
                        f"[SUCCESSFACTORS] company={company.id} "
                        f"phase=listing location={location!r} status=failed "
                        f"pages={listing_diagnostics.get('pages', 0)} "
                        f"urls={listing_diagnostics.get('urls', 0)} "
                        f"elapsed_seconds={elapsed:.2f} "
                        f"error_type={type(exc).__name__}"
                    )
                    raise
                elapsed = time.perf_counter() - listing_started
                return urls, listing_diagnostics, facet_records, elapsed

            results_by_location = {}
            first_error = None
            with ThreadPoolExecutor(
                max_workers=min(_LISTING_FACET_WORKERS, len(locations))
            ) as executor:
                futures = {
                    location: executor.submit(fetch_location, location)
                    for location in locations
                }
                for location in locations:
                    try:
                        results_by_location[location] = futures[
                            location
                        ].result()
                    except Exception as exc:
                        if first_error is None:
                            first_error = exc

            if first_error is not None:
                raise first_error

            for location in locations:
                urls, listing_diagnostics, facet_records, elapsed = (
                    results_by_location[location]
                )
                listing_pages += listing_diagnostics.get("pages", 0)
                unique_added = sum(
                    url not in all_listing_urls
                    for url in urls
                )
                overlap = len(urls) - unique_added
                all_listing_urls.update(urls)
                self._emit_diagnostic(
                    f"[SUCCESSFACTORS] company={company.id} "
                    f"phase=listing location={location!r} "
                    f"pages={listing_diagnostics.get('pages', 0)} "
                    f"urls={listing_diagnostics.get('urls', len(urls))} "
                    f"unique_added={unique_added} overlap={overlap} "
                    f"elapsed_seconds={elapsed:.2f}"
                )
                listing_records.update(facet_records)
                for url in urls:
                    matched_locations.setdefault(url, []).append(location)
            listing_elapsed = time.perf_counter() - listing_started
            job_urls = list(matched_locations)
        else:
            listing_diagnostics = {}
            listing_started = time.perf_counter()
            try:
                job_urls = self._fetch_raw(
                    company,
                    diagnostics=listing_diagnostics,
                    listing_records=listing_records,
                )
            except Exception as exc:
                listing_elapsed = time.perf_counter() - listing_started
                listing_pages = listing_diagnostics.get("pages", 0)
                self._emit_diagnostic(
                    f"[SUCCESSFACTORS] company={company.id} "
                    "phase=listing location=all status=failed "
                    f"pages={listing_pages} "
                    f"urls={listing_diagnostics.get('urls', 0)} "
                    f"elapsed_seconds={listing_elapsed:.2f} "
                    f"error_type={type(exc).__name__}"
                )
                raise
            listing_elapsed = time.perf_counter() - listing_started
            listing_pages = listing_diagnostics.get("pages", 0)
            self._emit_diagnostic(
                f"[SUCCESSFACTORS] company={company.id} "
                "phase=listing location=all "
                f"pages={listing_diagnostics.get('pages', 0)} "
                f"urls={listing_diagnostics.get('urls', len(job_urls))} "
                f"unique_added={len(job_urls)} overlap=0 "
                f"elapsed_seconds={listing_elapsed:.2f}"
            )

        if not job_urls:
            self._emit_diagnostic(
                f"[SUCCESSFACTORS] company={company.id} "
                f"phase=listing_summary facets={facet_count} "
                f"pages={listing_pages} "
                f"unique_urls=0 elapsed_seconds={listing_elapsed:.2f}"
            )
            return []

        jobs_by_url: dict[str, Job] = {}
        for url in job_urls:
            record = listing_records.get(url)
            if record is None:
                continue
            title, location = record
            job = Job(
                id=self._extract_job_code("", url),
                title=title,
                company=company.name,
                location=location,
                url=url,
            )
            jobs_by_url[url] = self._merge_facet_locations(
                job,
                url,
                matched_locations,
            )

        listing_job_count = len(jobs_by_url)

        detail_urls = [
            url
            for url in job_urls
            if url not in jobs_by_url
        ]
        notified_detail_urls = [
            url
            for url in detail_urls
            if is_notified_url is not None and is_notified_url(url)
        ]
        notified_detail_set = set(notified_detail_urls)
        for url in notified_detail_urls:
            jobs_by_url[url] = Job(
                id=self._extract_job_code("", url),
                title="Previously notified posting",
                company=company.name,
                location="Unknown",
                url=url,
            )
        if notified_detail_urls:
            detail_urls = [
                url for url in detail_urls
                if url not in notified_detail_set
            ]
        detail_started = time.perf_counter()
        detail_outcomes = {
            "parsed": 0,
            "request_failure": 0,
            "missing_title": 0,
            "unexpected_error": 0,
        }

        if detail_urls:
            with ThreadPoolExecutor(
                max_workers=_DETAIL_WORKERS
            ) as executor:
                future_urls = {
                    executor.submit(
                        self._fetch_job_detail,
                        company,
                        url,
                    ): url
                    for url in detail_urls
                }

                for future in as_completed(future_urls):
                    url = future_urls[future]
                    try:
                        job, outcome = future.result()
                    except Exception:
                        detail_outcomes["unexpected_error"] += 1
                        continue

                    detail_outcomes[outcome] += 1
                    if job is not None:
                        jobs_by_url[url] = self._merge_facet_locations(
                            job,
                            url,
                            matched_locations,
                        )

        self._emit_diagnostic(
            f"[SUCCESSFACTORS] company={company.id} phase=details "
            f"workers={_DETAIL_WORKERS} submitted_urls={len(detail_urls)} "
            f"parsed={detail_outcomes['parsed']} "
            f"request_failures={detail_outcomes['request_failure']} "
            f"missing_title={detail_outcomes['missing_title']} "
            f"unexpected_errors={detail_outcomes['unexpected_error']} "
            f"notified_skipped_details={len(notified_detail_urls)} "
            f"listing_records={listing_job_count} "
            f"elapsed_seconds={time.perf_counter() - detail_started:.2f}"
        )
        self._emit_diagnostic(
            f"[SUCCESSFACTORS] company={company.id} phase=listing_summary "
            f"facets={facet_count} pages={listing_pages} "
            f"unique_urls={len(job_urls)} elapsed_seconds={listing_elapsed:.2f}"
        )

        # Preserve listing order despite concurrent
        # completion.
        return [
            jobs_by_url[url]
            for url in job_urls
            if url in jobs_by_url
        ]

    def fetch_job_inventory(
        self,
        company: Company,
        *,
        is_notified_url=None,
    ) -> list[Job]:
        """Defer fallback posting-page fetches for already-notified URLs."""
        return self.fetch_jobs(company, is_notified_url=is_notified_url)

    def parse(
        self,
        raw,
        company: Company,
    ) -> list[Job]:
        # SuccessFactors RMK is HTML based and therefore
        # fetch_jobs performs the parsing directly.
        return raw

    def validate(
        self,
        company: Company,
    ) -> bool:
        try:
            url = self._listing_url(
                company,
                0,
            )

            page_html = self._fetch_html(
                url,
                company,
            )

            urls = self._extract_job_urls(
                page_html,
                company.provider.config.base_url
                or url,
            )

            return bool(urls)

        except (
            requests.RequestException,
            ValueError,
        ):
            return False
