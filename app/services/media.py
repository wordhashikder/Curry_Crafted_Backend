"""Image and video uploads to Cloudinary. Credentials come only from CLOUDINARY_URL in the backend environment.

Files are stored and served whole: no cropping or editing transformations are ever applied.
"""

import logging
from typing import Any
from urllib.parse import unquote, urlparse

from app.core.config import get_settings
from app.core.http import ApiError

log = logging.getLogger(__name__)

IMAGE_TYPES = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp", "image/avif": "avif", "image/gif": "gif"}
VIDEO_TYPES = {"video/mp4": "mp4", "video/webm": "webm", "video/quicktime": "mov"}
# Magic numbers, so a renamed file can't pretend to be an image.
SIGNATURES: list[tuple[bytes, int, str]] = [
    (b"\xff\xd8\xff", 0, "image/jpeg"),
    (b"\x89PNG\r\n\x1a\n", 0, "image/png"),
    (b"GIF8", 0, "image/gif"),
    (b"WEBP", 8, "image/webp"),
    (b"ftypavif", 4, "image/avif"),
    (b"ftyp", 4, "video/mp4"),
    (b"\x1a\x45\xdf\xa3", 0, "video/webm"),
]


def sniff(data: bytes) -> str | None:
    for sig, offset, mime in SIGNATURES:
        if data[offset : offset + len(sig)] == sig:
            return mime
    return None


def configured() -> bool:
    return bool(get_settings().cloudinary_url)


def _cloudinary() -> Any:
    import cloudinary
    import cloudinary.uploader

    url = get_settings().cloudinary_url
    if not url:
        raise ApiError("Media uploads aren't configured on the server (CLOUDINARY_URL is missing).", 503)
    parsed = urlparse(url.get_secret_value())
    if parsed.scheme != "cloudinary" or not (parsed.hostname and parsed.username and parsed.password):
        raise ApiError("Media uploads aren't configured correctly on the server (check CLOUDINARY_URL).", 503)
    cloudinary.config(cloud_name=parsed.hostname, api_key=unquote(parsed.username), api_secret=unquote(parsed.password), secure=True)
    return cloudinary.uploader


def validate(data: bytes, declared_type: str | None) -> str:
    s = get_settings()
    if not data:
        raise ApiError("The file is empty.", 422)
    if len(data) > s.media_max_bytes:
        raise ApiError(f"Files can be up to {s.media_max_bytes // (1024 * 1024)} MB.", 413)
    kind = sniff(data)
    if kind == "video/mp4" and (declared_type or "") == "video/quicktime":
        kind = "video/quicktime"
    if kind not in IMAGE_TYPES and kind not in VIDEO_TYPES:
        raise ApiError("Upload a JPG, PNG, WebP, AVIF or GIF image, or an MP4, WebM or MOV video.", 415)
    return kind


def upload(data: bytes, mime: str, *, folder: str | None = None, public_id: str | None = None) -> dict[str, Any]:
    """Uploads the original file unchanged and returns Cloudinary's metadata."""
    uploader = _cloudinary()
    s = get_settings()
    resource_type = "video" if mime in VIDEO_TYPES else "image"
    target = "/".join(p for p in [s.cloudinary_folder, folder] if p)
    try:
        return uploader.upload(
            data,
            resource_type=resource_type,
            folder=target,
            public_id=public_id,
            use_filename=False,
            unique_filename=public_id is None,
            overwrite=public_id is not None,
        )
    except Exception as err:
        log.error("cloudinary upload failed: %s", err)
        raise ApiError("The upload service didn't accept the file. Please try again.", 502) from err
