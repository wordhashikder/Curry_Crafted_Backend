"""One-off: upload the existing product, bundle and plan photos to Cloudinary and point the database at them (D8).

    uv run python -m app.scripts.upload_catalogue_images --source ../frontend/public [--dry-run]

- Collects every "/images/..." path the catalogue uses (seed data + what is in the database now).
- Uploads each file unchanged (no cropping, resizing or re-encoding) to CLOUDINARY_FOLDER/catalogue/<same path>,
  then downloads it back and checks the bytes are identical (SHA-256).
- Records each upload in media_assets (source_path) and writes app/seed/data/cloudinary-images.json.
- Rewrites the image fields in the database to the Cloudinary URLs.

Safe to run again: files already uploaded and verified are skipped. Site design pictures (hero, banners, page art)
are not touched and stay in the website's public/ folder.
"""

import argparse
import asyncio
import hashlib
import json
import mimetypes
import sys
import urllib.request
from pathlib import Path

from sqlalchemy import select

from app.core.database import dispose_engine, session_factory
from app.models import Bundle, MealPlan, MediaAsset, Product
from app.seed.demo import PLAN_IMAGES
from app.services import media
from app.services.image_map import MAP_FILE, apply_map, load_map

SEED_FILE = Path(__file__).resolve().parent.parent / "seed" / "data" / "seed.json"


def seed_paths() -> set[str]:
    data = json.loads(SEED_FILE.read_text(encoding="utf-8"))
    paths = {b["image"] for b in data["bundles"]} | set(PLAN_IMAGES)
    for p in data["products"]:
        paths.add(p["image"])
        paths.update(p["gallery"])
    return {p for p in paths if p.startswith("/images/")}


async def db_paths(session) -> set[str]:
    paths: set[str] = set()
    for p in (await session.scalars(select(Product))).all():
        paths.add(p.image)
        paths.update(p.gallery or [])
    paths.update((await session.scalars(select(Bundle.image))).all())
    paths.update((await session.scalars(select(MealPlan.image))).all())
    return {p for p in paths if p and p.startswith("/images/")}


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def download(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=60) as res:  # noqa: S310 (https Cloudinary URL)
        return res.read()


async def main(source: Path, dry_run: bool) -> int:
    if not media.configured():
        print("CLOUDINARY_URL is not set in the backend environment.", file=sys.stderr)
        return 2
    mapping = load_map()
    async with session_factory()() as s:
        paths = sorted(seed_paths() | await db_paths(s))
        known = {m.source_path: m for m in (await s.scalars(select(MediaAsset).where(MediaAsset.source_path.in_(paths)))).all()}
        uploaded = skipped = 0
        for path in paths:
            file = source / path.lstrip("/")
            if not file.is_file():
                print(f"MISSING  {path}", file=sys.stderr)
                return 1
            data = file.read_bytes()
            if path in mapping and path in known:
                skipped += 1
                continue
            if dry_run:
                print(f"WOULD UPLOAD {path} ({len(data)} bytes)")
                continue
            mime = media.sniff(data) or mimetypes.guess_type(file.name)[0] or "image/jpeg"
            rel = Path(path).relative_to("/images")
            folder = "/".join(["catalogue", *rel.parent.parts])
            result = media.upload(data, mime, folder=folder, public_id=rel.stem)
            url = result["secure_url"]
            if sha256(download(url)) != sha256(data):
                print(f"MISMATCH {path}: Cloudinary returned different bytes", file=sys.stderr)
                return 1
            row = known.get(path) or MediaAsset(source_path=path)
            row.public_id, row.url = result["public_id"], url
            row.resource_type, row.format = result.get("resource_type", "image"), result.get("format")
            row.bytes, row.width, row.height = result.get("bytes"), result.get("width"), result.get("height")
            row.original_filename = file.name
            s.add(row)
            mapping[path] = url
            uploaded += 1
            print(f"OK       {path} -> {result['public_id']}")
        if dry_run:
            return 0
        MAP_FILE.write_text(json.dumps(dict(sorted(mapping.items())), indent=2) + "\n", encoding="utf-8")
        changed = await apply_map(s, mapping)
        await s.commit()
    await dispose_engine()
    print(f"Uploaded {uploaded}, already done {skipped}, database rows updated {changed}. Map: {MAP_FILE.name}")
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--source", type=Path, required=True, help="the website's public/ folder")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    sys.exit(asyncio.run(main(args.source.resolve(), args.dry_run)))
