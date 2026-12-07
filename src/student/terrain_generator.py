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


class TerrainGenerator:
    """Keep state local; identical inputs must also agree across fresh instances."""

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