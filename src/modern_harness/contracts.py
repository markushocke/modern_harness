from pydantic import BaseModel, Field

class Fragment(BaseModel):
    source: str = Field(min_length=1, max_length=2048)
    text: str = Field(min_length=1, max_length=24000)
    line: int = Field(default=1, ge=1)

class Search(BaseModel):
    query: str = Field(min_length=1, max_length=8000)
    limit: int = Field(default=5, ge=1, le=30)
