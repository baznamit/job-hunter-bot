from unittest.mock import patch
from threading import Barrier

import requests
import pytest

from models import Job
from models.company import (
    Company,
    CompanyCategory,
    Provider,
    ProviderConfig,
    ProviderStatus,
    ProviderType,
)
from src.providers.exceptions import (
    ProviderNotFoundError,
    ProviderTemporaryError,
)
from src.providers.successfactors import (
    SuccessFactorsAdapter,
)
from src.filters import JobFilter


def _company(
    provider_type: ProviderType,
    **config,
) -> Company:
    return Company(
        id="test",
        name="Test Co",
        category=CompanyCategory.SAAS,
        priority=1,
        career_page="https://example.com/careers",
        provider=Provider(
            type=provider_type,
            status=ProviderStatus.PARTIAL,
            config=ProviderConfig(**config),
        ),
    )


def test_extract_job_urls_decodes_html_entities():
    page_html = """
    <a href="/Nomura/job/Mumbai-FIN_Business-Finance-&amp;-Control_AN/1418555300/">
        Job
    </a>
    """

    urls = (
        SuccessFactorsAdapter()
        ._extract_job_urls(
            page_html,
            "https://careers.nomura.com",
        )
    )

    assert urls == [
        (
            "https://careers.nomura.com/"
            "Nomura/job/"
            "Mumbai-FIN_Business-Finance-&-Control_AN/"
            "1418555300/"
        )
    ]


def test_successfactors_listing_pagination_url():
    adapter = SuccessFactorsAdapter()

    company = _company(
        ProviderType.SUCCESSFACTORS,
        base_url="https://careers.nomura.com",
        listing_path=(
            "/Nomura/go/"
            "Career-Opportunities-India/"
            "9050900/"
        ),
        page_size=100,
    )

    assert adapter._listing_url(
        company,
        0,
    ) == (
        "https://careers.nomura.com/"
        "Nomura/go/"
        "Career-Opportunities-India/"
        "9050900/"
    )

    assert adapter._listing_url(
        company,
        100,
    ) == (
        "https://careers.nomura.com/"
        "Nomura/go/"
        "Career-Opportunities-India/"
        "9050900/100/"
    )


def test_successfactors_query_pagination_url():
    adapter = SuccessFactorsAdapter()

    company = _company(
        ProviderType.SUCCESSFACTORS,
        base_url=(
            "https://careers.capgemini.com"
        ),
        listing_path="/search/",
        page_size=25,
        pagination_mode="query",
        pagination_param="startrow",
    )

    assert adapter._listing_url(
        company,
        0,
    ) == (
        "https://careers.capgemini.com/"
        "search/"
    )

    assert adapter._listing_url(
        company,
        25,
    ) == (
        "https://careers.capgemini.com/"
        "search/?startrow=25"
    )

    assert adapter._listing_url(
        company,
        50,
    ) == (
        "https://careers.capgemini.com/"
        "search/?startrow=50"
    )


def test_successfactors_location_query_survives_pagination():
    adapter = SuccessFactorsAdapter()
    company = _company(
        ProviderType.SUCCESSFACTORS,
        base_url="https://careers.capgemini.com",
        listing_path="/search/",
        pagination_mode="query",
        pagination_param="startrow",
        search_location_param="location",
    )

    assert adapter._listing_url(company, 0, "Mumbai") == (
        "https://careers.capgemini.com/search/?location=Mumbai"
    )
    assert adapter._listing_url(company, 25, "Navi Mumbai") == (
        "https://careers.capgemini.com/search/"
        "?location=Navi+Mumbai&startrow=25"
    )


def test_capgemini_location_facet_query_survives_pagination():
    adapter = SuccessFactorsAdapter()
    company = _company(
        ProviderType.SUCCESSFACTORS,
        base_url="https://careers.capgemini.com",
        listing_path="/search/",
        page_size=25,
        pagination_mode="query",
        pagination_param="startrow",
        search_location_param="optionsFacetsDD_location",
        search_locations=[
            "Mumbai, IN",
            "Mumbai (ex Bombay), IN",
            "Navi Mumbai, IN",
            "Bangalore, IN",
        ],
    )

    assert adapter._listing_url(
        company,
        0,
        "Mumbai (ex Bombay), IN",
    ) == (
        "https://careers.capgemini.com/search/"
        "?optionsFacetsDD_location=Mumbai+%28ex+Bombay%29%2C+IN"
    )
    assert adapter._listing_url(
        company,
        25,
        "Bangalore, IN",
    ) == (
        "https://careers.capgemini.com/search/"
        "?optionsFacetsDD_location=Bangalore%2C+IN&startrow=25"
    )


def test_successfactors_deloitte_search_pagination():
    adapter = SuccessFactorsAdapter()

    company = _company(
        ProviderType.SUCCESSFACTORS,
        base_url="https://southasiacareers.deloitte.com",
        listing_path="/go/Deloitte-India/718244/",
        page_size=25,
        pagination_mode="path",
        search_params={
            "q": "",
            "title": "Java",
        },
    )

    assert adapter._listing_url(company, 0) == (
        "https://southasiacareers.deloitte.com/"
        "go/Deloitte-India/718244/?q=&title=Java"
    )

    assert adapter._listing_url(company, 25) == (
        "https://southasiacareers.deloitte.com/"
        "go/Deloitte-India/718244/25/?q=&title=Java"
    )


def test_successfactors_rejects_pagination_override():
    import pytest

    adapter = SuccessFactorsAdapter()

    company = _company(
        ProviderType.SUCCESSFACTORS,
        base_url="https://example.com",
        listing_path="/search/",
        pagination_mode="query",
        pagination_param="startrow",
        search_params={"startrow": 100},
    )

    with pytest.raises(ValueError, match="conflicting"):
        adapter._listing_url(company, 0)


@patch.object(SuccessFactorsAdapter, "_fetch_html")
def test_location_query_keeps_secondary_city_jobs(mock_fetch_html):
    adapter = SuccessFactorsAdapter()
    company = _company(
        ProviderType.SUCCESSFACTORS,
        base_url="https://careers.capgemini.com",
        listing_path="/search/",
        page_size=2,
        pagination_mode="query",
        pagination_param="startrow",
        search_location_param="location",
        search_locations=["Mumbai"],
    )
    mock_fetch_html.side_effect = [
        '<a href="/job/Pune-Senior-Software-Engineer/1/">Job</a>'
        '<a href="/job/Hyderabad-Java-Developer/2/">Job</a>',
        '<a href="/job/Navi-Mumbai-Software-Engineer/3/">Job</a>',
    ]

    urls = adapter._fetch_raw(company, "Mumbai")

    assert urls == [
        "https://careers.capgemini.com/job/Pune-Senior-Software-Engineer/1/",
        "https://careers.capgemini.com/job/Hyderabad-Java-Developer/2/",
        "https://careers.capgemini.com/job/Navi-Mumbai-Software-Engineer/3/",
    ]
    assert [call.args[0] for call in mock_fetch_html.call_args_list] == [
        "https://careers.capgemini.com/search/?location=Mumbai",
        "https://careers.capgemini.com/search/?location=Mumbai&startrow=2",
    ]


@patch.object(SuccessFactorsAdapter, "_fetch_html")
def test_location_queries_deduplicate_and_preserve_matched_cities(
    mock_fetch_html,
    capsys,
):
    adapter = SuccessFactorsAdapter()
    company = _company(
        ProviderType.SUCCESSFACTORS,
        base_url="https://careers.capgemini.com",
        listing_path="/search/",
        page_size=25,
        pagination_mode="query",
        search_location_param="location",
        search_locations=["Mumbai", "Bangalore"],
    )
    listing = '<a href="/job/Pune-Senior-Software-Engineer/1/">Job</a>'
    mock_fetch_html.side_effect = [
        listing,
        listing,
        "<html><title>Senior Software Engineer Job Details | Capgemini</title>"
        "<body>No structured location field</body></html>",
    ]

    jobs = adapter.fetch_jobs(company)

    assert len(jobs) == 1
    assert jobs[0].title == "Senior Software Engineer"
    assert jobs[0].location == "Pune, Mumbai, Bangalore"
    assert JobFilter().should_include(jobs[0])
    diagnostics = capsys.readouterr().out
    assert (
        "phase=listing location='Mumbai' pages=1 urls=1 "
        "unique_added=1 overlap=0"
    ) in diagnostics
    assert (
        "phase=listing location='Bangalore' pages=1 urls=1 "
        "unique_added=0 overlap=1"
    ) in diagnostics
    assert (
        "phase=details workers=8 submitted_urls=1 parsed=1 "
        "request_failures=0 missing_title=0 unexpected_errors=0"
    ) in diagnostics
    assert (
        "phase=listing_summary facets=2 pages=2 unique_urls=1"
    ) in diagnostics
    assert [call.args[0] for call in mock_fetch_html.call_args_list] == [
        "https://careers.capgemini.com/search/?location=Mumbai",
        "https://careers.capgemini.com/search/?location=Bangalore",
        "https://careers.capgemini.com/job/Pune-Senior-Software-Engineer/1/",
    ]


@patch.object(SuccessFactorsAdapter, "_fetch_html")
def test_ey_listing_rows_skip_detail_fetch_and_fetch_facets_in_parallel(
    mock_fetch_html,
    capsys,
):
    adapter = SuccessFactorsAdapter()
    company = _company(
        ProviderType.SUCCESSFACTORS,
        base_url="https://careers.ey.com",
        listing_path="/ey/search/",
        page_size=25,
        pagination_mode="query",
        pagination_param="startrow",
        search_location_param="optionsFacetsDD_city",
        search_locations=["Mumbai", "Bangalore"],
        listing_row_selector="#searchresults tr.data-row",
        job_title_selector='td.colTitle a[href*="/job/"]',
        job_location_selector="td.colLocation",
    )
    barrier = Barrier(2)
    listing = (
        '<table id="searchresults"><tr class="data-row">'
        '<td class="colTitle"><a href="/ey/job/Pune-Software-Engineer/123/">'
        "Senior Software Engineer</a></td>"
        '<td class="colLocation">Pune, MH, IN, 411014 +2 more…</td>'
        "</tr></table>"
    )

    def fetch_listing(url, _company):
        assert "/search/" in url
        barrier.wait(timeout=2)
        return listing

    mock_fetch_html.side_effect = fetch_listing

    jobs = adapter.fetch_jobs(company)

    assert len(jobs) == 1
    assert jobs[0].id == "123"
    assert jobs[0].title == "Senior Software Engineer"
    assert jobs[0].location == "Pune, Mumbai, Bangalore"
    assert mock_fetch_html.call_count == 2
    diagnostics = capsys.readouterr().out
    assert "phase=details workers=8 submitted_urls=0 parsed=0" in diagnostics
    assert "listing_records=1" in diagnostics
    assert "phase=listing_summary facets=2 pages=2 unique_urls=1" in diagnostics


@patch.object(SuccessFactorsAdapter, "_fetch_html")
def test_incomplete_listing_row_falls_back_to_detail_page(
    mock_fetch_html,
):
    adapter = SuccessFactorsAdapter()
    company = _company(
        ProviderType.SUCCESSFACTORS,
        base_url="https://careers.ey.com",
        listing_path="/ey/search/",
        page_size=25,
        search_location_param="city",
        search_locations=["Mumbai"],
        listing_row_selector="tr.data-row",
        job_title_selector='td.colTitle a[href*="/job/"]',
        job_location_selector="td.colLocation",
    )
    mock_fetch_html.side_effect = [
        '<table><tr class="data-row"><td class="colTitle">'
        '<a href="/ey/job/Mumbai-Engineer/456/">Software Engineer</a>'
        '</td><td class="colLocation"></td></tr></table>',
        "<html><title>Software Engineer Job Details | EY</title>"
        '<body>Location: Mumbai<div itemprop="description">'
        '<p>Build Java services.</p></div></body></html>',
    ]

    jobs = adapter.fetch_jobs(company)

    assert len(jobs) == 1
    assert jobs[0].id == "456"
    assert jobs[0].description == "<p>Build Java services.</p>"
    assert jobs[0].title == "Software Engineer"
    assert jobs[0].location == "Mumbai"
    assert mock_fetch_html.call_count == 2


@patch.object(SuccessFactorsAdapter, "_fetch_job_detail")
@patch.object(SuccessFactorsAdapter, "_fetch_html")
def test_notified_successfactors_fallback_skips_detail_fetch(
    mock_fetch_html,
    mock_fetch_job_detail,
    capsys,
):
    adapter = SuccessFactorsAdapter()
    company = _company(
        ProviderType.SUCCESSFACTORS,
        base_url="https://careers.ey.com",
        listing_path="/ey/search/",
        page_size=25,
        search_location_param="city",
        search_locations=["Mumbai"],
        listing_row_selector="tr.data-row",
        job_title_selector='td.colTitle a[href*="/job/"]',
        job_location_selector="td.colLocation",
    )
    mock_fetch_html.return_value = (
        '<table><tr class="data-row"><td class="colTitle">'
        '<a href="/ey/job/Mumbai-Engineer/456/">Software Engineer</a>'
        '</td><td class="colLocation"></td></tr></table>'
    )

    jobs = adapter.fetch_job_inventory(
        company,
        is_notified_url=lambda url: url.endswith("/456/"),
    )

    assert len(jobs) == 1
    assert jobs[0].id == "456"
    assert str(jobs[0].url).endswith("/456/")
    assert jobs[0].title == "Previously notified posting"
    mock_fetch_html.assert_called_once()
    mock_fetch_job_detail.assert_not_called()
    assert "submitted_urls=0" in capsys.readouterr().out


@patch.object(SuccessFactorsAdapter, "_fetch_job_detail")
@patch.object(SuccessFactorsAdapter, "_fetch_html")
def test_unseen_successfactors_fallback_still_fetches_detail(
    mock_fetch_html,
    mock_fetch_job_detail,
):
    adapter = SuccessFactorsAdapter()
    company = _company(
        ProviderType.SUCCESSFACTORS,
        base_url="https://careers.ey.com",
        listing_path="/ey/search/",
        page_size=25,
        search_location_param="city",
        search_locations=["Mumbai"],
        listing_row_selector="tr.data-row",
        job_title_selector='td.colTitle a[href*="/job/"]',
        job_location_selector="td.colLocation",
    )
    mock_fetch_html.return_value = (
        '<table><tr class="data-row"><td class="colTitle">'
        '<a href="/ey/job/Mumbai-Engineer/456/">Software Engineer</a>'
        '</td><td class="colLocation"></td></tr></table>'
    )
    mock_fetch_job_detail.return_value = (
        Job(
            id="456",
            title="Software Engineer",
            company=company.name,
            location="Mumbai",
            url="https://careers.ey.com/ey/job/Mumbai-Engineer/456/",
        ),
        "parsed",
    )

    jobs = adapter.fetch_job_inventory(
        company,
        is_notified_url=lambda _url: False,
    )

    assert len(jobs) == 1
    assert jobs[0].title == "Software Engineer"
    mock_fetch_job_detail.assert_called_once()


def test_fetch_html_reuses_session_on_the_current_thread():
    from unittest.mock import Mock

    adapter = SuccessFactorsAdapter()
    company = _company(ProviderType.SUCCESSFACTORS)
    response = Mock(
        status_code=200,
        url="https://example.com/job/1/",
        headers={},
        text="page",
    )
    session = Mock()
    session.get.return_value = response

    with patch(
        "src.providers.successfactors.requests.Session",
        return_value=session,
    ) as session_factory:
        assert adapter._fetch_html("https://example.com/job/1/", company) == "page"
        assert adapter._fetch_html("https://example.com/job/2/", company) == "page"

    session_factory.assert_called_once_with()
    assert session.get.call_count == 2
    session.headers.update.assert_called_once_with(adapter._headers())


@patch.object(SuccessFactorsAdapter, "_fetch_html")
def test_detail_diagnostics_count_request_failures(
    mock_fetch_html,
    capsys,
):
    adapter = SuccessFactorsAdapter()
    company = _company(
        ProviderType.SUCCESSFACTORS,
        base_url="https://careers.example.com",
        listing_path="/search/",
        page_size=25,
    )
    mock_fetch_html.side_effect = [
        '<a href="/job/Mumbai-Engineer/1/">Job</a>',
        requests.Timeout("detail timed out"),
    ]

    assert adapter.fetch_jobs(company) == []

    diagnostics = capsys.readouterr().out
    assert (
        "phase=details workers=8 submitted_urls=1 parsed=0 "
        "request_failures=1 missing_title=0 unexpected_errors=0"
    ) in diagnostics


def test_extract_location_falls_back_to_nomura_url():
    adapter = SuccessFactorsAdapter()

    location = adapter._extract_location(
        "<html><body>No location field</body></html>",
        (
            "https://careers.nomura.com/"
            "Nomura/job/"
            "Mumbai-Software-Engineer/"
            "1421393100/"
        ),
    )

    assert location == "Mumbai"


def test_extract_location_from_generic_successfactors_url():
    adapter = SuccessFactorsAdapter()

    location = adapter._extract_location(
        (
            "<html><body>"
            "No structured location field"
            "</body></html>"
        ),
        (
            "https://careers.capgemini.com/"
            "job/Mumbai-SAP-Concur/"
            "1389183133/"
        ),
    )

    assert location == "Mumbai"


def test_extract_location_from_ltm_successfactors_url():
    adapter = SuccessFactorsAdapter()

    location = adapter._extract_location(
        (
            "<html><body>"
            "No structured location field"
            "</body></html>"
        ),
        (
            "https://careers.ltm.com/"
            "job/Bengaluru-Senior-Software-Engineer-Karn/"
            "679605001/"
        ),
    )

    assert location == "Bengaluru"


def test_extract_location_prefers_successfactors_city_property():
    adapter = SuccessFactorsAdapter()
    page_html = """
    <div class="col-xs-12">
        <span class="joblayouttoken-label">Location:</span>
        <span data-careersite-propertyid="city">Bengaluru</span>
    </div>
    <div class="col-xs-12">
        <span class="joblayouttoken-label">Other locations:</span>
        <span data-careersite-propertyid="customfield3">
            Primary Location Only
        </span>
    </div>
    <div class="col-xs-12">
        <span class="joblayouttoken-label">Salary:</span>
        <span>Competitive</span>
    </div>
    """

    location = adapter._extract_location(
        page_html,
        "https://careers.ey.com/ey/job/Bengaluru-Analyst/123/",
    )

    assert location == "Bengaluru"


def test_extract_location_uses_exact_label_value_pair():
    adapter = SuccessFactorsAdapter()
    page_html = """
    <div class="col-xs-12">
        <span class="joblayouttoken-label">Location:</span>
        <span>Bengaluru</span>
    </div>
    <div class="col-xs-12">
        <span class="joblayouttoken-label">Other locations:</span>
        <span>Primary Location Only</span>
    </div>
    <div class="col-xs-12">
        <span class="joblayouttoken-label">Salary:</span>
        <span>Competitive</span>
    </div>
    """

    location = adapter._extract_location(
        page_html,
        "https://careers.ey.com/ey/job/Bengaluru-Analyst/123/",
    )

    assert location == "Bengaluru"


def test_ey_listing_uses_india_city_facets_and_query_pagination():
    adapter = SuccessFactorsAdapter()
    company = _company(
        ProviderType.SUCCESSFACTORS,
        base_url="https://careers.ey.com",
        listing_path="/ey/search/",
        page_size=25,
        pagination_mode="query",
        pagination_param="startrow",
        search_location_param="optionsFacetsDD_city",
        search_locations=["Mumbai", "Bengaluru", "Bangalore"],
        search_params={
            "q": "",
            "optionsFacetsDD_country": "IN",
            "locale": "en_GB",
        },
    )

    assert adapter._listing_url(company, 0, "Mumbai") == (
        "https://careers.ey.com/ey/search/"
        "?optionsFacetsDD_city=Mumbai&q="
        "&optionsFacetsDD_country=IN&locale=en_GB"
    )
    assert adapter._listing_url(company, 25, "Bengaluru") == (
        "https://careers.ey.com/ey/search/"
        "?optionsFacetsDD_city=Bengaluru&q="
        "&optionsFacetsDD_country=IN&locale=en_GB&startrow=25"
    )


def test_location_from_job_url():
    adapter = SuccessFactorsAdapter()

    assert (
        adapter._location_from_job_url(
            (
                "https://careers.capgemini.com/"
                "job/Mumbai-SAP-Concur/"
                "1389183133/"
            )
        )
        == "Mumbai"
    )

    assert (
        adapter._location_from_job_url(
            (
                "https://careers.ltm.com/"
                "job/Bengaluru-Senior-Software-Engineer-Karn/"
                "679605001/"
            )
        )
        == "Bengaluru"
    )

    assert (
        adapter._location_from_job_url(
            "https://jobs.atos.net/job/Navi-Mumbai-SENIOR-CONSULTANT/"
            "1452371233/"
        )
        == "Navi Mumbai"
    )


def test_successfactors_search_location_filter():
    adapter = SuccessFactorsAdapter()

    locations = [
        "Mumbai",
        "Bangalore",
        "Bengaluru",
    ]

    assert adapter._matches_search_locations(
        (
            "https://careers.capgemini.com/"
            "job/Mumbai-SAP-Concur/"
            "1389183133/"
        ),
        locations,
    )

    assert adapter._matches_search_locations(
        (
            "https://careers.capgemini.com/"
            "job/Bangalore-Java-Developer/"
            "123456/"
        ),
        locations,
    )

    assert not adapter._matches_search_locations(
        (
            "https://careers.capgemini.com/"
            "job/Pune-Java-Developer/"
            "123456/"
        ),
        locations,
    )


@patch.object(
    SuccessFactorsAdapter,
    "_fetch_html",
)
def test_location_filter_does_not_stop_pagination(
    mock_fetch_html,
):
    adapter = SuccessFactorsAdapter()

    company = _company(
        ProviderType.SUCCESSFACTORS,
        base_url=(
            "https://careers.example.com"
        ),
        listing_path="/search/",
        page_size=2,
        pagination_mode="query",
        pagination_param="startrow",
        search_locations=[
            "Mumbai",
        ],
    )

    mock_fetch_html.side_effect = [
        """
        <a href="/job/Pune-One/1/">One</a>
        <a href="/job/Pune-Two/2/">Two</a>
        """,
        """
        <a href="/job/Mumbai-Three/3/">Three</a>
        """,
    ]

    urls = adapter._fetch_raw(
        company
    )

    assert urls == [
        (
            "https://careers.example.com/"
            "job/Mumbai-Three/3/"
        )
    ]

    assert mock_fetch_html.call_count == 2

def test_extract_location_rejects_job_description_text():
    adapter = SuccessFactorsAdapter()

    page_html = """
    <html>
        <body>
            Location:
            Knowledge of Equity Trading Markets –
            especially Compliance related issues and
            challenges Python
        </body>
    </html>
    """

    location = adapter._extract_location(
        page_html,
        (
            "https://careers.nomura.com/"
            "Nomura/job/"
            "Mumbai-Software-Engineer/"
            "1421393100/"
        ),
    )

    assert location == "Mumbai"


def test_scoped_extraction_excludes_promotion_and_deduplicates():
    page = '''
    <nav><a href="/job/Returnship/58332844/">Returnship</a></nav>
    <div class="job-row"><a class="job-link" href="/job/Mumbai-Java/111/">Java</a></div>
    <div class="job-row"><a class="job-link" href="/job/Pune-Java/222/">Java</a></div>
    <div class="job-row"><a class="job-link" href="/job/Mumbai-Java/111/">Again</a></div>
    '''

    adapter = SuccessFactorsAdapter()

    assert len(
        adapter._extract_job_urls(
            page,
            "https://example.com",
        )
    ) == 3

    assert adapter._extract_job_urls(
        page,
        "https://example.com",
        ".job-row a.job-link",
    ) == [
        "https://example.com/job/Mumbai-Java/111/",
        "https://example.com/job/Pune-Java/222/",
    ]


def test_scoped_extraction_invalid_selector():
    import pytest

    with pytest.raises(
        ValueError,
        match="Invalid job_link_selector",
    ):
        SuccessFactorsAdapter()._extract_job_urls(
            '<a href="/job/X/1/">x</a>',
            "https://example.com",
            "a[",
        )


@patch.object(SuccessFactorsAdapter, "_fetch_html")
def test_scoped_pagination_stops_after_short_page(mock_fetch_html):
    company = _company(
        ProviderType.SUCCESSFACTORS,
        base_url="https://example.com",
        listing_path="/go/jobs/",
        page_size=2,
        job_link_selector=".job-row a",
    )

    mock_fetch_html.side_effect = [
        '<div class="job-row"><a href="/job/A/1/">A</a></div>'
        '<div class="job-row"><a href="/job/B/2/">B</a></div>'
        '<nav><a href="/job/Returnship/58332844/">Promo</a></nav>',

        '<div class="job-row"><a href="/job/C/3/">C</a></div>'
        '<nav><a href="/job/Returnship/58332844/">Promo</a></nav>',
    ]

    urls = SuccessFactorsAdapter()._fetch_raw(company)

    assert urls == [
        "https://example.com/job/A/1/",
        "https://example.com/job/B/2/",
        "https://example.com/job/C/3/",
    ]

    assert mock_fetch_html.call_count == 2


@patch.object(SuccessFactorsAdapter, "_fetch_html")
def test_first_listing_page_without_links_or_empty_marker_fails(mock_fetch_html):
    company = _company(
        ProviderType.SUCCESSFACTORS,
        base_url="https://example.com",
        listing_path="/go/jobs/",
    )
    mock_fetch_html.return_value = "<html><body>Unexpected login page</body></html>"

    with pytest.raises(RuntimeError, match="no job links"):
        SuccessFactorsAdapter()._fetch_raw(company)


@patch.object(SuccessFactorsAdapter, "_fetch_html")
def test_explicit_successfactors_empty_state_is_valid(mock_fetch_html):
    company = _company(
        ProviderType.SUCCESSFACTORS,
        base_url="https://example.com",
        listing_path="/go/jobs/",
    )
    mock_fetch_html.return_value = (
        "<html><body>No jobs found</body></html>"
    )

    assert SuccessFactorsAdapter()._fetch_raw(company) == []


_EY_DETAIL = (
    "<html><title>Software Engineer Job Details | EY</title>"
    '<body><span class="jobdescription"><p>Build Java Spring Boot services.</p>'
    "<p>Requires 3 years of experience.</p></span></body></html>"
)


def _ey_row_job(url="https://careers.ey.com/ey/job/Mumbai-Engineer/456/") -> Job:
    # Listing rows give title and location only, no description.
    return Job(
        id="456",
        title="Software Engineer",
        company="Test Co",
        location="Mumbai, MH, IN",
        url=url,
    )


def _ey_company() -> Company:
    return _company(
        ProviderType.SUCCESSFACTORS,
        base_url="https://careers.ey.com",
        listing_path="/ey/search/",
    )


@patch.object(SuccessFactorsAdapter, "_fetch_html", return_value=_EY_DETAIL)
def test_fetch_description_reads_posting_body_from_detail_page(mock_fetch_html):
    company = _ey_company()
    job = _ey_row_job()

    description, attempts, retry_after = SuccessFactorsAdapter().fetch_description(
        company, job, 5,
    )

    assert description == (
        "<p>Build Java Spring Boot services.</p>"
        "<p>Requires 3 years of experience.</p>"
    )
    assert (attempts, retry_after) == (1, 0.0)
    mock_fetch_html.assert_called_once_with(str(job.url), company)


@pytest.mark.parametrize(
    ("url", "remaining"),
    [
        ("https://careers.ey.com/ey/job/Mumbai-Engineer/456/", 0),
        ("https://other.example.com/ey/job/Mumbai-Engineer/456/", 5),
    ],
    ids=["no_budget", "foreign_host"],
)
@patch.object(SuccessFactorsAdapter, "_fetch_html")
def test_fetch_description_makes_no_request_outside_budget_or_host(
    mock_fetch_html, url, remaining,
):
    result = SuccessFactorsAdapter().fetch_description(
        _ey_company(), _ey_row_job(url), remaining,
    )

    assert result == (None, 0, 0.0)
    mock_fetch_html.assert_not_called()


@pytest.mark.parametrize(
    ("error", "retry_after"),
    [
        (
            ProviderTemporaryError(
                "Test Co", "SuccessFactors", "429", status=429, retry_after="120",
            ),
            120.0,
        ),
        (ProviderNotFoundError("Test Co", "SuccessFactors", "https://careers.ey.com/x"), 0.0),
        (requests.ConnectionError("reset"), 0.0),
    ],
    ids=["rate_limited", "not_found", "transport"],
)
@patch.object(SuccessFactorsAdapter, "_fetch_html")
def test_fetch_description_failures_return_none_for_deferral(
    mock_fetch_html, error, retry_after,
):
    mock_fetch_html.side_effect = error

    result = SuccessFactorsAdapter().fetch_description(_ey_company(), _ey_row_job(), 5)

    assert result == (None, 1, retry_after)


@patch.object(
    SuccessFactorsAdapter,
    "_fetch_html",
    return_value="<html><title>Search Jobs | EY</title><body>Expired</body></html>",
)
def test_fetch_description_without_body_element_returns_none(_mock_fetch_html):
    assert SuccessFactorsAdapter().fetch_description(
        _ey_company(), _ey_row_job(), 5,
    ) == (None, 1, 0.0)


@patch.object(SuccessFactorsAdapter, "_fetch_html", return_value=_EY_DETAIL)
def test_listing_row_jobs_get_descriptions_through_career_focus(mock_fetch_html):
    from src.detail_queue import CompanyDetailQueue
    from src.main import _run_company

    company = _ey_company()
    job = _ey_row_job()
    queue = CompanyDetailQueue({}, now=1_000)

    with (
        patch("src.main._fetch_jobs_with_recovery", return_value=([job], None)),
        patch("src.career_focus._fetch_description") as page_fetch,
    ):
        result = _run_company(
            company,
            adapter=SuccessFactorsAdapter(),
            job_filter=JobFilter(career_focus=True),
            recovery_store=None,
            recovery_settings={},
            detail_queue=queue,
        )

    page_fetch.assert_not_called()
    mock_fetch_html.assert_called_once()
    assert [match.tech_tags for match in result.matching] == [["Java", "Spring Boot"]]
    assert len(queue.records) == 1
