from pydantic import BaseModel, Field

class Fragment(BaseModel):
    source: str = Field(min_length=1, max_length=2048)
    text: str = Field(min_length=1, max_length=24000)
    line: int = Field(default=1, ge=1)
    offset: int = Field(default=0, ge=0)

class Search(BaseModel):
    query: str = Field(min_length=1, max_length=8000)
    limit: int = Field(default=5, ge=1, le=30)
    source: str | None = Field(default=None, max_length=2048)

class SymbolSearch(BaseModel):
    symbol: str = Field(min_length=1, max_length=512)
    limit: int = Field(default=10, ge=1, le=100)
    source: str | None = Field(default=None, max_length=2048)
