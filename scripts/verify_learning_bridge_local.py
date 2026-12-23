"""Exercise the real local reference index with synthetic content only."""

from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path
import tempfile
from urllib.parse import urlsplit

from deeptutor.runtime.home import get_runtime_data_root
from deeptutor.services.embedding.config import get_embedding_config
from deeptutor.services.learning_bridge.models import (
    ActivateRequest,
    QueryRequest,
    release_digest,
)
from deeptutor.services.learning_bridge.service import LearningBridgeService


async def verify(root: Path) -> dict:
    text = "Synthetic math reference. For f(x)=x^2, f(2)=4 and f(3)=9."
    item = {
        "external_id": "a" * 64,
        "revision": "b" * 64,
        "kind": "knowledge_unit",
        "grade": "high-1",
        "subject": "math",
        "title": "Synthetic math reference",
        "content_sha256": hashlib.sha256(text.encode()).hexdigest(),
        "content_text": text,
        "source_refs": [{"source_sha256": "c" * 64, "anchor": "synthetic-example"}],
        "quality_flags": [],
        "access_scope": "shared_learning",
        "publish_targets": ["reference"],
    }
    manifest = {
        "schema_version": "1",
        "sequence": 1,
        "parent_release_id": None,
        "owner_scope": "family-learning",
        "policy_hash": "d" * 64,
        "routing": {"current_grade": "high-1", "subjects": ["math"]},
        "items": [item],
    }
    manifest["release_id"] = release_digest(manifest)
    release_id = manifest["release_id"]
    service = LearningBridgeService(root)
    service.receive(manifest, release_id)
    await service.process(release_id)
    receipt = service.get(release_id)
    if receipt["state"] != "verified":
        return {"passed": False, "stage": "index", "error_code": receipt["error_code"]}
    active = await service.activate(
        release_id,
        ActivateRequest(
            expected_parent_release_id=None,
            sequence=1,
            revocation_generation=0,
        ),
    )
    result = await service.query(
        QueryRequest(
            owner_scope="family-learning",
            release_id=release_id,
            grade="high-1",
            subject="math",
            query="f(x) function",
            limit=5,
        )
    )
    assert active["state"] == "active" and result["items"]
    assert all(row["excerpt"] in text for row in result["items"])
    revoke = service.store.revoke(
        {
            "owner_scope": "family-learning",
            "generation": 1,
            "release_ids": [release_id],
        }
    )
    assert revoke["state"] == "acknowledged" and service.get(release_id)["state"] == "revoked"
    return {
        "passed": True,
        "real_index": True,
        "query_hits": len(result["items"]),
        "revocation": "acknowledged",
        "native_catalog_changed": False,
        "synthetic_only": True,
    }


def main():
    config = get_embedding_config()
    endpoint = urlsplit(config.effective_url or config.base_url or "")
    if config.provider_mode != "local" or endpoint.hostname not in {"127.0.0.1", "localhost"}:
        raise SystemExit("Refusing smoke test: a loopback local embedding model is required.")
    scratch = get_runtime_data_root().parent / "tmp"
    catalog = get_runtime_data_root() / "knowledge_bases" / "kb_config.json"
    before = hashlib.sha256(catalog.read_bytes()).hexdigest() if catalog.is_file() else None
    scratch.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="lb-", dir=scratch) as directory:
        result = asyncio.run(verify(Path(directory)))
    after = hashlib.sha256(catalog.read_bytes()).hexdigest() if catalog.is_file() else None
    result["native_catalog_changed"] = before != after
    assert before == after, "The synthetic probe must not change the native catalog"
    print(json.dumps(result))
    if not result["passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
