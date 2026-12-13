"""Displays and the floor map: the planogram.

Collections: `displays/{id}` and `config/floor_map` (`{"json": "<map as JSON text>"}`, because
Firestore cannot hold nested arrays). Reads are open. Writes need the role manager, are
checked as a whole (the state after the change must have no new problem) and are audited.

The pure functions `check_map` and `check_floor` hold every rule and need no event loop,
so scripts and tests can use them alone.
"""

import inspect
import json
import logging
import re
from collections import Counter, deque
from pathlib import Path

from app.store import routing
from app.store.docstore import get_docstore

from . import audit
from .common import Actor, ServiceError, now, require_role

log = logging.getLogger("salesassist")

DISPLAYS = "displays"
CONFIG = "config"
MAP_ID = "floor_map"
SEED_FILE = Path(__file__).with_name("mock_data") / "planogram.json"
ID_PATTERN = re.compile(r"^\d{1,3}$")
FACINGS = "NESW"
MAX_SIZE = 60
EDITABLE = {"name", "sku", "cell", "facing", "zone"}


# ---------------------------------------------------------------- pure rules


def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_point(value) -> bool:
    return isinstance(value, list | tuple) and len(value) == 2 and all(map(_is_int, value))


def check_map(raw) -> list[str]:
    """Problems with a floor map value, in plain words. Empty when the map is fine."""
    if not isinstance(raw, dict):
        return ["The floor map must be an object with width, height and walls."]
    problems = []
    width, height = raw.get("width"), raw.get("height")
    for label, value in (("width", width), ("height", height)):
        if not _is_int(value) or not 1 <= value <= MAX_SIZE:
            problems.append(f"The floor {label} must be a whole number from 1 to {MAX_SIZE}.")
    if problems:
        return problems
    walls = raw.get("walls", [])
    if not isinstance(walls, list):
        return ["Walls must be a list of lines."]
    for number, wall in enumerate(walls, start=1):
        if not (
            isinstance(wall, list | tuple)
            and len(wall) == 2
            and all(_is_point(p) for p in wall)
        ):
            problems.append(f"Wall {number} must be two points, like [[0, 4], [5, 4]].")
            continue
        (x1, y1), (x2, y2) = wall
        if (x1 == x2) == (y1 == y2):
            problems.append(
                f"Wall {number} must be a straight line, across or down, and longer than zero."
            )
        if not all(0 <= x <= width and 0 <= y <= height for x, y in wall):
            problems.append(f"Wall {number} goes outside the floor.")
    zones = raw.get("zones", [])
    if not isinstance(zones, list):
        return [*problems, "Zones must be a list."]
    for number, zone in enumerate(zones, start=1):
        if not isinstance(zone, dict) or not str(zone.get("name", "")).strip():
            problems.append(f"Zone {number} needs a name.")
            continue
        label = f"Zone {zone['name']}"
        corners = [zone.get(k) for k in ("x1", "y1", "x2", "y2")]
        if not all(map(_is_int, corners)):
            problems.append(f"{label} needs whole numbers x1, y1, x2 and y2.")
            continue
        x1, y1, x2, y2 = corners
        if not (0 <= x1 <= x2 < width and 0 <= y1 <= y2 < height):
            problems.append(f"{label} must be a box of cells inside the floor.")
    return problems


def normalize_map(raw: dict) -> dict:
    """A clean copy of a valid map: {width, height, walls, zones}. Check it with check_map first."""
    return {
        "width": raw["width"],
        "height": raw["height"],
        "walls": [[list(p) for p in wall] for wall in raw.get("walls", [])],
        "zones": [
            {
                "name": str(z["name"]).strip(),
                **{k: z[k] for k in ("x1", "y1", "x2", "y2")},
            }
            for z in raw.get("zones", [])
        ],
    }


def standing_cell(cell, facing: str) -> tuple[int, int]:
    """The cell a shopper stands in to use a display."""
    dx, dy = routing.HEADINGS[facing]
    return (cell[0] + dx, cell[1] + dy)


def zone_for(store_map: dict, cell) -> str:
    for zone in store_map.get("zones", []):
        if zone["x1"] <= cell[0] <= zone["x2"] and zone["y1"] <= cell[1] <= zone["y2"]:
            return zone["name"]
    return ""


def _walls(store_map: dict) -> set:
    try:
        return routing._wall_edges(store_map.get("walls", []))
    except ValueError:
        return set()


def _step_ok(store_map, blocked_cells, walls, a, b) -> bool:
    x, y = b
    return (
        0 <= x < store_map["width"]
        and 0 <= y < store_map["height"]
        and b not in blocked_cells
        and frozenset([a, b]) not in walls
    )


def first_open_facing(store_map: dict, cell, other_cells=()) -> str | None:
    """The first open side in the order S, E, N, W, or None when the cell is boxed in."""
    walls = _walls(store_map)
    blocked = {tuple(c) for c in other_cells}
    for heading in routing.DEFAULT_FACING_ORDER:
        if _step_ok(store_map, blocked, walls, tuple(cell), standing_cell(cell, heading)):
            return heading
    return None


def check_floor(store_map: dict, displays: list[dict], sku_exists=None) -> list[str]:
    """Every problem in a set of ACTIVE displays on a map, in plain words.

    displays: dicts with id, cell, facing, sku. sku_exists: a function sku -> bool, or None
    to skip the catalogue check. Rules: ids are 1 to 3 digits, each cell is inside the floor
    and used once, the side a display faces is open, every display can be reached from every
    other, the SKU is in the catalogue and on one display only.
    """
    problems = check_map(store_map)
    if problems:
        return problems
    walls = _walls(store_map)
    width, height = store_map["width"], store_map["height"]
    problems = []
    valid_ids: set[str] = set()
    cell_owner: dict[tuple, str] = {}
    sku_owner: dict[str, str] = {}
    valid: dict[str, tuple] = {}  # id -> cell, for displays with a usable cell
    for d in displays:
        did = str(d.get("id", ""))
        label = f"Display {did}"
        if not ID_PATTERN.match(did):
            problems.append(f"{label}: the number must be 1 to 3 digits.")
        if did in valid_ids:
            problems.append(f"{label}: the number is used more than once.")
            continue
        valid_ids.add(did)
        cell = d.get("cell")
        if not _is_point(cell):
            problems.append(f"{label}: the cell must be two whole numbers, like [2, 1].")
            continue
        cell = tuple(cell)
        if not (0 <= cell[0] < width and 0 <= cell[1] < height):
            problems.append(
                f"{label}: cell {list(cell)} is outside the floor "
                f"({width} cells across, {height} down)."
            )
            continue
        if cell in cell_owner:
            problems.append(
                f"{label}: cell {list(cell)} is already used by display {cell_owner[cell]}."
            )
            continue
        cell_owner[cell] = did
        valid[did] = cell
        sku = d.get("sku")
        if sku:
            if sku_exists is not None and not sku_exists(sku):
                problems.append(f"{label}: product {sku} is not in the catalogue.")
            if sku in sku_owner:
                problems.append(f"{label}: product {sku} is already on display {sku_owner[sku]}.")
            else:
                sku_owner[sku] = did
    blocked_cells = set(cell_owner)
    stands: dict[str, tuple] = {}
    for d in displays:
        did = str(d.get("id", ""))
        if did not in valid or cell_owner.get(valid[did]) != did:
            continue
        label = f"Display {did}"
        facing = d.get("facing")
        if facing not in tuple(FACINGS):
            problems.append(f"{label}: facing must be N, E, S or W.")
            continue
        cell = valid[did]
        stand = standing_cell(cell, facing)
        if not (0 <= stand[0] < width and 0 <= stand[1] < height):
            problems.append(f"{label}: the side it faces ({facing}) is outside the floor.")
        elif stand in blocked_cells:
            problems.append(
                f"{label}: the side it faces ({facing}) is blocked by display "
                f"{cell_owner[stand]}."
            )
        elif frozenset([cell, stand]) in walls:
            problems.append(f"{label}: there is a wall on the side it faces ({facing}).")
        else:
            stands[did] = stand
    if len(stands) > 1:
        ordered = sorted(stands, key=lambda i: (len(i), i))
        first = ordered[0]
        seen = {stands[first]}
        queue = deque([stands[first]])
        while queue:
            here = queue.popleft()
            for heading in routing.ORDER:
                nxt = standing_cell(here, heading)
                if nxt not in seen and _step_ok(store_map, blocked_cells, walls, here, nxt):
                    seen.add(nxt)
                    queue.append(nxt)
        for did in ordered[1:]:
            if stands[did] not in seen:
                problems.append(
                    f"Display {did} cannot be reached from display {first}: "
                    "walls or other displays block the way."
                )
    return problems


def new_problems(before: list[str], after: list[str]) -> list[str]:
    """Problems in `after` that were not already in `before`."""
    left = Counter(before)
    out = []
    for problem in after:
        if left[problem] > 0:
            left[problem] -= 1
        else:
            out.append(problem)
    return out


def load_seed() -> dict:
    return json.loads(SEED_FILE.read_text(encoding="utf-8"))


# ---------------------------------------------------------------- catalogue


def _get_catalog():
    """The product catalogue (tests replace this)."""
    from app.systems.catalog import get_catalog

    return get_catalog()


async def _known_skus() -> set[str] | None:
    """All catalogue SKUs, or None when the catalogue module is not there."""
    try:
        catalog = _get_catalog()
        if inspect.isawaitable(catalog):
            catalog = await catalog
    except ImportError:
        log.warning("planogram: the catalogue is not available, SKU check skipped")
        return None
    return {p["sku"] for p in await catalog.list_products()}


async def product_name(sku: str | None) -> str | None:
    """The catalogue name of a SKU, or None."""
    if not sku:
        return None
    try:
        catalog = _get_catalog()
        if inspect.isawaitable(catalog):
            catalog = await catalog
        product = await catalog.get_product(sku)
    except (ImportError, ServiceError):
        return None
    return product["name"] if product else None


# ---------------------------------------------------------------- reads


def _order(display: dict) -> tuple:
    did = str(display["id"])
    return (int(did) if did.isdigit() else 10**6, did)


async def _all_displays() -> list[dict]:
    return sorted(await get_docstore().list(DISPLAYS), key=_order)


async def list_displays(include_retired: bool = False) -> list[dict]:
    displays = await _all_displays()
    if include_retired:
        return displays
    return [d for d in displays if d.get("status") == "active"]


async def get_display(display_id: str, include_retired: bool = False) -> dict | None:
    """A display by id. A retired or unknown display gives None (the shopper page answers 404),
    unless include_retired is set (the staff screens)."""
    display = await get_docstore().get(DISPLAYS, str(display_id))
    if display is None or (display.get("status") != "active" and not include_retired):
        return None
    return display


async def display_for_sku(sku: str) -> dict | None:
    for display in await list_displays():
        if display.get("sku") == sku:
            return display
    return None


async def get_floor_map() -> dict:
    doc = await get_docstore().get(CONFIG, MAP_ID)
    if doc is None:
        await ensure_seeded()
        doc = await get_docstore().get(CONFIG, MAP_ID)
    if doc is None:
        raise ServiceError("not_found", "There is no floor map yet.")
    return json.loads(doc["json"])


async def _state_problems(active: list[dict], store_map: dict) -> list[str]:
    skus = await _known_skus()
    return check_floor(store_map, active, None if skus is None else skus.__contains__)


def _refuse(problems: list[str], what: str) -> ServiceError:
    extra = f" (and {len(problems) - 1} more)" if len(problems) > 1 else ""
    return ServiceError("invalid", f"{what} {problems[0]}{extra}", problems)


def _cell_from(value) -> list[int]:
    if not _is_point(value):
        raise ServiceError("invalid", "The cell must be two whole numbers, like [2, 1].", [
            "The cell must be two whole numbers, like [2, 1]."
        ])
    return [int(value[0]), int(value[1])]


def _facing_from(value) -> str:
    facing = str(value or "").strip().upper()
    if facing not in tuple(FACINGS):
        message = "Facing must be N, E, S or W."
        raise ServiceError("invalid", message, [message])
    return facing


def _clean_sku(value) -> str | None:
    sku = str(value).strip() if value not in (None, "") else ""
    return sku or None


def _next_id(displays: list[dict]) -> str:
    used = {int(d["id"]) for d in displays if str(d["id"]).isdigit()}
    candidate = max(used, default=0) + 1
    if candidate > 999:
        candidate = next((n for n in range(1, 1000) if n not in used), 0)
    if not candidate:
        raise ServiceError("invalid", "All display numbers from 1 to 999 are used.")
    return str(candidate)


async def check_placement(
    display_id: str | None, cell, facing: str, sku: str | None
) -> dict:
    """Would this placement work? {"ok": bool, "problems": [plain sentences]}.
    display_id None means a new display. Only problems the change would add are listed."""
    store_map = await get_floor_map()
    active = await list_displays()
    before = await _state_problems(active, store_map)
    is_new = not display_id
    did = str(display_id) if display_id else _next_id(await _all_displays())
    candidate = {"id": did, "cell": cell, "facing": facing, "sku": _clean_sku(sku)}
    others = [d for d in active if str(d["id"]) != did]
    problems = new_problems(before, await _state_problems([*others, candidate], store_map))
    if display_id and not any(str(d["id"]) == did for d in active):
        problems.insert(0, f"Display {did} is not an active display.")
    if is_new:
        problems = [p.replace(f"Display {did}", "The new display") for p in problems]
    return {"ok": not problems, "problems": problems}


# ---------------------------------------------------------------- writes


async def create_display(data: dict, actor: Actor) -> dict:
    require_role(actor, "manager")
    unknown = set(data) - EDITABLE - {"id"}
    if unknown:
        raise ServiceError("invalid", f"Unknown fields: {', '.join(sorted(unknown))}.")
    everything = await _all_displays()
    active = [d for d in everything if d.get("status") == "active"]
    store_map = await get_floor_map()
    raw_id = data.get("id")
    did = str(raw_id).strip() if raw_id not in (None, "") else _next_id(everything)
    if not ID_PATTERN.match(did):
        message = "The display number must be 1 to 3 digits."
        raise ServiceError("invalid", message, [message])
    existing = next((d for d in everything if str(d["id"]) == did), None)
    if existing:
        retired = " It is retired: restore it instead." if existing["status"] != "active" else ""
        raise ServiceError("conflict", f"Display {did} already exists.{retired}")
    cell = _cell_from(data.get("cell"))
    if data.get("facing") in (None, ""):
        facing = first_open_facing(store_map, cell, [d["cell"] for d in active])
        if facing is None:
            raise _refuse([f"Display {did}: every side of cell {cell} is blocked."], "")
    else:
        facing = _facing_from(data["facing"])
    stamp = now()
    record = {
        "id": did,
        "name": str(data.get("name") or "").strip() or f"Display {did}",
        "sku": _clean_sku(data.get("sku")),
        "cell": cell,
        "facing": facing,
        "zone": str(data["zone"]).strip() if data.get("zone") else zone_for(store_map, cell),
        "status": "active",
        "created_at": stamp,
        "updated_at": stamp,
        "updated_by": actor.get("email", ""),
    }
    before = await _state_problems(active, store_map)
    problems = new_problems(before, await _state_problems([*active, record], store_map))
    if problems:
        raise _refuse(problems, "The display cannot be saved.")
    await get_docstore().set(DISPLAYS, did, record)
    await audit.record(actor, "create", "display", did, f"Added display {did}.", after=record)
    return record


async def update_display(display_id: str, patch: dict, actor: Actor) -> dict:
    require_role(actor, "manager")
    unknown = set(patch) - EDITABLE
    if unknown:
        raise ServiceError("invalid", f"Unknown fields: {', '.join(sorted(unknown))}.")
    did = str(display_id)
    current = await get_display(did, include_retired=True)
    if current is None:
        raise ServiceError("not_found", f"Display {did} does not exist.")
    if current["status"] != "active":
        raise ServiceError("conflict", f"Display {did} is retired. Restore it first.")
    store_map = await get_floor_map()
    active = await list_displays()
    new = dict(current)
    if "name" in patch:
        new["name"] = str(patch["name"] or "").strip() or f"Display {did}"
    if "sku" in patch:
        new["sku"] = _clean_sku(patch["sku"])
    if "cell" in patch:
        new["cell"] = _cell_from(patch["cell"])
        if "zone" not in patch and new["cell"] != current["cell"]:
            new["zone"] = zone_for(store_map, new["cell"]) or current.get("zone", "")
    if "facing" in patch:
        new["facing"] = _facing_from(patch["facing"])
    if "zone" in patch:
        new["zone"] = str(patch["zone"] or "").strip()
    before = await _state_problems(active, store_map)
    others = [d for d in active if str(d["id"]) != did]
    problems = new_problems(before, await _state_problems([*others, new], store_map))
    if problems:
        raise _refuse(problems, "The change cannot be saved.")
    new["updated_at"] = now()
    new["updated_by"] = actor.get("email", "")
    await get_docstore().set(DISPLAYS, did, new)
    await audit.record(
        actor, "update", "display", did, f"Changed display {did}.", before=current, after=new
    )
    return new


async def retire_display(display_id: str, actor: Actor) -> dict:
    """Retire is the delete: the cell and the product are free again, the number stays taken."""
    require_role(actor, "manager")
    did = str(display_id)
    current = await get_display(did, include_retired=True)
    if current is None:
        raise ServiceError("not_found", f"Display {did} does not exist.")
    if current["status"] != "active":
        raise ServiceError("conflict", f"Display {did} is already retired.")
    new = {**current, "status": "retired", "updated_at": now(), "updated_by": actor.get("email", "")}
    await get_docstore().set(DISPLAYS, did, new)
    await audit.record(
        actor, "delete", "display", did, f"Retired display {did}.", before=current, after=new
    )
    return new


async def restore_display(display_id: str, actor: Actor) -> dict:
    require_role(actor, "manager")
    did = str(display_id)
    current = await get_display(did, include_retired=True)
    if current is None:
        raise ServiceError("not_found", f"Display {did} does not exist.")
    if current["status"] == "active":
        raise ServiceError("conflict", f"Display {did} is already active.")
    store_map = await get_floor_map()
    active = await list_displays()
    new = {**current, "status": "active", "updated_at": now(), "updated_by": actor.get("email", "")}
    before = await _state_problems(active, store_map)
    problems = new_problems(before, await _state_problems([*active, new], store_map))
    if problems:
        raise _refuse(problems, "The display cannot be restored.")
    await get_docstore().set(DISPLAYS, did, new)
    await audit.record(
        actor, "restore", "display", did, f"Restored display {did}.", before=current, after=new
    )
    return new


async def update_floor_map(raw: dict, actor: Actor) -> dict:
    require_role(actor, "manager")
    problems = check_map(raw)
    if problems:
        raise _refuse(problems, "The floor map cannot be saved.")
    new_map = normalize_map(raw)
    old_map = await get_floor_map()
    active = await list_displays()
    before = await _state_problems(active, old_map)
    problems = new_problems(before, await _state_problems(active, new_map))
    if problems:
        raise _refuse(problems, "The floor map cannot be saved.")
    await get_docstore().set(CONFIG, MAP_ID, {"json": json.dumps(new_map)})
    await audit.record(
        actor, "update", "map", MAP_ID, "Changed the floor map.", before=old_map, after=new_map
    )
    return new_map


async def directions(from_id: str, to_id: str) -> dict:
    """Walking steps between two active displays (see app/store/routing.py)."""
    active = {str(d["id"]): d for d in await list_displays()}
    for did in (str(from_id), str(to_id)):
        if did not in active:
            raise ServiceError("not_found", f"Display {did} is not available.")
    store_map = await get_floor_map()
    grid_displays = {i: {"cell": d["cell"], "facing": d["facing"]} for i, d in active.items()}
    try:
        route = routing.directions(store_map, grid_displays, str(from_id), str(to_id))
    except ValueError as error:
        raise ServiceError("invalid", f"The floor map cannot be used for directions: {error}") from None
    if route is None:
        raise ServiceError(
            "not_found", f"There is no walking route from display {from_id} to display {to_id}."
        )
    return route


# ---------------------------------------------------------------- seed


async def ensure_seeded() -> None:
    """Writes the start displays and the floor map from mock_data/planogram.json when missing."""
    store = get_docstore()
    seed = load_seed()
    if await store.get(CONFIG, MAP_ID) is None:
        await store.set(CONFIG, MAP_ID, {"json": json.dumps(normalize_map(seed["map"]))})
    if not await store.list(DISPLAYS, limit=1):
        stamp = now()
        for display in seed["displays"]:
            await store.set(
                DISPLAYS,
                display["id"],
                {
                    "name": f"Display {display['id']}",
                    "sku": None,
                    "zone": "",
                    **display,
                    "status": "active",
                    "created_at": stamp,
                    "updated_at": stamp,
                    "updated_by": "seed",
                },
            )
