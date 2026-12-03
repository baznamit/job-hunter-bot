"""Read-only UST RippleHire request and adapter replay probe for GitHub Actions."""

from __future__ import annotations

import json
from urllib.parse import parse_qs, urlencode, urlparse

import requests

from models.company import (
    Company,
    CompanyCategory,
    Provider,
    ProviderConfig,
    ProviderStatus,
    ProviderType,
)
from src.providers.ripplehire import RippleHireAdapter


UST_CAREER_PAGE = "https://www.ust.com/en/careers"
UST_LANDING_URL = "https://usource.ripplehire.com/ripplehire/careers"
UST_BASE_URL = "https://usource.ripplehire.com/candidate"
EXPECTED_SOURCE = "CAREERSITE"
SHOW_MORE_PAGE_SIZE = 10
TIMEOUT = (8, 25)


def _job_ids(payload: dict) -> list[str]:
    records = payload.get("jobVoList")
    if not isinstance(records, list):
        raise ValueError("RippleHire response is missing jobVoList")
    ids = []
    for record in records:
        if not isinstance(record, dict):
            raise ValueError("RippleHire response contains a malformed job")
        job_id = str(record.get("jobSeq") or record.get("jobId") or "")
        if not job_id:
            raise ValueError("RippleHire response contains a job without an ID")
        ids.append(job_id)
    return ids


def _get_token(session: requests.Session) -> tuple[str, str, str]:
    response = session.get(
        UST_LANDING_URL,
        timeout=TIMEOUT,
        allow_redirects=True,
    )
    response.raise_for_status()
    final_url = urlparse(response.url)
    if (
        final_url.scheme != "https"
        or final_url.hostname != "usource.ripplehire.com"
    ):
        raise ValueError("UST landing page redirected to an unexpected host")

    query = parse_qs(final_url.query)
    token = (query.get("token") or [None])[0]
    source = (query.get("source") or [None])[0]
    if not token or not source:
        raise ValueError("UST landing redirect did not provide token and source")
    if source != EXPECTED_SOURCE:
        raise ValueError(
            f"UST landing redirect returned unexpected source {source!r}"
        )
    return token, source, response.url


def _public_search(
    session: requests.Session,
    *,
    token: str,
    source: str,
    page: int,
    page_size: int,
    referer: str,
) -> dict:
    logged_params = {
        "token": "<fresh-public-token>",
        "source": source,
        "page": page,
        "search": "*:*",
        "pagesize": page_size,
    }
    print(
        f"[OFFICIAL_REQUEST] method=POST "
        f"endpoint={UST_BASE_URL}/candidatejobsearch "
        "body.careerSiteUrlParams="
        f"{json.dumps(logged_params, separators=(',', ':'))} lang=en"
    )
    response = session.post(
        f"{UST_BASE_URL}/candidatejobsearch",
        data={
            "careerSiteUrlParams": json.dumps(
                {
                    "token": token,
                    "source": source,
                    "page": page,
                    "search": "*:*",
                    "pagesize": page_size,
                },
                separators=(",", ":"),
            ),
            "lang": "en",
        },
        headers={"Accept": "application/json", "Referer": referer},
        timeout=TIMEOUT,
    )
    response.raise_for_status()
    print(f"[OFFICIAL_RESPONSE] status={response.status_code}")
    payload = response.json()
    if not isinstance(payload, dict):
        raise ValueError("UST search response was not a JSON object")
    return payload


def _report_page(label: str, payload: dict) -> list[str]:
    ids = _job_ids(payload)
    print(
        f"[{label}] startJobIndex={payload.get('startJobIndex')} "
        f"maxJobSize={payload.get('maxJobSize')} "
        f"totalJobCount={payload.get('totalJobCount')} "
        f"records={len(ids)} ids={','.join(ids)}"
    )
    return ids


def main() -> None:
    official = requests.Session()
    official.headers.update(
        {
            "User-Agent": "Mozilla/5.0 (compatible; JobHunterResearch/1.0)",
            "Accept": "application/json",
            "X-Requested-With": "XMLHttpRequest",
        }
    )

    official_token, source, landing_result = _get_token(official)
    token_params = urlencode({"token": official_token, "source": source})
    referer = f"{UST_BASE_URL}/?{token_params}"
    print(
        f"[OFFICIAL_LANDING] careers_page={UST_CAREER_PAGE} "
        f"landing_url={UST_LANDING_URL} status=200 token_acquired=true "
        f"redirect_fields=token,source source={source} "
        f"final_path={urlparse(landing_result).path}"
    )

    first_page = _public_search(
        official,
        token=official_token,
        source=source,
        page=0,
        page_size=SHOW_MORE_PAGE_SIZE,
        referer=referer,
    )
    first_ids = _report_page("OFFICIAL_SEARCH_PAGE_0", first_page)

    show_more = _public_search(
        official,
        token=official_token,
        source=source,
        page=1,
        page_size=SHOW_MORE_PAGE_SIZE,
        referer=referer,
    )
    show_more_ids = _report_page("OFFICIAL_SHOW_MORE_PAGE_1", show_more)
    if first_page.get("totalJobCount") != show_more.get("totalJobCount"):
        raise ValueError("UST totalJobCount changed between page 0 and Show More")
    if (
        first_page.get("startJobIndex") != 0
        or show_more.get("startJobIndex") != SHOW_MORE_PAGE_SIZE
    ):
        raise ValueError("UST page index did not advance by the requested page size")
    if len(set(first_ids + show_more_ids)) != len(first_ids) + len(show_more_ids):
        raise ValueError("UST page 0 and Show More contained overlapping job IDs")

    company = Company(
        id="ust",
        name="UST",
        category=CompanyCategory.PRODUCT,
        priority=2,
        career_page=UST_CAREER_PAGE,
        provider=Provider(
            type=ProviderType.RIPPLEHIRE,
            status=ProviderStatus.VERIFIED,
            config=ProviderConfig(
                base_url=UST_BASE_URL,
                landing_url=UST_LANDING_URL,
                source=EXPECTED_SOURCE,
                page_size=100,
                max_pages=100,
            ),
        ),
    )
    adapter = RippleHireAdapter()
    inventory = adapter._fetch_raw(company)
    normalized = adapter.parse(inventory, company)
    adapter_token = inventory["_ripplehire_access"]["token"]
    print(
        f"[BOT_ADAPTER_INVENTORY] raw_records={len(inventory['jobVoList'])} "
        f"normalized_jobs={len(normalized)} totalJobCount={inventory['totalJobCount']} "
        f"distinct_ids={len({job.id for job in normalized})}"
    )

    adapter_session = requests.Session()
    adapter_session.headers.update(
        {
            "User-Agent": "Mozilla/5.0 (compatible; JobHunterBot/1.0)",
            "X-Requested-With": "XMLHttpRequest",
            "Referer": (
                f"{UST_BASE_URL}/?"
                f"{urlencode({'token': adapter_token, 'source': EXPECTED_SOURCE})}"
            ),
        }
    )
    base_url, _, adapter_source, _, _, _ = adapter._configuration(company)
    try:
        adapter_page_params = {
            "token": "<fresh-public-token>",
            "source": adapter_source,
            "page": 0,
            "search": "*:*",
            "pagesize": SHOW_MORE_PAGE_SIZE,
        }
        print(
            f"[BOT_ADAPTER_REQUEST] method=POST "
            f"endpoint={base_url}candidatejobsearch "
            "body.careerSiteUrlParams="
            f"{json.dumps(adapter_page_params, separators=(',', ':'))} lang=en"
        )
        adapter_first = adapter._request_page(
            adapter_session,
            company,
            base_url,
            adapter_token,
            adapter_source,
            page=0,
            page_size=SHOW_MORE_PAGE_SIZE,
        )
        adapter_first_ids = _report_page("BOT_ADAPTER_PAGE_0", adapter_first)
        adapter_page_params["page"] = 1
        print(
            f"[BOT_ADAPTER_REQUEST] method=POST "
            f"endpoint={base_url}candidatejobsearch "
            "body.careerSiteUrlParams="
            f"{json.dumps(adapter_page_params, separators=(',', ':'))} lang=en"
        )
        adapter_more = adapter._request_page(
            adapter_session,
            company,
            base_url,
            adapter_token,
            adapter_source,
            page=1,
            page_size=SHOW_MORE_PAGE_SIZE,
        )
        adapter_more_ids = _report_page(
            "BOT_ADAPTER_SHOW_MORE_PAGE_1",
            adapter_more,
        )
    finally:
        adapter_session.close()
        official.close()

    print(
        f"[ID_COMPARISON] page_0_match={first_ids == adapter_first_ids} "
        f"show_more_page_1_match={show_more_ids == adapter_more_ids} "
        f"union_distinct={len(set(first_ids + show_more_ids))}"
    )
    if first_ids != adapter_first_ids or show_more_ids != adapter_more_ids:
        raise ValueError("Bot RippleHire adapter IDs differ from UST public requests")
    print("[UST_RIPPLEHIRE_PROBE] COMPLETE")


if __name__ == "__main__":
    main()
