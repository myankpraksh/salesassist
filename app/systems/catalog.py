"""Mock product catalogue (PIM). Static data from mock_data/catalog.json, read once.

In a real store this belongs to another team; a real client can replace this class
as long as it keeps the same async methods. Nothing here changes at run time.
"""

import copy
import functools
import json
from pathlib import Path

DATA_PATH = Path(__file__).with_name("mock_data") / "catalog.json"


@functools.cache
def _load() -> dict:
    return json.loads(DATA_PATH.read_text(encoding="utf-8"))


# Everyday words for a category, so "fridge" finds refrigerators in the staff search too.
QUERY_WORDS = {
    "fridge": "refrigerator", "fridges": "refrigerator", "mobile": "phone", "mobiles": "phone",
    "smartphone": "phone", "television": "tv", "televisions": "tv", "washer": "washing",
    "earphones": "audio", "headphones": "audio", "speaker": "audio", "watch": "smartwatch",
    "aircon": "ac", "notebook": "laptop",
}


def _haystack(product: dict) -> str:
    parts = [
        product["sku"],
        product["name"],
        product["brand"],
        product["category"],
        product["category"].replace("_", " "),
        product["family"],
        *product.get("use_cases", []),
    ]
    return " ".join(parts).lower()


class Catalog:
    """Products as the contract describes them (see docs/architecture.md, section 4)."""

    def __init__(self) -> None:
        data = _load()
        self.store: dict = data["store"]
        self._products: dict[str, dict] = {p["sku"]: p for p in data["products"]}

    async def ensure_seeded(self) -> None:
        """Nothing to seed: the data is static JSON. Kept so every system has the same call."""
        return None

    async def list_products(self, category: str = "", q: str = "") -> list[dict]:
        """Active products, optionally of one category and matching every word of q
        (in the SKU, name, brand, category, family or use cases). Catalogue order."""
        category = category.strip().lower().replace(" ", "_")
        words = [QUERY_WORDS.get(w, w) for w in q.lower().split()]
        found = []
        for product in self._products.values():
            if not product.get("active", True):
                continue
            if category and product["category"] != category:
                continue
            if words:
                text = _haystack(product)
                if not all(word in text for word in words):
                    continue
            found.append(copy.deepcopy(product))
        return found

    async def get_product(self, sku: str) -> dict | None:
        """One product by SKU (any letter case), active or not. None if unknown."""
        sku = (sku or "").strip()
        product = self._products.get(sku) or self._products.get(sku.upper())
        return copy.deepcopy(product) if product else None

    async def categories(self) -> list[str]:
        """Sorted category names that have at least one active product."""
        return sorted({p["category"] for p in self._products.values() if p.get("active", True)})


@functools.cache
def get_catalog() -> Catalog:
    return Catalog()
