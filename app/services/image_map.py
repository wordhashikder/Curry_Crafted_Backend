"""Points catalogue images at Cloudinary (decision D8).

The original product, bundle and plan photos were uploaded to Cloudinary once, byte for byte, by
`python -m app.scripts.upload_catalogue_images`. That script writes app/seed/data/cloudinary-images.json, a plain map of
"/images/..." path -> Cloudinary URL (public addresses, no secrets). The seed applies the map, so every new database
serves the same Cloudinary files. Images that aren't in the map keep their original path.
"""

import json
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Bundle, MealPlan, MediaAsset, OrderItem, Product

MAP_FILE = Path(__file__).resolve().parent.parent / "seed" / "data" / "cloudinary-images.json"


def load_map(path: Path = MAP_FILE) -> dict[str, str]:
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    return {k: v for k, v in data.items() if isinstance(k, str) and isinstance(v, str) and v.startswith("https://")}


def public_id_from_url(url: str) -> str:
    """https://res.cloudinary.com/<cloud>/image/upload/v123/curry-crafted/catalogue/x.jpg -> curry-crafted/catalogue/x"""
    tail = url.split("/upload/", 1)[-1]
    parts = tail.split("/")
    if parts and parts[0].startswith("v") and parts[0][1:].isdigit():
        parts = parts[1:]
    return "/".join(parts).rsplit(".", 1)[0]


def swap(value: Any, mapping: dict[str, str]) -> Any:
    """Replaces mapped paths anywhere inside a string, list or dict."""
    if isinstance(value, str):
        return mapping.get(value, value)
    if isinstance(value, list):
        return [swap(v, mapping) for v in value]
    if isinstance(value, dict):
        return {k: swap(v, mapping) for k, v in value.items()}
    return value


async def apply_map(session: AsyncSession, mapping: dict[str, str] | None = None) -> int:
    """Rewrites image fields that still use a mapped local path. Returns the number of rows changed. Idempotent."""
    mapping = load_map() if mapping is None else mapping
    if not mapping:
        return 0
    changed = 0
    for model, fields in ((Product, ("image", "gallery")), (Bundle, ("image",)), (MealPlan, ("image",)), (OrderItem, ("image", "contents"))):
        for row in (await session.scalars(select(model))).all():
            dirty = False
            for f in fields:
                old = getattr(row, f)
                new = swap(old, mapping)
                if new != old:
                    setattr(row, f, new)
                    dirty = True
            changed += dirty
    # Keep the media library in step with the map (the upload may have been run against another database).
    have = set((await session.scalars(select(MediaAsset.source_path).where(MediaAsset.source_path.in_(list(mapping))))).all())
    for path, url in mapping.items():
        if path not in have:
            session.add(MediaAsset(source_path=path, url=url, public_id=public_id_from_url(url), resource_type="image", original_filename=path.rsplit("/", 1)[-1]))
    await session.flush()
    return changed
