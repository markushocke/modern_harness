from pydantic import BaseModel, Field, model_validator
from uuid import UUID, uuid5, NAMESPACE_URL

PUBLIC_RESEARCH_ID = str(uuid5(NAMESPACE_URL, "modern-harness:public-research"))

class Fragment(BaseModel):
    source: str = Field(min_length=1, max_length=2048)
    text: str = Field(min_length=1, max_length=24000)
    line: int = Field(default=1, ge=1)
    offset: int = Field(default=0, ge=0)

class RepoScope(BaseModel):
    repository_id: str | None = Field(default=None, max_length=128)

class Search(RepoScope):
    query: str = Field(min_length=1, max_length=8000)
    limit: int = Field(default=5, ge=1, le=30)
    source: str | None = Field(default=None, max_length=2048)

class ContextSearch(BaseModel):
    query: str = Field(min_length=1, max_length=8000)
    repository_ids: list[UUID] = Field(min_length=1, max_length=9)
    limit: int = Field(default=3, ge=1, le=5)

    @model_validator(mode="after")
    def unique_scopes(self):
        if len(set(self.repository_ids)) != len(self.repository_ids):
            raise ValueError("Repository IDs must be distinct")
        return self


class SymbolSearch(RepoScope):
    symbol: str = Field(min_length=1, max_length=512)
    limit: int = Field(default=10, ge=1, le=100)
    source: str | None = Field(default=None, max_length=2048)


class SourceRef(RepoScope):
    source: str = Field(min_length=1, max_length=2048)
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=100, ge=1, le=250)


class SourceMetadata(BaseModel):
    repository_id: str = Field(min_length=1, max_length=128, pattern=r"^[a-f0-9-]{36}$")
    repository_name: str = Field(min_length=1, max_length=250)
    repository_root: str = Field(min_length=1, max_length=2048)
    relative_path: str = Field(min_length=1, max_length=2048)
    digest: str = Field(min_length=64, max_length=64, pattern=r"^[a-f0-9]{64}$")
    public_source: "PublicProvenance | None" = None

class PublicProvenance(BaseModel):
    requested_url: str = Field(max_length=2048)
    canonical_url: str = Field(max_length=2048)
    retrieved_at: str
    content_type: str
    raw_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    text_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    truncated: bool
    license_note: str = Field(min_length=1, max_length=500)
