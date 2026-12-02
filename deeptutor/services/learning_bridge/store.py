"""Small independent transactional ledger and fenced worker leases."""

from __future__ import annotations

from contextlib import contextmanager
import json
from pathlib import Path
import sqlite3
import time
import uuid

from .models import BridgeError, digest


class BridgeStore:
    def __init__(self, root: Path, *, clock=time.time, lease_seconds: int = 900):
        self.root, self.clock, self.lease_seconds = Path(root), clock, lease_seconds
        self.root.mkdir(parents=True, exist_ok=True)
        self.db_path = self.root / "bridge.sqlite3"
        with self.connect() as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS bridge_meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS bridge_releases(
                    release_id TEXT PRIMARY KEY, request_hash TEXT NOT NULL,
                    manifest_json TEXT NOT NULL, state TEXT NOT NULL,
                    receipt_json TEXT, error_code TEXT, lease_token TEXT,
                    lease_until REAL, created_at REAL NOT NULL, updated_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS bridge_revocations(
                    generation INTEGER PRIMARY KEY, request_hash TEXT NOT NULL, response_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS bridge_tombstones(release_id TEXT PRIMARY KEY);
            """)
            defaults = {
                "installation_id": uuid.uuid4().hex,
                "active_release_id": "",
                "last_sequence": "0",
                "revocation_generation": "0",
            }
            conn.executemany("INSERT OR IGNORE INTO bridge_meta VALUES(?,?)", defaults.items())

    @contextmanager
    def connect(self):
        conn = sqlite3.connect(self.db_path, timeout=10)
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    @staticmethod
    def _meta(conn):
        return dict(conn.execute("SELECT key,value FROM bridge_meta"))

    def meta(self):
        with self.connect() as conn:
            return self._meta(conn)

    @staticmethod
    def _row(conn, release_id):
        row = conn.execute(
            "SELECT * FROM bridge_releases WHERE release_id=?", (release_id,)
        ).fetchone()
        if row is None:
            if conn.execute(
                "SELECT 1 FROM bridge_tombstones WHERE release_id=?", (release_id,)
            ).fetchone():
                raise BridgeError("release_revoked", 410)
            raise BridgeError("release_not_found", 404)
        return row

    def assert_idempotent(self, key: str, request_hash: str):
        with self.connect() as conn:
            row = conn.execute(
                "SELECT request_hash FROM bridge_releases WHERE release_id=?", (key,)
            ).fetchone()
            if row and row[0] != request_hash:
                raise BridgeError("idempotency_conflict")

    def receive(self, manifest: dict, request_hash: str) -> bool:
        release_id, now = manifest["release_id"], self.clock()
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            if conn.execute(
                "SELECT 1 FROM bridge_tombstones WHERE release_id=?", (release_id,)
            ).fetchone():
                raise BridgeError("release_revoked", 410)
            row = conn.execute(
                "SELECT * FROM bridge_releases WHERE release_id=?", (release_id,)
            ).fetchone()
            if row:
                if row["request_hash"] != request_hash:
                    raise BridgeError("idempotency_conflict")
                return row["state"] == "received" or (
                    row["state"] == "indexing" and (row["lease_until"] or 0) <= now
                )
            conn.execute(
                "INSERT INTO bridge_releases(release_id,request_hash,manifest_json,state,created_at,updated_at) VALUES(?,?,?,'received',?,?)",
                (release_id, request_hash, json.dumps(manifest, ensure_ascii=False), now, now),
            )
            return True

    def claim(self, release_id: str) -> str | None:
        now, token = self.clock(), uuid.uuid4().hex
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = self._row(conn, release_id)
            if row["state"] != "received" and not (
                row["state"] == "indexing" and (row["lease_until"] or 0) <= now
            ):
                return None
            conn.execute(
                "UPDATE bridge_releases SET state='indexing',lease_token=?,lease_until=?,updated_at=? WHERE release_id=?",
                (token, now + self.lease_seconds, now, release_id),
            )
            return token

    def finish(
        self, release_id: str, token: str, state: str, receipt=None, error_code=None
    ) -> bool:
        with self.connect() as conn:
            row = conn.execute(
                "UPDATE bridge_releases SET state=?,receipt_json=?,error_code=?,lease_token=NULL,lease_until=NULL,updated_at=? WHERE release_id=? AND lease_token=? AND state='indexing' AND lease_until>?",
                (
                    state,
                    json.dumps(receipt) if receipt else None,
                    error_code,
                    self.clock(),
                    release_id,
                    token,
                    self.clock(),
                ),
            )
            return bool(row.rowcount)

    def get(self, release_id: str) -> dict:
        with self.connect() as conn:
            row = self._row(conn, release_id)
            return {
                **dict(row),
                "manifest": json.loads(row["manifest_json"]),
                "receipt": json.loads(row["receipt_json"] or "null"),
            }

    def activate(self, release_id: str, request: dict):
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            meta, row = self._meta(conn), self._row(conn, release_id)
            if row["state"] == "revoked":
                raise BridgeError("release_revoked", 410)
            if int(meta["revocation_generation"]) != request["revocation_generation"]:
                raise BridgeError("revocation_generation_conflict")
            manifest = json.loads(row["manifest_json"])
            if (
                manifest["sequence"] != request["sequence"]
                or manifest["parent_release_id"] != request["expected_parent_release_id"]
            ):
                raise BridgeError("release_order_conflict")
            active = meta["active_release_id"] or None
            if active == release_id and row["state"] == "active":
                return
            if row["state"] != "verified":
                raise BridgeError("release_not_verified")
            if active != request["expected_parent_release_id"] or request["sequence"] <= int(
                meta["last_sequence"]
            ):
                raise BridgeError("active_parent_conflict")
            if active:
                conn.execute(
                    "UPDATE bridge_releases SET state='superseded' WHERE release_id=?", (active,)
                )
            conn.execute(
                "UPDATE bridge_releases SET state='active',updated_at=? WHERE release_id=?",
                (self.clock(), release_id),
            )
            conn.execute(
                "UPDATE bridge_meta SET value=? WHERE key='active_release_id'", (release_id,)
            )
            conn.execute(
                "UPDATE bridge_meta SET value=? WHERE key='last_sequence'",
                (str(request["sequence"]),),
            )

    def retry(self, release_id: str):
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = self._row(conn, release_id)
            if row["state"] == "revoked":
                raise BridgeError("release_revoked", 410)
            if row["state"] == "blocked":
                conn.execute(
                    "UPDATE bridge_releases SET state='received',error_code=NULL,receipt_json=NULL,updated_at=? WHERE release_id=?",
                    (self.clock(), release_id),
                )

    def revoke(self, request: dict):
        signature = digest(request)
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            previous = conn.execute(
                "SELECT * FROM bridge_revocations WHERE generation=?", (request["generation"],)
            ).fetchone()
            if previous:
                if previous["request_hash"] != signature:
                    raise BridgeError("revocation_idempotency_conflict")
                return json.loads(previous["response_json"])
            meta = self._meta(conn)
            if request["generation"] != int(meta["revocation_generation"]) + 1:
                raise BridgeError("revocation_generation_conflict")
            for release_id in request["release_ids"]:
                conn.execute("INSERT OR IGNORE INTO bridge_tombstones VALUES(?)", (release_id,))
                conn.execute(
                    "UPDATE bridge_releases SET state='revoked',lease_token=NULL,lease_until=NULL,updated_at=? WHERE release_id=?",
                    (self.clock(), release_id),
                )
            if meta["active_release_id"] in request["release_ids"]:
                conn.execute("UPDATE bridge_meta SET value='' WHERE key='active_release_id'")
            conn.execute(
                "UPDATE bridge_meta SET value=? WHERE key='revocation_generation'",
                (str(request["generation"]),),
            )
            result = {
                "state": "acknowledged",
                "generation": request["generation"],
                "release_ids": request["release_ids"],
                "scope": "bridge_reference_only",
            }
            conn.execute(
                "INSERT INTO bridge_revocations VALUES(?,?,?)",
                (request["generation"], signature, json.dumps(result)),
            )
            return result

    def active(self, expected: str | None = None) -> dict:
        with self.connect() as conn:
            meta = self._meta(conn)
            if not meta["active_release_id"]:
                raise BridgeError("no_active_release", 409)
            if expected and meta["active_release_id"] != expected:
                if conn.execute(
                    "SELECT 1 FROM bridge_tombstones WHERE release_id=?", (expected,)
                ).fetchone():
                    raise BridgeError("release_revoked", 410)
                raise BridgeError("active_release_changed")
            row = self._row(conn, meta["active_release_id"])
            if row["state"] != "active":
                raise BridgeError("active_release_unavailable")
            return {
                "release_id": row["release_id"],
                "generation": int(meta["revocation_generation"]),
            }
