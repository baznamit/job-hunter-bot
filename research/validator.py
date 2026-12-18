"""
Validate ATS configurations discovered by the research system.

Discovery and validation are intentionally separate:

    discover -> candidate configuration
             -> validate against real ATS API
             -> usable configuration

A candidate is considered valid only when the corresponding provider
adapter can successfully fetch from it.
"""

from pydantic import ValidationError

from models import CompanyRegistry, DetectionResult
from models.company import (
    Company,
    Provider,
    ProviderConfig,
    ProviderStatus,
    ProviderType,
)
from src.providers import (
    AlgoliaAdapter,
    AtlassianAdapter,
    AshbyAdapter,
    BankOfAmericaAdapter,
    CapcoAdapter,
    EightfoldAdapter,
    GreenhouseAdapter,
    HigherAdapter,
    KekaAdapter,
    LeverAdapter,
    OracleAdapter,
    PhenomAdapter,
    PhonePeAdapter,
    RippleHireAdapter,
    SmartRecruitersAdapter,
    SuccessFactorsAdapter,
    TalentBrewAdapter,
    WorkdayAdapter,
    ZwayamAdapter,
)
from src.providers.exceptions import ProviderError


_ADAPTERS = {
    ProviderType.ATLASSIAN: AtlassianAdapter(),
    ProviderType.GREENHOUSE: GreenhouseAdapter(),
    ProviderType.LEVER: LeverAdapter(),
    ProviderType.ASHBY: AshbyAdapter(),
    ProviderType.WORKDAY: WorkdayAdapter(),
    ProviderType.SMARTRECRUITERS: SmartRecruitersAdapter(),
    ProviderType.ORACLE: OracleAdapter(),
    ProviderType.RIPPLEHIRE: RippleHireAdapter(),
    ProviderType.HIGHER: HigherAdapter(),
    ProviderType.SUCCESSFACTORS: SuccessFactorsAdapter(),
    ProviderType.TALENTBREW: TalentBrewAdapter(),
    ProviderType.ALGOLIA: AlgoliaAdapter(),
    ProviderType.BANKOFAMERICA: BankOfAmericaAdapter(),
    ProviderType.PHONEPE: PhonePeAdapter(),
    ProviderType.KEKA: KekaAdapter(),
    ProviderType.EIGHTFOLD: EightfoldAdapter(),
    ProviderType.ZWAYAM: ZwayamAdapter(),
    ProviderType.CAPCO: CapcoAdapter(),
    ProviderType.PHENOM: PhenomAdapter(),
}


def _candidate_config(result: DetectionResult) -> dict[str, str]:
    """
    Convert a DetectionResult into provider configuration.

    Structured config is preferred. `identifier` remains as a fallback
    for older detectors/probers.
    """

    if result.config:
        return dict(result.config)

    if result.identifier is None:
        return {}

    if result.provider in (
        ProviderType.GREENHOUSE,
        ProviderType.LEVER,
    ):
        return {"board": result.identifier}

    if result.provider is ProviderType.ASHBY:
        return {"organization": result.identifier}

    return {}


def build_candidate_company(
    company: Company,
    result: DetectionResult,
) -> Company | None:
    """
    Return a copy of Company using the discovered provider configuration.

    The original Company object is never modified.
    """

    adapter = _ADAPTERS.get(result.provider)

    if adapter is None:
        return None

    config = _candidate_config(result)

    if not config:
        return None

    try:
        provider_config = ProviderConfig(**config)

        provider = Provider(
            type=result.provider,
            status=ProviderStatus.PARTIAL,
            config=provider_config,
        )

        return company.model_copy(
            update={"provider": provider},
            deep=True,
        )

    except ValidationError:
        return None


def validate_candidate(
    company: Company,
    result: DetectionResult,
) -> Company | None:
    """
    Validate a discovered ATS configuration against the real provider.

    Returns a temporary Company containing the discovered provider
    configuration when validation succeeds.

    Returns None when:
    - provider isn't implemented
    - discovered config is incomplete
    - ATS endpoint rejects the candidate
    - network/provider validation fails

    This function never modifies companies.json.
    """

    candidate = build_candidate_company(company, result)

    if candidate is None:
        return None

    adapter = _ADAPTERS.get(candidate.provider.type)

    if adapter is None:
        return None

    try:
        valid = adapter.validate(candidate)
    except ProviderError:
        return None
    except Exception:
        return None

    if not valid:
        return None

    return candidate

def validate_registry(registry: CompanyRegistry) -> None:
    """
    Validate that every company in the registry has a structurally
    complete provider configuration for its provider type.
    """

    for company in registry.companies:
        provider = company.provider
        config = provider.config

        if provider.status == ProviderStatus.RESEARCH_PENDING:
            continue

        if provider.type == ProviderType.UNKNOWN:
            continue

        if provider.type in (
            ProviderType.GREENHOUSE,
            ProviderType.LEVER,
        ):
            if not config.board:
                raise ValueError(
                    f"{company.name}: {provider.type.value} "
                    "provider requires config.board"
                )

        elif provider.type == ProviderType.ASHBY:
            if not config.organization:
                raise ValueError(
                    f"{company.name}: Ashby provider requires "
                    "config.organization"
                )

        elif provider.type == ProviderType.SMARTRECRUITERS:
            if not config.company_identifier:
                raise ValueError(
                    f"{company.name}: SmartRecruiters provider "
                    "requires config.company_identifier"
                )

        elif provider.type == ProviderType.HIGHER:
            missing = []

            if not config.graphql_url:
                missing.append("graphql_url")

            if not config.public_base_url:
                missing.append("public_base_url")

            if missing:
                raise ValueError(
                    f"{company.name}: Higher provider is missing "
                    f"config fields: {', '.join(missing)}"
                )

        elif provider.type == ProviderType.SUCCESSFACTORS:
            missing = []

            if not config.base_url:
                missing.append("base_url")

            if not config.listing_path:
                missing.append("listing_path")

            if missing:
                raise ValueError(
                    f"{company.name}: SuccessFactors provider "
                    f"is missing config fields: "
                    f"{', '.join(missing)}"
                )

        elif provider.type == ProviderType.RIPPLEHIRE:
            missing = []

            if not config.base_url:
                missing.append("base_url")

            if not config.token and not config.landing_url:
                missing.append("token or landing_url")
            elif config.token and config.landing_url:
                missing.append("only one of token or landing_url")

            if not config.source:
                missing.append("source")

            if missing:
                raise ValueError(
                    f"{company.name}: RippleHire provider is missing "
                    f"config fields: {', '.join(missing)}"
                )

        elif provider.type == ProviderType.ZWAYAM:
            missing = []

            if not config.base_url:
                missing.append("base_url")

            if not config.company_identifier:
                missing.append("company_identifier")

            if not (config.model_extra or {}).get("domain"):
                missing.append("domain")

            if not config.public_base_url:
                missing.append("public_base_url")

            if missing:
                raise ValueError(
                    f"{company.name}: Zwayam provider is missing "
                    f"config fields: {', '.join(missing)}"
                )

        elif provider.type == ProviderType.CAPCO:
            missing = []

            if not config.api_url:
                missing.append("api_url")

            if not config.public_base_url:
                missing.append("public_base_url")

            if missing:
                raise ValueError(
                    f"{company.name}: Capco provider is missing "
                    f"config fields: {', '.join(missing)}"
                )

        elif provider.type == ProviderType.ATLASSIAN:
            if not config.base_url:
                raise ValueError(
                    f"{company.name}: Atlassian provider "
                    "requires config.base_url"
                )

        elif provider.type == ProviderType.TALENTBREW:
            missing = []

            if not config.base_url:
                missing.append("base_url")

            if not config.page_size:
                missing.append("page_size")

            if missing:
                raise ValueError(
                    f"{company.name}: TalentBrew provider "
                    f"is missing config fields: "
                    f"{', '.join(missing)}"
                )

        elif provider.type == ProviderType.PHENOM:
            missing = []

            if not config.base_url:
                missing.append("base_url")

            if not config.search_terms:
                missing.append("search_terms")

            if not config.page_size:
                missing.append("page_size")

            if not config.max_pages:
                missing.append("max_pages")

            if missing:
                raise ValueError(
                    f"{company.name}: Phenom provider "
                    f"is missing config fields: "
                    f"{', '.join(missing)}"
                )
            
        elif provider.type == ProviderType.ALGOLIA:
            missing = []

            if not config.app_id:
                missing.append("app_id")

            if not config.api_key:
                missing.append("api_key")

            if not config.index_name:
                missing.append("index_name")

            if not config.base_url:
                missing.append("base_url")

            if missing:
                raise ValueError(
                    f"{company.name}: Algolia provider "
                    f"is missing config fields: "
                    f"{', '.join(missing)}"
                )

        elif provider.type == ProviderType.BANKOFAMERICA:
            if not config.base_url:
                raise ValueError(
                    f"{company.name}: Bank of America "
                    "provider requires config.base_url"
                )

        elif provider.type == ProviderType.PHONEPE:
            if not getattr(
                config,
                "api_url",
                None,
            ):
                raise ValueError(
                    f"{company.name}: PhonePe provider "
                    "requires config.api_url"
                )

        elif provider.type == ProviderType.KEKA:
            missing = []

            if not config.base_url:
                missing.append("base_url")

            if not getattr(
                config,
                "identifier",
                None,
            ):
                missing.append("identifier")

            if missing:
                raise ValueError(
                    f"{company.name}: Keka provider "
                    f"is missing config fields: "
                    f"{', '.join(missing)}"
                )

        elif provider.type == ProviderType.EIGHTFOLD:
            missing = []

            if not config.base_url:
                missing.append("base_url")

            domain = getattr(
                config,
                "domain",
                None,
            )

            if not domain:
                missing.append("domain")

            if missing:
                raise ValueError(
                    f"{company.name}: Eightfold provider "
                    f"is missing config fields: "
                    f"{', '.join(missing)}"
                )

        elif provider.type == ProviderType.ORACLE:
            missing = []

            if not config.host:
                missing.append("host")

            if not config.sites:
                missing.append("sites")

            if missing:
                raise ValueError(
                    f"{company.name}: Oracle provider is missing "
                    f"config fields: {', '.join(missing)}"
                )

            enabled_sites = [
                site
                for site in config.sites
                if site.enabled
            ]

            if not enabled_sites:
                raise ValueError(
                    f"{company.name}: Oracle provider requires "
                    "at least one enabled site"
                )

        elif provider.type == ProviderType.WORKDAY:
            missing = []

            if not config.tenant:
                missing.append("tenant")

            if not config.cluster:
                missing.append("cluster")

            if (
                not config.board
                and not config.boards
            ):
                missing.append(
                    "board or boards"
                )

            if missing:
                raise ValueError(
                    f"{company.name}: Workday provider is missing "
                    f"config fields: {', '.join(missing)}"
                )
