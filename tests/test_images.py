"""Cloudinary catalogue images (D8): the path -> URL map is applied to the database, and CLOUDINARY_URL is parsed safely."""

import pytest
from sqlalchemy import select

from app.core.config import get_settings
from app.core.database import session_factory
from app.core.http import ApiError
from app.models import MediaAsset, Product
from app.services import media
from app.services.image_map import apply_map, public_id_from_url, swap

URL = "https://res.cloudinary.com/demo/image/upload/v1700000000/curry-crafted/catalogue/products/balti-chicken.jpg"


def test_public_id_and_swap():
    assert public_id_from_url(URL) == "curry-crafted/catalogue/products/balti-chicken"
    mapping = {"/images/a.jpg": "https://x/a.jpg"}
    assert swap({"g": ["/images/a.jpg", "/images/b.jpg"], "n": 1}, mapping) == {"g": ["https://x/a.jpg", "/images/b.jpg"], "n": 1}


async def test_apply_map_updates_catalogue_and_media_library():
    async with session_factory()() as s:
        product = (await s.scalars(select(Product).order_by(Product.id).limit(1))).one()
        path, old_gallery = product.image, list(product.gallery)
        mapping = {path: URL}
        assert await apply_map(s, mapping) >= 1
        assert product.image == URL
        assert product.gallery == [URL if g == path else g for g in old_gallery]
        assert (await s.scalars(select(MediaAsset).where(MediaAsset.source_path == path))).one().public_id.endswith("balti-chicken")
        assert await apply_map(s, mapping) == 0  # idempotent
        await s.rollback()


def test_cloudinary_url_is_parsed_without_leaking(monkeypatch):
    monkeypatch.setenv("CLOUDINARY_URL", "cloudinary://123:abc%2Fdef@my-cloud")
    get_settings.cache_clear()
    try:
        media._cloudinary()
        import cloudinary

        cfg = cloudinary.config()
        assert (cfg.cloud_name, cfg.api_key, cfg.api_secret) == ("my-cloud", "123", "abc/def")
        monkeypatch.setenv("CLOUDINARY_URL", "https://not-cloudinary")
        get_settings.cache_clear()
        with pytest.raises(ApiError) as err:
            media._cloudinary()
        assert err.value.status == 503 and "abc" not in err.value.error
    finally:
        get_settings.cache_clear()
