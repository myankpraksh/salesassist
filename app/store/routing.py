"""Walking directions on the store grid.

The floor is a grid of cells. Walls are lines between grid dots. A display
fills one cell and shoppers stand in the cell it faces.
"""

import heapq

HEADINGS = {"N": (0, -1), "E": (1, 0), "S": (0, 1), "W": (-1, 0)}
ORDER = "NESW"
DEFAULT_FACING_ORDER = "SENW"


def _wall_edges(walls: list) -> set:
    """Cell pairs that a wall separates."""
    blocked = set()
    for (x1, y1), (x2, y2) in walls:
        if y1 == y2:
            for x in range(min(x1, x2), max(x1, x2)):
                blocked.add(frozenset([(x, y1 - 1), (x, y1)]))
        elif x1 == x2:
            for y in range(min(y1, y2), max(y1, y2)):
                blocked.add(frozenset([(x1 - 1, y), (x1, y)]))
        else:
            raise ValueError("Walls must be horizontal or vertical")
    return blocked


class Grid:
    def __init__(self, store_map: dict, displays: dict):
        self.width = store_map["width"]
        self.height = store_map["height"]
        self.walls = _wall_edges(store_map.get("walls", []))
        self.display_cells = {tuple(d["cell"]) for d in displays.values()}

    def can_step(self, a: tuple, b: tuple) -> bool:
        x, y = b
        return (
            0 <= x < self.width
            and 0 <= y < self.height
            and b not in self.display_cells
            and frozenset([a, b]) not in self.walls
        )

    def facing_of(self, display: dict) -> str:
        """The set facing, else the first open side in a fixed order."""
        if display.get("facing") in HEADINGS:
            return display["facing"]
        cell = tuple(display["cell"])
        for heading in DEFAULT_FACING_ORDER:
            if self.can_step(cell, _move(cell, heading)):
                return heading
        raise ValueError("Display has no open side")


def _move(cell: tuple, heading: str) -> tuple:
    dx, dy = HEADINGS[heading]
    return (cell[0] + dx, cell[1] + dy)


def _relative(from_heading: str, to_heading: str) -> str:
    turn = (ORDER.index(to_heading) - ORDER.index(from_heading)) % 4
    return ["straight", "right", "back", "left"][turn]


def _shortest(grid: Grid, start: tuple, goal: tuple, heading: str) -> list | None:
    """Headings of the shortest walk, preferring fewer turns."""
    queue = [(0, 0, start, heading, [])]
    seen = set()
    while queue:
        steps, turns, cell, facing, path = heapq.heappop(queue)
        if cell == goal:
            return path
        if (cell, facing) in seen:
            continue
        seen.add((cell, facing))
        for next_heading in ORDER:
            nxt = _move(cell, next_heading)
            if grid.can_step(cell, nxt):
                heapq.heappush(
                    queue,
                    (
                        steps + 1,
                        turns + (next_heading != facing),
                        nxt,
                        next_heading,
                        [*path, next_heading],
                    ),
                )
    return None


def directions(
    store_map: dict, displays: dict, from_id: str, to_id: str
) -> dict | None:
    """Turn-by-turn steps, relative to a shopper looking at the first display."""
    grid = Grid(store_map, displays)
    origin, target = displays[from_id], displays[to_id]
    origin_facing = grid.facing_of(origin)
    target_facing = grid.facing_of(target)
    start = _move(tuple(origin["cell"]), origin_facing)
    goal = _move(tuple(target["cell"]), target_facing)
    # The shopper faces the display, which is opposite to the way it faces.
    heading = ORDER[(ORDER.index(origin_facing) + 2) % 4]

    path = _shortest(grid, start, goal, heading)
    if path is None:
        return None

    steps = []
    for move in path:
        if steps and move == heading:
            steps[-1]["bays"] += 1
        else:
            steps.append({"turn": _relative(heading, move), "bays": 1})
            heading = move

    towards_display = ORDER[(ORDER.index(target_facing) + 2) % 4]
    side = {"straight": "ahead", "back": "behind", "left": "left", "right": "right"}[
        _relative(heading, towards_display)
    ]

    words = {
        "straight": "walk straight",
        "right": "turn right and walk",
        "left": "turn left and walk",
        "back": "turn around and walk",
    }
    parts = [
        f"{words[s['turn']]} {s['bays']} bay{'s' if s['bays'] > 1 else ''}"
        for s in steps
    ]
    where = {
        "ahead": "straight ahead",
        "behind": "behind you",
        "left": "on your left",
        "right": "on your right",
    }[side]
    sentence = ", then ".join(parts)
    sentence = f"{sentence[0].upper()}{sentence[1:]}. " if sentence else ""
    return {
        "from_display": from_id,
        "to_display": to_id,
        "steps": steps,
        "arrival_side": side,
        "spoken_english": f"{sentence}Display {to_id} is {where}.",
    }
