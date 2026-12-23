"""Private LlamaIndex adapter. No chat, rewrite, notebook or memory writes."""

from __future__ import annotations

import hashlib
from pathlib import Path

from .models import BridgeError


class LocalRagBackend:
    provider = "llamaindex"

    async def index(self, base_dir: Path, files: list[Path], task_id: str) -> dict:
        from deeptutor.services.file_io import atomic_write_json
        from deeptutor.services.rag.service import RAGService

        # This catalog is private to one bridge release, not the native catalog.
        config = base_dir / "kb_config.json"
        if not config.exists():
            atomic_write_json(
                config,
                {
                    "knowledge_bases": {
                        "reference": {
                            "name": "reference",
                            "rag_provider": self.provider,
                            "status": "initializing",
                        }
                    }
                },
            )
        service = RAGService(kb_base_dir=str(base_dir), provider=self.provider)
        if not await service.initialize(
            "reference", [str(path) for path in files], task_id=task_id
        ):
            raise BridgeError("indexing_failed")
        return self._evidence(base_dir, files, task_id)

    def _evidence(self, base_dir: Path, files: list[Path], task_id: str | None = None) -> dict:
        from deeptutor.knowledge.indexing_run import visible_run
        from deeptutor.services.rag.index_probe import latest_ready_provider_version

        kb_dir = base_dir / "reference"
        run = visible_run(kb_dir)
        version = latest_ready_provider_version(kb_dir, self.provider)
        if not run or run.get("state") != "completed" or not version:
            raise BridgeError("index_receipt_unverified")
        if task_id is not None and run.get("task_id") != task_id:
            raise BridgeError("index_task_mismatch")
        if not run.get("usable_version") or run["usable_version"] != version.get("version"):
            raise BridgeError("index_version_unverified")
        expected = {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in files}
        documents = run.get("documents", {})
        if set(documents) != set(expected):
            raise BridgeError("index_source_coverage_mismatch")
        if any(
            documents[key].get("status") != "completed"
            or documents[key].get("source_hash") != value
            for key, value in expected.items()
        ):
            raise BridgeError("index_source_hash_mismatch")
        return {
            "task_id": run["task_id"],
            "version": run["usable_version"],
            "provider": self.provider,
            "documents": expected,
            "probe_ok": True,
        }

    async def verify(self, base_dir: Path, files: list[Path], receipt: dict) -> bool:
        current = self._evidence(base_dir, files, receipt.get("task_id"))
        return current == receipt

    async def query(
        self, base_dir: Path, query: str, filenames: list[str], limit: int
    ) -> list[dict]:
        from deeptutor.services.config.knowledge_base_config import KnowledgeBaseConfigService
        from deeptutor.services.embedding.config import embedding_config_scope
        from deeptutor.services.rag.embedding_binding import binding_status
        from deeptutor.services.rag.factory import get_pipeline

        entry = KnowledgeBaseConfigService(base_dir / "kb_config.json").get_kb_config("reference")
        status, config = binding_status(entry)
        if status != "ready" or config is None:
            raise BridgeError("embedding_binding_unavailable")
        with embedding_config_scope(config):
            pipeline = get_pipeline(name=self.provider, kb_base_dir=str(base_dir))
            if getattr(pipeline, "supports_document_scope", False) is not True:
                raise BridgeError("document_scope_unsupported")
            # Bypass RAGService.search: it records memory traces and may rewrite
            # through an LLM. LlamaIndex.search retrieves nodes without synthesis.
            result = await pipeline.search(
                query=query, kb_name="reference", top_k=limit, document_keys=filenames
            )
        if result.get("error_type") or result.get("needs_reindex") or result.get("warning"):
            raise BridgeError("retrieval_unavailable")
        rows = []
        for source in result.get("sources", []):
            name = Path(str(source.get("source") or source.get("title") or "")).name
            if name not in filenames or not name.endswith(".md"):
                raise BridgeError("retrieval_source_unverified")
            rows.append(
                {
                    "content_sha256": name[:-3],
                    "excerpt": str(source.get("evidence_text") or source.get("content") or "")[
                        :2000
                    ],
                    "score": source.get("score"),
                }
            )
        return rows
