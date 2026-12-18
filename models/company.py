from enum import Enum

from pydantic import BaseModel, ConfigDict, Field, HttpUrl


class CompanyCategory(str, Enum):
    FINTECH = "FinTech"
    SAAS = "SaaS"
    AI = "AI"
    BANKING = "Banking"
    PAYMENTS = "Payments"
    ECOMMERCE = "E-Commerce"
    PRODUCT = "Product"
    DEVELOPER_TOOLS = "Developer Tools"
    CONSULTING = "Consulting"


class ProviderType(str, Enum):
    UNKNOWN = "unknown"
    GREENHOUSE = "greenhouse"
    LEVER = "lever"
    WORKDAY = "workday"
    ATLASSIAN = "atlassian"
    ASHBY = "ashby"
    SMARTRECRUITERS = "smartrecruiters"
    EIGHTFOLD = "eightfold"
    ORACLE = "oracle"
    HIGHER = "higher"
    SUCCESSFACTORS = "successfactors"
    KULA = "kula"
    TALENTBREW = "talentbrew"
    ALGOLIA = "algolia"
    BANKOFAMERICA = "bankofamerica"
    PHONEPE = "phonepe"
    DARWINBOX = "darwinbox"
    TURBOHIRE = "turbohire"
    KEKA = "keka"
    COGNIZANT = "cognizant"
    CAPCO = "capco"
    PHENOM = "phenom"
    ZOHO_RECRUIT = "zoho_recruit"
    FYND = "fynd"
    INFOSYS = "infosys"
    HCLTECH = "hcltech"
    IBM = "ibm"
    PUBLICIS_SAPIENT = "publicis_sapient"
    RIPPLEHIRE = "ripplehire"
    ZWAYAM = "zwayam"
    CUSTOM = "custom"


class ProviderStatus(str, Enum):
    RESEARCH_PENDING = "research_pending"
    PARTIAL = "partial"
    VERIFIED = "verified"
    IMPLEMENTED = "implemented"
    TESTED = "tested"

class OracleSiteConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    site_number: str
    site_path: str
    public_url_prefix: str | None = None
    enabled: bool = True

class ProviderConfig(BaseModel):
    model_config = ConfigDict(extra="allow")

    board: str | None = None
    boards: list[str] = Field(
        default_factory=list
    )
    tenant: str | None = None
    organization: str | None = None
    cluster: str | None = None
    company_identifier: str | None = None

    host: str | None = None
    api_host: str | None = None
    sites: list[OracleSiteConfig] = Field(default_factory=list)

    graphql_url: str | None = None
    public_base_url: str | None = None

    base_url: str | None = None
    landing_url: str | None = None
    api_url: str | None = None
    page_name: str | None = None
    source: str | None = None
    listing_path: str | None = None
    page_size: int | None = None
    max_pages: int | None = Field(default=None, ge=1, le=500)
    pagination_mode: str | None = None
    pagination_param: str | None = None

    app_id: str | None = None
    api_key: str | None = None
    index_name: str | None = None
    token: str | None = None

    config_url: str | None = None
    source_id: str | None = None

    job_link_selector: str | None = None
    listing_row_selector: str | None = None
    job_title_selector: str | None = None
    job_location_selector: str | None = None
    detail_limit: int | None = Field(
        default=None,
        ge=1,
        le=500,
    )
    search_params: dict[str, str | int] = Field(
        default_factory=dict
    )
    search_terms: list[str] | None = None
    search_location: str | None = None
    search_location_param: str | None = None
    search_locations: list[str] = Field(
        default_factory=list
    )

class Provider(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: ProviderType = ProviderType.UNKNOWN
    status: ProviderStatus = ProviderStatus.RESEARCH_PENDING
    config: ProviderConfig = Field(default_factory=ProviderConfig)


class Company(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    name: str
    category: CompanyCategory
    priority: int = Field(ge=1, le=3)
    enabled: bool = True

    career_page: HttpUrl

    provider: Provider = Field(default_factory=Provider)

    locations: list[str] = Field(default_factory=list)
    roles: list[str] = Field(default_factory=list)

    supports_remote: bool = False

    notes: str = ""
