"""Reference publication orchestration with explicit verification barriers."""

from __future__ import annotations

import asyncio
import hashlib
import math
from pathlib import Path

from pydantic import ValidationError

from .backend import LocalRagBackend
from .models import (
    MAX_BODY_BYTES,
    ActivateRequest,
    BridgeError,
    QueryRequest,
    ReleaseManifest,
    digest,
    release_digest,
)
from .store import BridgeStore


class LearningBridgeService:
    def __init__(self, root: Path, *, backend_factory=LocalRagBackend, store=None):
        self.store = store or BridgeStore(root)
        self.root = self.store.root
        self.backend_factory = backend_factory

    def capabilities(self):
        meta = self.store.meta()
        return {
            "protocol_version": "1",
            "installation_id": meta["installation_id"],
            "enabled": True,
            "supported_kinds": ["knowledge_unit"],
            "supports_idempotency": True,
            "supports_activation": True,
            "supports_revocation": True,
            "reference_only": True,
            "activation_scope": "bridge_reference_only",
            "native_kb_registration": False,
            "supports_query": True,
            "max_release_bytes": MAX_BODY_BYTES,
            "revocation_generation": int(meta["revocation_generation"]),
        }

    def receive(self, raw: dict, key: str) -> tuple[dict, bool]:
        request_hash = digest(raw)
        self.store.assert_idempotent(key, request_hash)
        try:
            manifest = ReleaseManifest.model_validate(raw)
        except ValidationError as exc:
            raise BridgeError("invalid_manifest", 422) from exc
        if manifest.release_id != key:
            raise BridgeError("idempotency_key_mismatch")
        if release_digest(raw) != manifest.release_id:
            raise BridgeError("release_digest_mismatch", 422)
        queued = self.store.receive(raw, request_hash)
        return self.get(key), queued

    def _base(self, release_id: str) -> Path:
        return self.root / "releases" / release_id / "kb"

    def _files(self, manifest: dict) -> list[Path]:
        return [
            self._base(manifest["release_id"]) / "reference" / "raw" / (value + ".md")
            for value in sorted({item["content_sha256"] for item in manifest["items"]})
        ]

    def _check_files(self, manifest: dict) -> list[Path]:
        files = self._files(manifest)
        if any(
            not path.is_file()
            or path.is_symlink()
            or hashlib.sha256(path.read_bytes()).hexdigest() != path.stem
            for path in files
        ):
            raise BridgeError("staged_content_changed")
        return files

    def _stage(self, manifest: dict) -> list[Path]:
        files = {path.stem: path for path in self._files(manifest)}
        for item in manifest["items"]:
            path = files[item["content_sha256"]]
            path.parent.mkdir(parents=True, exist_ok=True)
            try:
                with path.open("xb") as stream:
                    stream.write(item["content_text"].encode("utf-8"))
            except FileExistsError:
                pass
        return self._check_files(manifest)

    async def process(self, release_id: str):
        token = self.store.claim(release_id)
        if token is None:
            return
        try:
            manifest = self.store.get(release_id)["manifest"]
            files = self._stage(manifest)
            receipt = await asyncio.wait_for(
                self.backend_factory().index(self._base(release_id), files, "bridge_" + token), 600
            )
            self._check_files(manifest)
            expected = {path.name: path.stem for path in files}
            if (
                not receipt
                or receipt.get("task_id") != "bridge_" + token
                or not receipt.get("version")
                or receipt.get("probe_ok") is not True
                or receipt.get("documents") != expected
            ):
                raise BridgeError("index_receipt_unverified")
            self.store.finish(release_id, token, "verified", receipt=receipt)
        except BridgeError as exc:
            self.store.finish(release_id, token, "blocked", error_code=exc.code)
        except Exception:
            # Do not persist provider exception text, tokens or absolute paths.
            self.store.finish(release_id, token, "blocked", error_code="indexing_unavailable")

    def get(self, release_id: str):
        row = self.store.get(release_id)
        state, manifest, receipt = row["state"], row["manifest"], row["receipt"]
        return {
            "release_id": release_id,
            "state": state,
            "sequence": manifest["sequence"],
            "parent_release_id": manifest["parent_release_id"],
            "owner_scope": manifest["owner_scope"],
            "manifest_sha256": release_id,
            "installation_id": self.store.meta()["installation_id"],
            "index_version": receipt.get("version") if receipt else None,
            "error_code": row["error_code"],
            "mode": "reference_only",
            "items": [
                {
                    "external_id": item["external_id"],
                    "revision": item["revision"],
                    "content_sha256": item["content_sha256"],
                    "source_refs": item["source_refs"],
                    "state": "verified"
                    if receipt and state in {"verified", "active", "superseded"}
                    else state,
                    "target_id": "bridge:" + release_id + ":" + item["external_id"]
                    if receipt
                    else None,
                    "error_code": row["error_code"],
                }
                for item in manifest["items"]
            ],
        }

    async def activate(self, release_id: str, request: ActivateRequest):
        row = self.store.get(release_id)
        if row["state"] not in {"verified", "active"}:
            raise BridgeError("release_not_verified")
        try:
            files = self._check_files(row["manifest"])
            if not await self.backend_factory().verify(
                self._base(release_id), files, row["receipt"]
            ):
                raise BridgeError("index_receipt_unverified")
        except BridgeError:
            raise
        except Exception as exc:
            raise BridgeError("index_verification_unavailable") from exc
        self.store.activate(release_id, request.model_dump())
        return self.get(release_id)

    def active(self):
        active = self.store.active()
        return {**self.get(active["release_id"]), "revocation_generation": active["generation"]}

    def reference(self, external_id: str):
        active = self.store.active()
        manifest = self.store.get(active["release_id"])["manifest"]
        item = next(
            (item for item in manifest["items"] if item["external_id"] == external_id), None
        )
        if item is None:
            raise BridgeError("reference_not_found", 404)
        self._check_files(manifest)
        if self.store.active(active["release_id"]) != active:
            raise BridgeError("active_release_changed")
        return {"release_id": active["release_id"], "mode": "reference_only", **item}

    async def query(self, request: QueryRequest):
        before = self.store.active(request.release_id)
        row = self.store.get(request.release_id)
        manifest = row["manifest"]
        allowed = [
            item
            for item in manifest["items"]
            if item["grade"] == request.grade and item["subject"] == request.subject
        ]
        if not allowed:
            raise BridgeError("query_scope_unavailable", 422)
        files = self._check_files(manifest)
        backend = self.backend_factory()
        try:
            if not await backend.verify(self._base(request.release_id), files, row["receipt"]):
                raise BridgeError("index_receipt_unverified")
            sources = await asyncio.wait_for(
                backend.query(
                    self._base(request.release_id),
                    request.query,
                    sorted({item["content_sha256"] + ".md" for item in allowed}),
                    request.limit,
                ),
                60,
            )
        except BridgeError:
            raise
        except Exception as exc:
            raise BridgeError("retrieval_unavailable") from exc
        items = []
        for source in sources:
            matching = [
                item for item in allowed if item["content_sha256"] == source.get("content_sha256")
            ]
            if not matching:
                raise BridgeError("retrieval_source_unverified")
            try:
                score = float(source.get("score"))
                if not math.isfinite(score):
                    score = None
            except (TypeError, ValueError):
                score = None
            for item in matching:
                items.append(
                    {
                        "external_id": item["external_id"],
                        "revision": item["revision"],
                        "title": item["title"],
                        "excerpt": str(source.get("excerpt") or "")[:2000],
                        "score": score,
                        "source_refs": item["source_refs"],
                    }
                )
        if self.store.active(request.release_id) != before:
            raise BridgeError("active_release_changed")
        return {
            "release_id": request.release_id,
            "items": items[: request.limit],
            "mode": "reference_only",
        }
