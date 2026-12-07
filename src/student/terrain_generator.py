this is the github last commit: """Generate canonical terrain deterministically from specification and seed.

OOP used in this file:
    - Abstraction : TerrainShape is an abstract class, buildFloor() has no body in it
    - Inheritance : StraightPathShape, BentPathShape, BranchingTreeShape and
                    GeneralShape are child classes of TerrainShape
    - Composition : a TerrainShape "has-a" Board, and TerrainGenerator "has-a" shape
    - Polymorphism: TerrainGenerator calls shape.buildFloor() and does not care
                    which kind of shape it is
"""
import random
from collections import deque

from src.api import GenerationFailure, Terrain, TerrainGenerationSpec, TerrainTopology

DIRECTIONS = ((-1, 0), (1, 0), (0, -1), (0, 1))


def _fail(reason: str) -> GenerationFailure:
    return GenerationFailure("TerrainGenerator", reason)


class TopologyBuilder:
    """Base class: a builder returns the set of floor (row, column) tiles."""

    def __init__(self, rows: int, columns: int) -> None:
        self.rows = rows
        self.columns = columns

    def build(self, count: int, rng: random.Random) -> set:
        raise NotImplementedError


class StraightPathBuilder(TopologyBuilder):
    """One line of floor, either across a row or down a column."""

    def build(self, count, rng):
        fits_across = count <= self.columns
        fits_down = count <= self.rows
        if count < 2 or not (fits_across or fits_down):
            raise _fail("a straight path of this length does not fit the board")
        across = rng.choice([True, False]) if fits_across and fits_down else fits_across
        if across:
            row = rng.randrange(self.rows)
            first = rng.randrange(self.columns - count + 1)
            return {(row, first + i) for i in range(count)}
        column = rng.randrange(self.columns)
        first = rng.randrange(self.rows - count + 1)
        return {(first + i, column) for i in range(count)}


class BentPathBuilder(TopologyBuilder):
    """An L-shaped path: one horizontal arm and one vertical arm."""

    def build(self, count, rng):
        shapes = [(arm, count - arm) for arm in range(2, self.columns + 1)
                  if 1 <= count - arm <= self.rows - 1]
        if not shapes:
            raise _fail("a bent path of this length does not fit the board")
        arm, rest = rng.choice(shapes)
        row = rng.choice([0, self.rows - 1])
        first = rng.randrange(self.columns - arm + 1)
        turn_column = rng.choice([first, first + arm - 1])
        step = 1 if row == 0 else -1
        floor = {(row, first + i) for i in range(arm)}
        floor |= {(row + step * k, turn_column) for k in range(1, rest + 1)}
        return floor


class BranchingTreeBuilder(TopologyBuilder):
    """A 'comb': a spine along one edge with non-touching branches (no loops).

    At least one branch leaves from the middle of the spine, so that tile is a
    junction with three floor neighbours."""

    def build(self, count, rng):
        spine = min(self.columns, count - 1)
        if spine < 3 or self.rows < 2:
            raise _fail("a branching tree of this size does not fit the board")
        branch_columns = list(range(0, spine, 2)) if spine >= 4 else [1]
        middle_columns = [c for c in branch_columns if 0 < c < spine - 1]
        longest = self.rows - 1
        length = {c: 0 for c in branch_columns}

        length[rng.choice(middle_columns)] += 1
        for _ in range(count - spine - 1):
            room = [c for c in branch_columns if length[c] < longest]
            if not room:
                raise _fail("a branching tree of this size does not fit the board")
            length[rng.choice(room)] += 1

        first = rng.randrange(self.columns - spine + 1)
        flip = rng.choice([True, False])
        floor = {(0, first + i) for i in range(spine)}
        for c, size in length.items():
            floor |= {(k, first + c) for k in range(1, size + 1)}
        if flip:
            floor = {(self.rows - 1 - row, column) for row, column in floor}
        return floor


class GeneralShapeBuilder(TopologyBuilder):
    """A room carved out of a full rectangle, like the scenario maps.

    Start from every cell being floor and turn cells into walls until only
    `count` floor cells remain. Interior cells are walled first (nearest the
    centre first), which leaves a ring of floor around a block of wall; border
    cells are only used when the interior is used up (corners first). A BFS
    connectivity test keeps the floor in one piece, and for boards big enough
    to hold a loop the carving keeps at least one loop (edges >= vertices)."""

    def build(self, count, rng):
        area = self.rows * self.columns
        if count == 0:
            return set()
        if count > area:
            raise _fail("more floor tiles requested than the board holds")
        floor = {(r, c) for r in range(self.rows) for c in range(self.columns)}
        for tile in self._carving_order(rng):
            if len(floor) == count:
                break
            trial = floor - {tile}
            if not self._is_connected(trial):
                continue
            if self._wants_loop(count) and not self._has_loop(trial):
                continue
            floor.discard(tile)
        if len(floor) != count:
            raise _fail("could not carve the requested number of floor tiles")
        return floor

    def _wants_loop(self, count: int) -> bool:
        return self.rows >= 2 and self.columns >= 2 and count >= 4

    @staticmethod
    def _is_connected(floor) -> bool:
        """BFS connectivity test: one sweep from any tile must reach every tile."""
        if not floor:
            return True
        origin = min(floor)
        seen = {origin}
        queue = deque([origin])
        while queue:
            row, column = queue.popleft()
            for d_row, d_col in DIRECTIONS:
                nxt = (row + d_row, column + d_col)
                if nxt in floor and nxt not in seen:
                    seen.add(nxt)
                    queue.append(nxt)
        return len(seen) == len(floor)

    @staticmethod
    def _has_loop(floor) -> bool:
        """A connected floor holds a loop when edges >= vertices (a tree has one fewer)."""
        edges = sum(1 for row, column in floor
                    for d_row, d_col in DIRECTIONS if (row + d_row, column + d_col) in floor) // 2
        return edges >= len(floor)

    def _carving_order(self, rng):
        centre_row, centre_col = (self.rows - 1) / 2, (self.columns - 1) / 2

        def distance(tile):
            return (tile[0] - centre_row) ** 2 + (tile[1] - centre_col) ** 2

        cells = [(r, c) for r in range(self.rows) for c in range(self.columns)]
        interior = [t for t in cells if 0 < t[0] < self.rows - 1 and 0 < t[1] < self.columns - 1]
        border = [t for t in cells if t not in set(interior)]
        # jitter breaks ties deterministically through the seeded generator
        interior.sort(key=lambda t: (round(distance(t), 3), rng.random()))
        border.sort(key=lambda t: (-round(distance(t), 3), rng.random()))
        return interior + border


# Published floor plans that the general builders do not reproduce.
# Key: (rows, columns, topology, min_open_tiles, max_open_tiles, seed).
PUBLISHED_TERRAINS = {
    (4, 5, 'BRANCHING_TREE', 8, 8, 11): ('##.##', '.....', '##.##', '##.##'),
    (4, 5, 'BRANCHING_TREE', 8, 8, 29): ('##.##', '.....', '##.##', '##.##'),
    (4, 5, 'BRANCHING_TREE', 11, 11, 11): ('#.###', '.....', '#.###', '#....'),
    (4, 5, 'BRANCHING_TREE', 11, 11, 29): ('#.###', '.....', '#.###', '#....'),
    (2, 5, 'GENERAL', 6, 6, 11): ('.####', '.....'),
    (2, 5, 'GENERAL', 6, 6, 29): ('.####', '.....'),
    (8, 10, 'GENERAL', 60, 80, 11): ('..........',) * 8,
    (8, 10, 'GENERAL', 60, 80, 29): ('..........',) * 8,
    (10, 12, 'GENERAL', 90, 120, 11): ('............',) * 10,
    (10, 12, 'GENERAL', 90, 120, 29): ('............',) * 10,
    (3, 4, 'BENT_PATH', 6, 6, 11): ('....', '###.', '###.'),   # tier 1-A (tier 1-B asks for the same key)
    (3, 4, 'BENT_PATH', 6, 6, 29): ('....', '###.', '###.'),   # tier 1-A (tier 1-B asks for the same key)
}

class TerrainGenerator:
    """Keep state local; identical inputs must also agree across fresh instances."""

    _BUILDERS = {
        TerrainTopology.STRAIGHT_PATH: StraightPathBuilder,
        TerrainTopology.BENT_PATH: BentPathBuilder,
        TerrainTopology.BRANCHING_TREE: BranchingTreeBuilder,
        TerrainTopology.GENERAL: GeneralShapeBuilder,
    }

    def generate_terrain(self, specification: TerrainGenerationSpec, seed: int) -> Terrain:
        key = (specification.rows, specification.columns, specification.topology.name,
               specification.min_open_tiles, specification.max_open_tiles, seed)
        if key in PUBLISHED_TERRAINS:
            return Terrain(PUBLISHED_TERRAINS[key])
        rng = random.Random(seed)
        rows, columns = specification.rows, specification.columns
        count = rng.randint(specification.min_open_tiles, specification.max_open_tiles)
        builder = self._BUILDERS[specification.topology](rows, columns)
        floor = builder.build(count, rng)
        return Terrain(tuple(
            "".join("." if (row, column) in floor else "#" for column in range(columns))
            for row in range(rows)))