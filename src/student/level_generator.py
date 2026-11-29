"""Build a canonical level using the injected terrain generator.

OOP used in this file:
    - Abstraction : EntityPlacer is an abstract class, makeDefinition() has no body in it
    - Inheritance : ArtifactPlacer and EnemyPlacer are child classes of EntityPlacer
    - Composition : LevelGenerator "has-a" terrain generator, and it builds a
                    FloorGraph and two placers while it makes a level
    - Polymorphism: LevelGenerator loops over its placers and calls the same
                    methods on each one

DSA used in this file (from our lectures):
    - Graph as an adjacency list      (Topic 7)  -> FloorGraph.neighbors
    - Breadth-first search with queue (Topic 7)  -> FloorGraph.bfs
    - Path from the parent chain      (Topic 7)  -> FloorGraph.reconstructPath
    - Depth-first search with stack   (Topic 7)  -> FloorGraph.getComponents
    - Sets for fast "is it there?"    (Topic 7)  -> seen, floor, usedTiles
"""

import random
from abc import ABC, abstractmethod
from collections import deque

from src.api import (
    GenerationFailure, LevelDefinition, Position, TerrainTopology,
    to_artifact_definition, to_character_definition, to_enemy_definition,
)
from src.student.artifact import Artifact
from src.student.character import Character
from src.student.enemy import Enemy


# FloorGraph -> the floor tiles of the terrain seen as a graph
# every floor tile is a vertex, two tiles that touch are connected by an edge
class FloorGraph:
    # class attribute -> shared by all graphs (up, down, left, right)
    DIRECTIONS = ((-1, 0), (1, 0), (0, -1), (0, 1))

    def __init__(self, floorTiles):
        self.floor = floorTiles                 # set of (row, column)
        # adjacency list -> tile : list of the floor tiles next to it
        self.neighbors = {}
        for (row, column) in floorTiles:
            self.neighbors[(row, column)] = self.findNeighbors(row, column)

    # alternative constructor -> make the graph straight from a Terrain object
    @classmethod
    def fromTerrain(cls, terrain):
        floorTiles = set()
        for row in range(len(terrain.terrain_rows)):
            symbols = terrain.terrain_rows[row]
            for column in range(len(symbols)):
                if symbols[column] == ".":
                    floorTiles.add((row, column))
        return cls(floorTiles)

    # helper methods
    def findNeighbors(self, row, column):
        result = []
        for (dr, dc) in FloorGraph.DIRECTIONS:
            tile = (row + dr, column + dc)
            if tile in self.floor:
                result.append(tile)
        return result

    # an edge is blocked when it is the same two tiles in any order
    @staticmethod
    def isBlockedEdge(tileA, tileB, blockedEdge):
        if blockedEdge is None:
            return False
        return (tileA, tileB) == blockedEdge or (tileB, tileA) == blockedEdge

    # follow the parents back to the start, then reverse
    # returns [] if the target was never reached
    @staticmethod
    def reconstructPath(parent, target):
        if target not in parent:
            return []
        path = []
        current = target
        while current is not None:
            path.append(current)
            current = parent[current]
        path.reverse()
        return path

    def getNeighbors(self, tile):
        return self.neighbors[tile]

    # Breadth-first search (queue)
    # a tile is marked as seen when it is added to the queue, so it is queued only once
    # blockedEdge (optional) is one edge, a pair of tiles, that we pretend is closed
    def bfs(self, start, blockedEdge=None):
        if start not in self.floor:
            raise KeyError(start)
        queue = deque([start])
        seen = {start}
        order = []
        parent = {start: None}
        distance = {start: 0}
        while queue:
            current = queue.popleft()
            order.append(current)
            for neighbor in self.neighbors[current]:
                if neighbor in seen or FloorGraph.isBlockedEdge(current, neighbor, blockedEdge):
                    continue
                seen.add(neighbor)
                parent[neighbor] = current
                distance[neighbor] = distance[current] + 1
                queue.append(neighbor)
        return order, parent, distance

    # shortest path (fewest moves) from start to goal as a list of tiles, or None
    def findPath(self, start, goal, blockedEdge=None):
        if start not in self.floor or goal not in self.floor:
            return None
        order, parent, distance = self.bfs(start, blockedEdge)
        path = FloorGraph.reconstructPath(parent, goal)
        if len(path) == 0:
            return None
        return path

    # True if closing any single edge of the path still leaves a route
    def hasAlternatePath(self, path):
        start = path[0]
        goal = path[-1]
        for i in range(len(path) - 1):
            edge = (path[i], path[i + 1])
            if self.findPath(start, goal, edge) is not None:
                return True
        return False

    # Depth-first search (stack), restarted for every group of tiles
    # returns a list of groups, each group is a list of tiles that can reach each other
    def getComponents(self):
        seen = set()
        groups = []
        for start in sorted(self.floor):
            if start in seen:
                continue
            seen.add(start)
            stack = [start]
            group = []
            while stack:
                current = stack.pop()
                group.append(current)
                for neighbor in reversed(self.neighbors[current]):
                    if neighbor not in seen:
                        seen.add(neighbor)
                        stack.append(neighbor)
            groups.append(group)
        return groups

    # True when all floor tiles are one piece (or there is no floor)
    def isConnected(self):
        return len(self.getComponents()) <= 1

    # tiles with 3 or more floor neighbours
    def countJunctions(self):
        count = 0
        for tile in self.floor:
            if len(self.neighbors[tile]) >= 3:
                count = count + 1
        return count

    # tiles with exactly 1 floor neighbour
    def countDeadEnds(self):
        count = 0
        for tile in self.floor:
            if len(self.neighbors[tile]) == 1:
                count = count + 1
        return count


# abstract parent class -> the things we place on the floor (artifacts and enemies)
class EntityPlacer(ABC):
    def __init__(self, count, minAmount, maxAmount):
        super().__init__()
        self.count = count              # how many to place
        self.minAmount = minAmount      # smallest value (artifact) or penalty (enemy)
        self.maxAmount = maxAmount      # biggest value (artifact) or penalty (enemy)
        self.tiles = []                 # the tiles that were picked

    # purpose is for the child classes to provide an implementation
    @abstractmethod
    def makeDefinition(self, index, position, amount):
        pass

    # tiles where this kind of entity may be placed
    # allTiles is the sorted list of floor tiles
    def getAllowedTiles(self, allTiles, start, exitTile, allowOnEndpoints):
        allowed = []
        for tile in allTiles:
            if allowOnEndpoints or (tile != start and tile != exitTile):
                allowed.append(tile)
        return allowed

    # pick a random tile for every entity, returns False if there is no room
    def pickTiles(self, allowedTiles, usedTiles, allowOverlap, rng):
        self.tiles = []
        for i in range(self.count):
            if allowOverlap:
                free = allowedTiles
            else:
                free = []
                for tile in allowedTiles:
                    if tile not in usedTiles:
                        free.append(tile)
            if len(free) == 0:
                return False
            tile = rng.choice(free)
            self.tiles.append(tile)
            usedTiles.add(tile)
        return True

    # make the definition objects for the picked tiles
    def createDefinitions(self, rng):
        definitions = []
        for i in range(len(self.tiles)):
            row = self.tiles[i][0]
            column = self.tiles[i][1]
            amount = rng.randint(self.minAmount, self.maxAmount)
            definitions.append(self.makeDefinition(i, Position(row, column), amount))
        return tuple(definitions)


# child class 1 -> artifacts
class ArtifactPlacer(EntityPlacer):
    def __init__(self, specification):
        super().__init__(specification.artifact_count,
                         specification.artifact_value_min,
                         specification.artifact_value_max)

    def makeDefinition(self, index, position, amount):
        artifact = Artifact(f"artifact-{index}", position, amount)
        return to_artifact_definition(artifact)


# child class 2 -> enemies
class EnemyPlacer(EntityPlacer):
    def __init__(self, specification):
        super().__init__(specification.enemy_count,
                         specification.enemy_penalty_min,
                         specification.enemy_penalty_max)

    # method overriding -> same as the parent, but an enemy can never be on the start tile
    def getAllowedTiles(self, allTiles, start, exitTile, allowOnEndpoints):
        allowed = super().getAllowedTiles(allTiles, start, exitTile, allowOnEndpoints)
        withoutStart = []
        for tile in allowed:
            if tile != start:
                withoutStart.append(tile)
        return withoutStart

    def makeDefinition(self, index, position, amount):
        enemy = Enemy(f"enemy-{index}", position, amount)
        return to_enemy_definition(enemy)


class LevelGenerator:
    """Use the supplied TerrainGeneratorContract; do not instantiate a replacement."""

    # class attribute
    MAX_SEED = 2 ** 31 - 1

    def __init__(self, terrain_generator):
        # composition -> a LevelGenerator "has-a" terrain generator
        self._terrain_generator = terrain_generator

    # all floor tiles must be one piece, with enough junctions and not too many dead ends
    def shapeIsAllowed(self, graph, specification):
        if not graph.isConnected():
            return False
        junctions = graph.countJunctions()
        deadEnds = graph.countDeadEnds()
        return junctions >= specification.min_branch_tiles and deadEnds <= specification.max_dead_end_tiles

    # choose the start tile and the exit tile, returns None if no pair is good enough
    def chooseEndpoints(self, graph, specification, rng):
        candidates = sorted(graph.floor)
        if specification.terrain_spec.topology is not TerrainTopology.GENERAL:
            # for path and tree terrain the endpoints must be dead ends
            deadEnds = []
            for tile in candidates:
                if len(graph.getNeighbors(tile)) == 1:
                    deadEnds.append(tile)
            candidates = deadEnds

        pairs = []
        for a in candidates:
            for b in candidates:
                if a != b:
                    pairs.append((a, b))
        rng.shuffle(pairs)

        for (start, exitTile) in pairs:
            path = graph.findPath(start, exitTile)
            if path is None:
                continue
            moves = len(path) - 1
            if not specification.min_route_moves <= moves <= specification.max_route_moves:
                continue
            if specification.require_alternate_path and not graph.hasAlternatePath(path):
                continue
            return start, exitTile
        return None

    # let every placer pick its tiles, returns False if one of them has no room
    def placeEntities(self, placers, graph, start, exitTile, specification, rng):
        allTiles = sorted(graph.floor)
        usedTiles = set()
        allPlaced = True
        for placer in placers:          # polymorphism
            allowed = placer.getAllowedTiles(allTiles, start, exitTile,
                                             specification.allow_entities_on_endpoints)
            if not placer.pickTiles(allowed, usedTiles, specification.allow_entity_overlap, rng):
                allPlaced = False
        return allPlaced

    # the method name and parameters are required by the game, so they stay the same
    def generate_level(self, specification, seed):
        rng = random.Random(seed)

        for attempt in range(specification.max_attempts):
            try:
                terrain = self._terrain_generator.generate_terrain(
                    specification.terrain_spec, (seed + attempt) % (LevelGenerator.MAX_SEED + 1))
            except GenerationFailure:
                continue

            graph = FloorGraph.fromTerrain(terrain)        # composition
            if not self.shapeIsAllowed(graph, specification):
                continue

            endpoints = self.chooseEndpoints(graph, specification, rng)
            if endpoints is None:
                continue
            start = endpoints[0]
            exitTile = endpoints[1]

            artifactPlacer = ArtifactPlacer(specification)
            enemyPlacer = EnemyPlacer(specification)
            placers = [artifactPlacer, enemyPlacer]
            if not self.placeEntities(placers, graph, start, exitTile, specification, rng):
                continue

            # artifacts first, then enemies (the order matters for the random numbers)
            artifacts = artifactPlacer.createDefinitions(rng)
            enemies = enemyPlacer.createDefinitions(rng)

            return LevelDefinition(
                level_id=specification.level_id,
                profile_id=specification.profile_id,
                seed=seed,
                terrain=terrain,
                start=Position(start[0], start[1]),
                exit=Position(exitTile[0], exitTile[1]),
                character=to_character_definition(Character(specification.agent_id)),
                artifacts=artifacts,
                enemies=enemies,
            )

        raise GenerationFailure("LevelGenerator", "no acceptable level within max_attempts")
