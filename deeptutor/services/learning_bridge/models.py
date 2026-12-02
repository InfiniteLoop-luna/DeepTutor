"""Versioned, deliberately narrow publisher contract."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

MAX_BODY_BYTES = 2 * 1024 * 1024
MAX_ITEM_BYTES = 64 * 1024
Digest = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]
Subject = Literal["math", "physics"]


def canonical_bytes(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def digest(value: object) -> str:
    return hashlib.sha256(canonical_bytes(value)).hexdigest()


def release_digest(payload: dict) -> str:
    return digest({key: value for key, value in payload.items() if key != "release_id"})


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class SourceRef(StrictModel):
    source_sha256: Digest
    page: int | None = Field(default=None, ge=1, le=20000)
    anchor: str | None = Field(default=None, max_length=1000)


class Routing(StrictModel):
    current_grade: Literal["high-1"]
    subjects: list[Subject] = Field(min_length=1, max_length=2)

    @model_validator(mode="after")
    def unique_subjects(self):
        if len(set(self.subjects)) != len(self.subjects):
            raise ValueError("Subjects must be unique")
        return self


class KnowledgeUnit(StrictModel):
    external_id: Digest
    revision: Digest
    kind: Literal["knowledge_unit"]
    grade: Literal["high-1"]
    subject: Subject
    title: str = Field(min_length=1, max_length=300)
    content_sha256: Digest
    content_text: str = Field(min_length=1, max_length=MAX_ITEM_BYTES)
    source_refs: list[SourceRef] = Field(min_length=1, max_length=50)
    quality_flags: list[Annotated[str, StringConstraints(max_length=100)]] = Field(max_length=20)
    access_scope: Literal["shared_learning"]
    publish_targets: list[Literal["reference"]] = Field(min_length=1, max_length=1)

    @model_validator(mode="after")
    def check_bytes_and_privacy(self):
        raw = self.content_text.encode("utf-8")
        if len(raw) > MAX_ITEM_BYTES or hashlib.sha256(raw).hexdigest() != self.content_sha256:
            raise ValueError("Content digest or size mismatch")
        # The wire carries hashes/anchors, not personal filesystem locations.
        text = (
            self.title
            + "\n"
            + self.content_text
            + "\n"
            + "\n".join(item.anchor or "" for item in self.source_refs)
        )
        if re.search(r"(?i)(?:[a-z]:[\\/]|file://|/(?:Users|home)/)", text):
            raise ValueError("Absolute personal paths are not publishable")
        if any(ord(character) < 32 and character not in "\n\r\t" for character in text):
            raise ValueError("Control characters are not publishable")
        return self


class ReleaseManifest(StrictModel):
    schema_version: Literal["1"]
    release_id: Digest
    sequence: int = Field(ge=1, le=2147483647)
    parent_release_id: Digest | None
    owner_scope: Literal["family-learning"]
    policy_hash: Digest
    routing: Routing
    items: list[KnowledgeUnit] = Field(min_length=1, max_length=100)

    @model_validator(mode="after")
    def check_scope(self):
        ids = [item.external_id for item in self.items]
        if ids != sorted(set(ids)):
            raise ValueError("Items must have unique sorted external IDs")
        if any(item.subject not in self.routing.subjects for item in self.items):
            raise ValueError("An item is outside the release routing scope")
        return self


class ActivateRequest(StrictModel):
    expected_parent_release_id: Digest | None
    sequence: int = Field(ge=1, le=2147483647)
    revocation_generation: int = Field(ge=0, le=2147483647)


class RevocationRequest(StrictModel):
    owner_scope: Literal["family-learning"]
    generation: int = Field(ge=1, le=2147483647)
    release_ids: list[Digest] = Field(min_length=1, max_length=100)

    @model_validator(mode="after")
    def unique_releases(self):
        if len(set(self.release_ids)) != len(self.release_ids):
            raise ValueError("Release IDs must be unique")
        return self


class QueryRequest(StrictModel):
    owner_scope: Literal["family-learning"]
    release_id: Digest
    grade: Literal["high-1"]
    subject: Subject
    query: str = Field(min_length=1, max_length=1000)
    limit: int = Field(default=5, ge=1, le=10)


class BridgeError(Exception):
    def __init__(self, code: str, status: int = 409):
        self.code, self.status = code, status
        super().__init__(code)
