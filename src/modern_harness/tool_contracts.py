"""Desired tooling declarations (only in the canonical deployment topology).

Runtime contracts continue to contain resolved local paths and digests.
"""
from typing import Annotated
from pydantic import BaseModel, ConfigDict, Field

Version = Annotated[str, Field(pattern=r"^[0-9]+\.[0-9]+\.[0-9]+$")]
Digest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


class ToolDeclaration(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool


class FunesDeclaration(ToolDeclaration):
    version: Version = "1.14.0"
    # Optional independent operator pin; otherwise upstream tagged HTTPS
    # manifest is the trust root, then the selected digest is persisted.
    sha256: Digest | None = None


class ClangdRelease(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: Version
    archive_sha256: Digest


class SerenaDeclaration(ToolDeclaration):
    version: Version = "2.1.0"
    clangd: str = "clangd-18"
    clangd_release: ClangdRelease | None = None
    python: str = "/usr/bin/python3"
    uv_version: Version = "0.9.18"
    prepare_project: bool = False
