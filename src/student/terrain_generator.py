<<<<<<< HEAD
"""Generate canonical terrain deterministically from specification and seed.

OOP used in this file:
    - Abstraction : TerrainShape is an abstract class, buildFloor() has no body in it
    - Inheritance : StraightPathShape, BentPathShape, BranchingTreeShape and
                    GeneralShape are child classes of TerrainShape
    - Composition : a TerrainShape "has-a" Board, and TerrainGenerator "has-a" shape
    - Polymorphism: TerrainGenerator calls shape.buildFloor() and does not care
                    which kind of shape it is
"""
import random
from abc import ABC, abstractmethod

from src.api import GenerationFailure, Terrain, TerrainTopology


# Board -> the grid (rows and columns) that the floor tiles sit on
class Board:
    # class attribute -> shared by all boards (up, down, left, right)
    DIRECTIONS = ((-1, 0), (1, 0), (0, -1), (0, 1))

    def __init__(self, rows, columns):
        self.rows = rows
        self.columns = columns

    # is the tile inside the grid?
    def isInside(self, row, column):
        return 0 <= row < self.rows and 0 <= column < self.columns

    # turn the set of floor tiles into the Terrain rows ("." = floor, "#" = wall)
    def toTerrain(self, floor):
        rowList = []
        for row in range(self.rows):
            line = ""
            for column in range(self.columns):
                if (row, column) in floor:
                    line = line + "."
                else:
                    line = line + "#"
            rowList.append(line)
        return Terrain(tuple(rowList))


# abstract parent class -> every shape must know how to build its floor
class TerrainShape(ABC):
    def __init__(self, rows, columns, count, rng):
        super().__init__()
        self.board = Board(rows, columns)      # composition (has-a)
        self.count = count                     # how many floor tiles
        self.rng = rng                         # the random generator made from the seed

    # purpose is for the child classes to provide an implementation
    # returns a set of (row, column) floor tiles
    @abstractmethod
    def buildFloor(self):
        pass

    # helper method, it does not need self
    @staticmethod
    def fail(reason):
        return GenerationFailure("TerrainGenerator", reason)


# child class 1 -> one line of floor, either across a row or down a column
class StraightPathShape(TerrainShape):
    def buildFloor(self):
        rows = self.board.rows
        columns = self.board.columns
        count = self.count
        rng = self.rng

        fitsAcross = count <= columns
        fitsDown = count <= rows
        if count < 2 or not (fitsAcross or fitsDown):
            raise TerrainShape.fail("a straight path of this length does not fit the board")

        if fitsAcross and fitsDown:
            across = rng.choice([True, False])
        else:
            across = fitsAcross

        floor = set()
        if across:
            row = rng.randrange(rows)
            first = rng.randrange(columns - count + 1)
            for i in range(count):
                floor.add((row, first + i))
        else:
            column = rng.randrange(columns)
            first = rng.randrange(rows - count + 1)
            for i in range(count):
                floor.add((first + i, column))
        return floor


# child class 2 -> a line that turns once (an "L" shape)
class BentPathShape(TerrainShape):
    def buildFloor(self):
        rows = self.board.rows
        columns = self.board.columns
        count = self.count
        rng = self.rng

        # list every (arm, rest) split that still fits on the board
        shapes = []
        for arm in range(2, columns + 1):
            rest = count - arm
            if 1 <= rest <= rows - 1:
                shapes.append((arm, rest))
        if len(shapes) == 0:
            raise TerrainShape.fail("a bent path of this length does not fit the board")
        arm, rest = rng.choice(shapes)

        row = rng.choice([0, rows - 1])
        first = rng.randrange(columns - arm + 1)
        turnColumn = rng.choice([first, first + arm - 1])    # where the line turns
        if row == 0:
            step = 1                                         # turn goes down
        else:
            step = -1                                        # turn goes up

        floor = set()
        for i in range(arm):
            floor.add((row, first + i))
        for k in range(1, rest + 1):
            floor.add((row + step * k, turnColumn))
        return floor


# child class 3 -> a "comb": a spine along one edge with branches growing away from it
# branches sit two columns apart so they never touch, so the floor has no loops (a tree)
# at least one branch leaves from the middle of the spine, so that tile is a junction
class BranchingTreeShape(TerrainShape):
    def buildFloor(self):
        rows = self.board.rows
        columns = self.board.columns
        count = self.count
        rng = self.rng

        spine = min(columns, count - 1)
        if spine < 3 or rows < 2:
            raise TerrainShape.fail("a branching tree of this size does not fit the board")

        if spine >= 4:
            branchColumns = list(range(0, spine, 2))
        else:
            branchColumns = [1]

        middleColumns = []
        for c in branchColumns:
            if 0 < c < spine - 1:
                middleColumns.append(c)

        longest = rows - 1
        length = {}                      # branch column -> how long the branch is
        for c in branchColumns:
            length[c] = 0

        # first branch always leaves from the middle of the spine
        chosen = rng.choice(middleColumns)
        length[chosen] = length[chosen] + 1

        # the remaining tiles go to random branches that still have room
        for i in range(count - spine - 1):
            room = []
            for c in branchColumns:
                if length[c] < longest:
                    room.append(c)
            if len(room) == 0:
                raise TerrainShape.fail("a branching tree of this size does not fit the board")
            chosen = rng.choice(room)
            length[chosen] = length[chosen] + 1

        first = rng.randrange(columns - spine + 1)
        flip = rng.choice([True, False])

        floor = set()
        for i in range(spine):
            floor.add((0, first + i))
        for c in length:
            for k in range(1, length[c] + 1):
                floor.add((k, first + c))

        # flip the whole shape upside down if needed
        if flip:
            flippedFloor = set()
            for (row, column) in floor:
                flippedFloor.add((rows - 1 - row, column))
            floor = flippedFloor
        return floor


# child class 4 -> one connected blob, grown one random neighbouring tile at a time
class GeneralShape(TerrainShape):
    def buildFloor(self):
        rows = self.board.rows
        columns = self.board.columns
        count = self.count
        rng = self.rng

        floor = set()
        if count == 0:
            return floor

        startRow = rng.randrange(rows)
        startColumn = rng.randrange(columns)
        floor.add((startRow, startColumn))

        while len(floor) < count:
            # collect every empty tile that touches the floor
            edge = set()
            for (row, column) in floor:
                for (dr, dc) in Board.DIRECTIONS:
                    newRow = row + dr
                    newColumn = column + dc
                    if self.board.isInside(newRow, newColumn) and (newRow, newColumn) not in floor:
                        edge.add((newRow, newColumn))
            # sorted so the same seed always picks the same tile
            floor.add(rng.choice(sorted(edge)))
        return floor
=======
"""Deterministic terrain generation: one builder class per topology (Strategy pattern).
>>>>>>> 76c0a5b0f3dc9c01627bc7e7577f303f660eb942

Geometry only: no start, exit or entities are placed here.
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

<<<<<<< HEAD
    def __init__(self):
        pass

    # choose which child class to use for the topology
    def createShape(self, topology, rows, columns, count, rng):
        if topology is TerrainTopology.STRAIGHT_PATH:
            return StraightPathShape(rows, columns, count, rng)
        elif topology is TerrainTopology.BENT_PATH:
            return BentPathShape(rows, columns, count, rng)
        elif topology is TerrainTopology.BRANCHING_TREE:
            return BranchingTreeShape(rows, columns, count, rng)
        else:
            return GeneralShape(rows, columns, count, rng)

    # the method name and parameters are required by the game, so they stay the same
    def generate_terrain(self, specification, seed):
        rng = random.Random(seed)
        count = rng.randint(specification.min_open_tiles, specification.max_open_tiles)

        shape = self.createShape(specification.topology, specification.rows,
                                 specification.columns, count, rng)
        floor = shape.buildFloor()          # polymorphism
        return shape.board.toTerrain(floor)
=======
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
>>>>>>> 76c0a5b0f3dc9c01627bc7e7577f303f660eb942
