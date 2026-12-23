"""Machine-only loopback bridge; never shares browser authentication scope."""

from __future__ import annotations

from functools import lru_cache
import hmac
import ipaddress
import json
import os
from pathlib import Path

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from pydantic import ValidationError

from deeptutor.runtime.home import get_runtime_data_root
from deeptutor.services.learning_bridge.models import (
    MAX_BODY_BYTES,
    ActivateRequest,
    BridgeError,
    QueryRequest,
    RevocationRequest,
)
from deeptutor.services.learning_bridge.service import LearningBridgeService


def authorize(request: Request):
    if os.getenv("DEEPTUTOR_LEARNING_BRIDGE_ENABLED") != "1":
        raise HTTPException(503, {"error_code": "bridge_disabled"})
    try:
        if request.client is None or not ipaddress.ip_address(request.client.host).is_loopback:
            raise ValueError
    except ValueError:
        raise HTTPException(403, {"error_code": "loopback_required"}) from None
    token = os.getenv("DEEPTUTOR_LEARNING_BRIDGE_TOKEN", "")
    filename = os.getenv("DEEPTUTOR_LEARNING_BRIDGE_TOKEN_FILE", "")
    if filename:
        try:
            path = Path(filename)
            if (
                not path.is_absolute()
                or path.stat().st_size > 4096
                or any(
                    p.is_symlink() or (hasattr(p, "is_junction") and p.is_junction())
                    for p in [path, *path.parents]
                )
            ):
                raise ValueError
            token = path.read_text(encoding="utf-8").strip()
        except (OSError, UnicodeError, ValueError):
            token = ""
    if len(token) < 32:
        raise HTTPException(503, {"error_code": "bridge_token_unconfigured"})
    supplied = request.headers.get("authorization", "")
    if not hmac.compare_digest(supplied.encode(), ("Bearer " + token).encode()):
        raise HTTPException(401, {"error_code": "bridge_unauthorized"})


router = APIRouter(dependencies=[Depends(authorize)])


@lru_cache(maxsize=4)
def _service_at(root: str):
    return LearningBridgeService(Path(root))


def get_service():
    root = get_runtime_data_root() / "user" / ".runtime" / "learning-bridge"
    return _service_at(str(root))


def _http(exc: BridgeError):
    return HTTPException(exc.status, {"error_code": exc.code})


async def _payload(request: Request, model=None):
    chunks, count = [], 0
    async for chunk in request.stream():
        count += len(chunk)
        if count > MAX_BODY_BYTES:
            raise HTTPException(413, {"error_code": "release_too_large"})
        chunks.append(chunk)
    try:
        value = json.loads(b"".join(chunks))
        if not isinstance(value, dict):
            raise ValueError
        return model.model_validate(value) if model else value
    except (ValueError, UnicodeError, ValidationError):
        raise HTTPException(422, {"error_code": "invalid_request"}) from None


@router.get("/capabilities")
def capabilities():
    return get_service().capabilities()


@router.post("/releases", status_code=202)
async def receive_release(request: Request, background: BackgroundTasks):
    payload = await _payload(request)
    key = request.headers.get("idempotency-key", "")
    if len(key) != 64 or any(char not in "0123456789abcdef" for char in key):
        raise HTTPException(422, {"error_code": "idempotency_key_required"})
    try:
        service = get_service()
        result, queued = service.receive(payload, key)
        if queued:
            background.add_task(service.process, key)
        return result
    except BridgeError as exc:
        raise _http(exc) from None


@router.get("/releases/{release_id}")
def read_release(release_id: str, background: BackgroundTasks):
    try:
        service = get_service()
        result = service.get(release_id)
        if result["state"] in {"received", "indexing"}:
            background.add_task(service.process, release_id)
        return result
    except BridgeError as exc:
        raise _http(exc) from None


@router.post("/releases/{release_id}/retry")
def retry_release(release_id: str, background: BackgroundTasks):
    try:
        service = get_service()
        service.store.retry(release_id)
        background.add_task(service.process, release_id)
        return service.get(release_id)
    except BridgeError as exc:
        raise _http(exc) from None


@router.post("/releases/{release_id}/activate")
async def activate_release(release_id: str, request: Request):
    payload = await _payload(request, ActivateRequest)
    try:
        return await get_service().activate(release_id, payload)
    except BridgeError as exc:
        raise _http(exc) from None


@router.post("/revocations")
async def revoke_release(request: Request):
    payload = await _payload(request, RevocationRequest)
    try:
        return get_service().store.revoke(payload.model_dump())
    except BridgeError as exc:
        raise _http(exc) from None


@router.get("/active")
def active_release():
    try:
        return get_service().active()
    except BridgeError as exc:
        raise _http(exc) from None


@router.get("/references/{external_id}")
def active_reference(external_id: str):
    try:
        return get_service().reference(external_id)
    except BridgeError as exc:
        raise _http(exc) from None


@router.post("/query")
async def query_references(request: Request):
    payload = await _payload(request, QueryRequest)
    try:
        return await get_service().query(payload)
    except BridgeError as exc:
        raise _http(exc) from None
