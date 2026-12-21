from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, HttpUrl


class Job(BaseModel):
    """
    A normalized representation of a job posting, independent of the ATS.
    """

    model_config = ConfigDict(extra="forbid")

    id: str
    title: str
    company: str
    location: str
    url: HttpUrl

    posted_at: datetime | None = None
    location_unresolved: bool = Field(default=False, exclude=True, repr=False)
    department: str | None = None
    employment_type: str | None = None
    remote: bool = False
    description: str | None = Field(default=None, exclude=True, repr=False)
    description_incomplete: bool = Field(default=False, exclude=True, repr=False)
    source_metadata: dict[str, object] = Field(default_factory=dict, exclude=True, repr=False)
    role_designation: str | None = None
    source_minimum_years: int | None = None
    tech_tags: list[str] = Field(default_factory=list)
    minimum_years: float | None = None
    focus_rank: int = 2
