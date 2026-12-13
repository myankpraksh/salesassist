"""Mock EXTERNAL store systems (catalogue, inventory, promotions, orders/POS).

In a real store these belong to other teams. Here they run on hardcoded data in
app/systems/mock_data, behind small interfaces, so a real one can replace each later.

    from app.systems import get_systems
    systems = get_systems()
    await systems.catalog.get_product("TV-NIMBUS-55")
"""

from types import SimpleNamespace


def get_systems() -> SimpleNamespace:
    """The four systems as attributes: catalog, inventory, promotions, orders.
    Each comes from its module's cached singleton, so this is cheap to call."""
    from .catalog import get_catalog
    from .inventory import get_inventory
    from .orders import get_orders
    from .promotions import get_promotions

    return SimpleNamespace(
        catalog=get_catalog(),
        inventory=get_inventory(),
        promotions=get_promotions(),
        orders=get_orders(),
    )
