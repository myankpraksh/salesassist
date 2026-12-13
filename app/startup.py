"""Seeds the start data of every module. Called once from the app's lifespan and by scripts.

Each module may define `async def ensure_seeded()` that writes its hardcoded start data
when its collection is empty (idempotent). A module that does not exist yet is skipped.
"""

import importlib
import logging

log = logging.getLogger("salesassist")

MODULES = (
    "app.systems.catalog",
    "app.systems.inventory",
    "app.systems.promotions",
    "app.systems.orders",
    "app.services.planogram",
    "app.services.knowledge",
    "app.services.team",
)


async def ensure_seeded_all() -> None:
    for name in MODULES:
        try:
            module = importlib.import_module(name)
        except ImportError:
            log.info("startup: %s is not there yet, skipped", name)
            continue
        seed = getattr(module, "ensure_seeded", None)
        if seed:
            await seed()
