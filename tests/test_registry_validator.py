import pytest

from models.company import (
    ProviderStatus,
    ProviderType,
)
from research.loader import load_registry
from research.validator import validate_registry
from src.main import _ADAPTERS
from src.providers.capco import CapcoAdapter
from src.providers.eightfold import EightfoldAdapter


@pytest.fixture
def registry():
    return load_registry()


def test_registry_is_valid(registry):
    validate_registry(registry)


def test_bnpparibas_remains_disabled_until_implemented(registry):
    company = next(
        company
        for company in registry.companies
        if company.id == "bnpparibas"
    )

    assert not company.enabled
    assert company.provider.type == ProviderType.UNKNOWN
    assert company.provider.status == ProviderStatus.RESEARCH_PENDING


def test_postman_uses_verified_workday_configuration(
    registry,
):
    company = next(
        company
        for company in registry.companies
        if company.id == "postman"
    )

    assert company.provider.type == ProviderType.WORKDAY
    assert company.provider.status == ProviderStatus.VERIFIED
    assert company.provider.config.tenant == "postman"
    assert company.provider.config.cluster == "wd108"
    assert company.provider.config.board == "careers"


def test_nasdaq_uses_verified_greenhouse_configuration(registry):
    company = next(
        company
        for company in registry.companies
        if company.id == "nasdaq"
    )

    assert company.provider.type == ProviderType.GREENHOUSE
    assert company.provider.status == ProviderStatus.VERIFIED
    assert company.provider.config.board == "nasdaq"


def test_freshworks_uses_smartrecruiters(
    registry,
):
    company = next(
        company
        for company
        in registry.companies
        if company.id
        == "freshworks"
    )

    assert (
        company.provider.type
        == ProviderType.SMARTRECRUITERS
    )

    assert (
        company.provider.config.
        company_identifier
        == "Freshworks"
    )


def test_sutherland_uses_tested_smartrecruiters_configuration(
    registry,
):
    company = next(
        company
        for company in registry.companies
        if company.id == "sutherland"
    )

    assert company.enabled
    assert company.name == "Sutherland"
    assert company.provider.type == ProviderType.SMARTRECRUITERS
    assert company.provider.status == ProviderStatus.TESTED
    assert company.provider.config.company_identifier == "Sutherland"
    assert str(company.career_page) == (
        "https://careers.smartrecruiters.com/Sutherland"
    )


def test_capgemini_uses_official_location_facets(registry):
    company = next(
        company
        for company in registry.companies
        if company.id == "capgemini"
    )

    assert company.provider.status == ProviderStatus.PARTIAL
    assert company.provider.config.search_location_param == (
        "optionsFacetsDD_location"
    )
    assert company.provider.config.search_locations == [
        "Mumbai, IN",
        "Mumbai (ex Bombay), IN",
        "Navi Mumbai, IN",
        "Bangalore, IN",
    ]


def test_ey_uses_successfactors_city_scoped_search(registry):
    company = next(
        company
        for company in registry.companies
        if company.id == "ey"
    )

    assert company.enabled
    assert company.provider.type == ProviderType.SUCCESSFACTORS
    assert company.provider.status == ProviderStatus.VERIFIED
    assert company.provider.config.base_url == "https://careers.ey.com"
    assert company.provider.config.listing_path == "/ey/search/"
    assert company.provider.config.search_location_param == (
        "optionsFacetsDD_city"
    )
    assert company.provider.config.search_locations == [
        "Mumbai",
        "Bengaluru",
        "Bangalore",
    ]
    assert company.provider.config.search_params[
        "optionsFacetsDD_country"
    ] == "IN"


def test_navi_uses_verified_turbohire_board(
    registry,
):
    company = next(
        company
        for company
        in registry.companies
        if company.id == "navi"
    )

    assert (
        company.provider.type
        == ProviderType.TURBOHIRE
    )

    assert (
        company.provider.status
        == ProviderStatus.VERIFIED
    )

    assert (
        company.provider.config.base_url
        == "https://navi.turbohire.co"
    )

    assert (
        company.provider.config.organization
        == "navi"
    )


def test_weatherford_uses_oracle_cx(
    registry,
):
    company = next(
        company
        for company
        in registry.companies
        if company.id
        == "weatherford"
    )

    assert (
        company.provider.type
        == ProviderType.ORACLE
    )

    config = (
        company.provider.config
    )

    assert config.host == (
        "fa-exmi-saasfaprod1."
        "fa.ocs.oraclecloud.com"
    )

    assert len(
        config.sites
    ) == 1

    site = config.sites[0]

    assert (
        site.site_number
        == "CX_1"
    )

    assert (
        site.site_path
        == "CX_1"
    )

    assert site.enabled is True


def test_weatherford_uses_oracle_cx(
    registry,
):
    company = next(
        company
        for company
        in registry.companies
        if company.id
        == "weatherford"
    )

    assert (
        company.provider.type
        == ProviderType.ORACLE
    )

    config = (
        company.provider.config
    )

    assert config.host == (
        "fa-exmi-saasfaprod1."
        "fa.ocs.oraclecloud.com"
    )

    assert len(
        config.sites
    ) == 1

    site = config.sites[0]

    assert (
        site.site_number
        == "CX_1"
    )

    assert (
        site.site_path
        == "CX_1"
    )

    assert site.enabled is True


def test_duckcreek_uses_verified_workday_configuration(registry):
    matches = [
        company
        for company in registry.companies
        if company.id == "duckcreek"
    ]

    assert len(matches) == 1

    company = matches[0]
    config = company.provider.config

    assert company.name == "Duck Creek Technologies"
    assert company.enabled is True
    assert company.priority == 1
    assert company.provider.type == ProviderType.WORKDAY
    assert company.provider.status == ProviderStatus.VERIFIED

    assert config.tenant == "duckcreek"
    assert config.cluster == "wd1"
    assert config.board == "duckcreekcareers"
    assert config.boards == []


def test_bakerhughes_uses_verified_workday_configuration(registry):
    matches = [
        company
        for company in registry.companies
        if company.id == "bakerhughes"
    ]

    assert len(matches) == 1

    company = matches[0]
    config = company.provider.config

    assert company.name == "Baker Hughes"
    assert company.enabled is True
    assert company.priority == 2
    assert company.provider.type == ProviderType.WORKDAY
    assert company.provider.status == ProviderStatus.VERIFIED

    assert config.tenant == "bakerhughes"
    assert config.cluster == "wd5"
    assert config.board == "BakerHughes"
    assert config.boards == []

    assert "Phenom" in company.notes
    assert "not yet verified" in company.notes


def test_pwc_india_uses_verified_workday_configuration(registry):
    company = next(
        company
        for company in registry.companies
        if company.id == "pwc_india"
    )

    assert company.name == "PwC India"
    assert company.enabled is True
    assert company.priority == 1
    assert company.provider.type == ProviderType.WORKDAY
    assert company.provider.status == ProviderStatus.VERIFIED
    assert str(company.career_page) == (
        "https://www.pwc.in/careers/job-search.html"
    )
    assert company.provider.config.tenant == "pwc"
    assert company.provider.config.cluster == "wd3"
    assert company.provider.config.board == "Global_Experienced_Careers"
    assert company.provider.config.boards == []
    assert company.locations == []
    assert company.roles == []
    assert "global inventory" in company.notes


def test_cisco_uses_verified_workday_configuration(registry):
    matches = [
        company
        for company in registry.companies
        if company.id == "cisco"
    ]

    assert len(matches) == 1

    company = matches[0]
    config = company.provider.config

    assert company.name == "Cisco"
    assert company.enabled is True
    assert company.provider.type == ProviderType.WORKDAY
    assert company.provider.status == ProviderStatus.VERIFIED
    assert config.tenant == "cisco"
    assert config.cluster == "wd5"
    assert config.board == "Cisco_Careers"
    assert config.boards == []
    assert company.locations == []
    assert company.roles == []


def test_mphasis_uses_verified_ripplehire_configuration(registry):
    company = next(
        company
        for company in registry.companies
        if company.id == "mphasis"
    )

    assert company.name == "Mphasis"
    assert company.enabled is True
    assert company.provider.type.value == "ripplehire"
    assert company.provider.status == ProviderStatus.VERIFIED
    assert str(company.career_page) == (
        "https://careers.mphasis.com/home/"
        "hot-jobs/location-search/india.html"
    )
    assert company.provider.config.base_url == (
        "https://mphasis.ripplehire.com/candidate"
    )
    assert company.provider.config.landing_url == (
        "https://mphasis.ripplehire.com/ripplehire/careers"
    )
    assert company.provider.config.token is None
    assert company.provider.config.source == "CAREERSITE"
    assert company.provider.config.page_size == 25
    assert company.provider.config.max_pages == 100


def test_morganstanley_uses_verified_eightfold_configuration(registry):
    matches = [
        company
        for company in registry.companies
        if company.id == "morganstanley"
    ]

    assert len(matches) == 1

    company = matches[0]
    config = company.provider.config

    assert company.name == "Morgan Stanley"
    assert company.enabled is True
    assert company.priority == 2
    assert company.category.value == "Banking"
    assert company.provider.type == ProviderType.EIGHTFOLD
    assert company.provider.status == ProviderStatus.IMPLEMENTED
    assert str(company.career_page) == (
        "https://morganstanley.eightfold.ai/careers/search"
    )
    assert config.base_url == "https://morganstanley.eightfold.ai"
    assert config.domain == "morganstanley.com"
    assert config.search_location == "India"
    assert company.supports_remote is False
    assert isinstance(
        _ADAPTERS[company.provider.type],
        EightfoldAdapter,
    )


def test_imc_uses_verified_greenhouse_configuration(registry):
    company = next(
        company
        for company in registry.companies
        if company.id == "imc"
    )

    assert company.name == "IMC Trading"
    assert company.enabled is True
    assert company.priority == 1
    assert company.category.value == "FinTech"
    assert company.provider.type == ProviderType.GREENHOUSE
    assert company.provider.status == ProviderStatus.VERIFIED
    assert company.provider.config.board == "imc"
    assert str(company.career_page) == (
        "https://www.imc.com/in/search-careers"
    )


def test_microsoft_eightfold_remains_disabled(registry):
    company = next(
        company
        for company in registry.companies
        if company.id == "microsoft"
    )

    assert company.provider.type == ProviderType.EIGHTFOLD
    assert company.enabled is False
    assert company.provider.config.domain == "microsoft.com"


def test_new_workday_companies_have_unique_ids(registry):
    ids = [company.id for company in registry.companies]

    assert ids.count("duckcreek") == 1
    assert ids.count("bakerhughes") == 1
    assert len(ids) == len(set(ids))


def test_capco_uses_verified_provider_configuration(registry):
    company = next(
        company
        for company in registry.companies
        if company.id == "capco"
    )

    assert company.name == "Capco"
    assert company.enabled is True
    assert company.category.value == "Consulting"
    assert company.provider.type == ProviderType.CAPCO
    assert company.provider.status == ProviderStatus.VERIFIED
    assert company.provider.config.page_size == 100
    assert str(company.career_page) == (
        "https://www.capco.com/Careers/Job-Search"
    )
    assert isinstance(
        _ADAPTERS[company.provider.type],
        CapcoAdapter,
    )
