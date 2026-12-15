import re


def slugify(value: str, fallback: str = "item", max_len: int = 60) -> str:
    """Lower-case letters, digits and single dashes: "Six-Curry Multipack!" -> "six-curry-multipack"."""
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")[:max_len].strip("-")
    return slug or fallback
