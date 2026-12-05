"""Notebook-owned photos survive deletion of their source conversation."""

import re
from uuid import uuid4

from deeptutor.services.storage import get_attachment_store

_OWNER = "question-notebook-images"


async def store_answer_image(
    data: bytes, *, filename: str, mime_type: str, attachment_id: str | None = None
) -> dict[str, str]:
    key = attachment_id or uuid4().hex
    if not re.fullmatch(r"[a-f0-9]{32}", key):
        raise ValueError("Invalid notebook image identifier")
    image_id = f"qb-{key}"
    url = await get_attachment_store().put(
        session_id=_OWNER, attachment_id=image_id, filename=filename, data=data, mime_type=mime_type
    )
    return {"id": image_id, "url": url, "filename": filename, "mime_type": mime_type}


def image_storage_owner(image: dict, default: str) -> str:
    image_id = image.get("id") or ""
    if re.fullmatch(r"qb-[a-f0-9]{32}", image_id) and str(image.get("url") or "").startswith(
        f"/files/attachments/{_OWNER}/{image_id}/"
    ):
        return _OWNER
    return default
