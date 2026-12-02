"""File attachments for the pinned message composer.

LinkedIn's message form carries two hidden ``input[type=file]`` elements with
the class ``msg-form__attachment-upload-input``: one accepts only images, the
other images plus the document and video types listed in ``ACCEPTED``. Each
takes one file. A file set on it shows up as a ``.msg-form__attachment-preview``
inside ``.msg-form__attachment-list``: first with the class
``msg-attachment-preview--uploading`` and a ``<progress>``, then without them
once LinkedIn holds the upload, which also enables the send button. Its ``h3``
shows the file name and a ``.msg-attachment-preview__remove-attachment`` button
takes it away again. Nothing of this persists: a reload shows an empty form.

Every helper works inside the composer owner already pinned by the sender, so a
file can only ever land in the verified recipient's composer.
"""

from __future__ import annotations

import logging
import os
import time
from pathlib import Path
from typing import Any

import anyio

logger = logging.getLogger(__name__)

# The ``accept`` list of the general input, as LinkedIn serves it.
ACCEPTED = frozenset(
    ".ai .psd .pdf .doc .docx .ppt .pptx .pps .ppsx .xls .xlsx .txt .eml .mov .mp4".split()
)
IMAGES = frozenset(".jpg .jpeg .png .gif .webp .heic .bmp".split())
MAX_FILES = 10
MAX_BYTES = 20 * 1024 * 1024
UPLOAD_TIMEOUT_SECONDS = 90.0
REMOVE_TIMEOUT_SECONDS = 10.0

_INPUT_SELECTOR = (
    'input.msg-form__attachment-upload-input[type="file"]:not([accept="image/*"])'
)

_PREVIEW_STATE_JS = r"""(owner) => {
    const previews = [...owner.querySelectorAll('.msg-form__attachment-preview')];
    return previews.map(preview => ({
        name: (preview.querySelector('h3')?.textContent || '').trim(),
        uploading: preview.classList.contains('msg-attachment-preview--uploading')
            || !!preview.querySelector('progress'),
        failed: /error|fail/i.test(String(preview.className)),
    }));
}"""

_REMOVE_ONE_JS = r"""(owner) => {
    const button = owner.querySelector(
        '.msg-form__attachment-preview .msg-attachment-preview__remove-attachment'
    );
    if (!button) return false;
    button.click();
    return true;
}"""


def invalid_attachments_reason(paths: list[str] | None) -> str | None:
    """Why these attachment paths cannot be sent, checked before any browser work."""
    if not paths:
        return None
    if len(paths) > MAX_FILES:
        return f"At most {MAX_FILES} attachments can be sent with one message."
    names = set()
    for raw in paths:
        if not isinstance(raw, str) or not raw.strip():
            return "Every attachment must be an absolute file path."
        path = Path(raw)
        if not path.is_absolute():
            return f"Attachment paths must be absolute: {raw}"
        if not path.is_file():
            return f"Attachment not found: {raw}"
        suffix = path.suffix.lower()
        if suffix not in ACCEPTED and suffix not in IMAGES:
            return (
                f"LinkedIn does not accept {suffix or 'files without an extension'} "
                f"as a message attachment: {path.name}"
            )
        size = path.stat().st_size
        if size == 0:
            return f"Attachment is empty: {path.name}"
        if size > MAX_BYTES:
            return f"Attachment is larger than 20 MB: {path.name}"
        if path.name in names:
            return f"The same file name is attached twice: {path.name}"
        names.add(path.name)
    return None


async def attachment_previews(owner: Any) -> list[dict[str, Any]]:
    state = await owner.evaluate(_PREVIEW_STATE_JS)
    return state if isinstance(state, list) else []


async def attach_files(owner: Any, paths: list[str]) -> str | None:
    """Attach every file to the pinned composer and wait for each upload.

    Returns None when all of them show as attached under their own names, or
    the reason they do not. The caller removes whatever was attached on error.
    """
    for index, raw in enumerate(paths):
        path = os.path.abspath(raw)
        name = Path(path).name
        input_handle = await owner.query_selector(_INPUT_SELECTOR)
        if input_handle is None:
            return "The composer exposed no file attachment input."
        try:
            await input_handle.set_input_files(path)
        finally:
            await input_handle.dispose()
        deadline = time.monotonic() + UPLOAD_TIMEOUT_SECONDS
        while True:
            previews = await attachment_previews(owner)
            if len(previews) > index + 1:
                return "The composer shows more attachments than were added."
            if len(previews) == index + 1:
                latest = previews[index]
                if latest["failed"]:
                    return f"LinkedIn could not upload {name}."
                if not latest["uploading"]:
                    if latest["name"] != name:
                        return f"The composer shows {latest['name']!r} instead of {name!r}."
                    break
            if time.monotonic() >= deadline:
                return f"LinkedIn did not finish uploading {name} in time."
            await anyio.sleep(0.25)
    previews = await attachment_previews(owner)
    expected = [Path(p).name for p in paths]
    if [p["name"] for p in previews] != expected or any(
        p["uploading"] or p["failed"] for p in previews
    ):
        return "The attachments in the composer do not match the requested files."
    return None


async def remove_attachments(owner: Any) -> bool:
    """Best-effort removal of every attachment preview in the pinned composer."""
    deadline = time.monotonic() + REMOVE_TIMEOUT_SECONDS
    try:
        while await attachment_previews(owner):
            if time.monotonic() >= deadline:
                return False
            if not await owner.evaluate(_REMOVE_ONE_JS):
                return False
            await anyio.sleep(0.3)
    except Exception:
        logger.debug("Could not remove message attachments", exc_info=True)
        return False
    return True
