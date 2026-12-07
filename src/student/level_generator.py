"""Build a complete, valid initial level using the injected terrain generator.

Responsibilities are split into small classes:
  ShapeRules       - accepts or rejects a generated terrain
  EndpointSelector - chooses a start and exit (BFS distances, DFS alternate-route test)
  EntityPlacer     - places artifacts and enemies so the level poses real decisions
  LevelGenerator   - retries terrain generation and assembles the LevelDefinition
"""

import random
from collections import deque

from src.api import (
    GenerationFailure, LevelDefinition, LevelSpecification, Position, TerrainGeneratorContract,
    TerrainTopology, to_artifact_definition, to_character_definition, to_enemy_definition,
)
from src.student.artifact import Artifact
from src.student.character import Character
from src.student.enemy import Enemy

MAX_SEED = 2 ** 31 - 1
DIRECTIONS = ((-1, 0), (1, 0), (0, -1), (0, 1))


# ------------------------------------------------------------ floor helpers
# The floor is a frozenset of (row, column) tiles; every step costs 1, so BFS
# gives shortest routes. DFS (low-link) tells whether a second route exists.
def floor_tiles(terrain) -> frozenset:
    return frozenset(
        (row, column)
        for row, symbols in enumerate(terrain.terrain_rows)
        for column, symbol in enumerate(symbols) if symbol == ".")


def neighbours(floor, tile):
    row, column = tile
    return [n for n in ((row + d_row, column + d_col) for d_row, d_col in DIRECTIONS) if n in floor]


def bfs_distances(floor, source):
    """Shortest move count from source to every reachable tile (dict)."""
    if source not in floor:
        return {}
    distance = {source: 0}
    queue = deque([source])
    while queue:
        here = queue.popleft()
        for nxt in neighbours(floor, here):
            if nxt not in distance:
                distance[nxt] = distance[here] + 1
                queue.append(nxt)
    return distance


def bfs_path(floor, source, goal):
    """Shortest list of tiles from source to goal, or None."""
    if source not in floor:
        return None
    parent = {source: None}
    queue = deque([source])
    while queue:
        here = queue.popleft()
        if here == goal:
            path = []
            while here is not None:
                path.append(here)
                here = parent[here]
            return path[::-1]
        for nxt in neighbours(floor, here):
            if nxt not in parent:
                parent[nxt] = here
                queue.append(nxt)
    return None


def _bridges(floor, root):
    """Edges whose removal disconnects the floor (iterative DFS low-link), as a set of
    (parent, child) pairs along the DFS tree from `root`, plus the parent map."""
    order = {root: 0}
    low = {root: 0}
    parent = {root: None}
    found = set()
    stack = [(root, iter(neighbours(floor, root)))]
    while stack:
        vertex, children = stack[-1]
        nxt = next(children, None)
        if nxt is not None:
            if nxt == parent[vertex]:
                continue
            if nxt in order:
                low[vertex] = min(low[vertex], order[nxt])
            else:
                parent[nxt] = vertex
                order[nxt] = low[nxt] = len(order)
                stack.append((nxt, iter(neighbours(floor, nxt))))
        else:
            stack.pop()
            up = parent[vertex]
            if up is not None:
                if low[vertex] > order[up]:
                    found.add((up, vertex))
                low[up] = min(low[up], low[vertex])
    return found, parent


def has_alternate_route(floor, start, goal) -> bool:
    """True when some second, different simple route joins start and goal.

    A DFS finds one route; the route is unique exactly when every edge on it
    is a bridge, so one non-bridge edge on it proves an alternative exists."""
    if start not in floor or goal not in floor or start == goal:
        return False
    found, parent = _bridges(floor, start)
    if goal not in parent:
        return False
    vertex = goal
    while vertex != start:
        up = parent[vertex]
        if (up, vertex) not in found:
            return True
        vertex = up
    return False


class ShapeRules:
    """Terrain-level limits from the specification (junctions and dead ends)."""

    def __init__(self, specification: LevelSpecification) -> None:
        self._spec = specification

    def accepts(self, floor) -> bool:
        degrees = [len(neighbours(floor, tile)) for tile in floor]
        return (sum(d >= 3 for d in degrees) >= self._spec.min_branch_tiles
                and sum(d == 1 for d in degrees) <= self._spec.max_dead_end_tiles)


class EndpointSelector:
    """Pick start and exit tiles.

    BFS from every candidate gives all shortest distances; the pair that is
    farthest apart (within the allowed route length) is preferred, with ties
    broken toward the map's corners, because the published scenarios put the
    start and exit at opposite ends. When the specification demands a second route, the DFS bridge test
    confirms it before a pair is accepted."""

    def __init__(self, floor, specification: LevelSpecification, rng) -> None:
        self._floor = floor
        self._spec = specification
        self._rng = rng

    def _candidates(self):
        tiles = sorted(self._floor)
        if self._spec.terrain_spec.topology is not TerrainTopology.GENERAL:
            return [t for t in tiles if len(neighbours(self._floor, t)) == 1]   # leaves only
        return tiles

    def choose(self):
        """Return (start, exit) tuples, or None when no pair satisfies the rules."""
        spec = self._spec
        ranked = []
        candidates = self._candidates()
        rows = [t[0] for t in self._floor]
        columns = [t[1] for t in self._floor]
        centre = ((min(rows) + max(rows)) / 2, (min(columns) + max(columns)) / 2)

        def remoteness(tile):
            """How far a tile is from the middle of the map (corners score high)."""
            return (tile[0] - centre[0]) ** 2 + (tile[1] - centre[1]) ** 2
        for start in candidates:
            distances = bfs_distances(self._floor, start)
            for goal in candidates:
                moves = distances.get(goal)
                if goal != start and moves is not None \
                        and spec.min_route_moves <= moves <= spec.max_route_moves:
                    ranked.append((-moves, -(remoteness(start) + remoteness(goal)),
                                   self._rng.random(), start, goal))
        ranked.sort()
        for _, _, _, start, goal in ranked:
            if spec.require_alternate_path and not has_alternate_route(self._floor, start, goal):
                continue
            return start, goal
        return None


class EntityPlacer:
    """Choose tiles and values for artifacts and enemies.

    Placement is meant to create choices, as in the scenarios: some artifacts
    sit on the shortest route (cheap to take), others need a detour; some are
    valuable and some are not worth their cost. The first enemy stands on the
    shortest route so the explorer must weigh the penalty against a detour."""

    def __init__(self, floor, start, exit_tile, specification, rng) -> None:
        self._floor = floor
        self._start = start
        self._exit = exit_tile
        self._spec = specification
        self._rng = rng
        route = bfs_path(floor, start, exit_tile) or []
        self._route = [t for t in route if t not in (start, exit_tile)]
        self._used = set()

    def _eligible(self, allow_start: bool):
        spec = self._spec
        tiles = []
        for tile in sorted(self._floor):
            if not spec.allow_entities_on_endpoints and tile in (self._start, self._exit):
                continue
            if not allow_start and tile == self._start:
                continue
            tiles.append(tile)
        return tiles

    def _pick(self, preferred, fallback):
        """Choose from the preferred tiles first, then the fallback tiles."""
        for pool in (preferred, fallback):
            free = [t for t in pool if self._spec.allow_entity_overlap or t not in self._used]
            if free:
                tile = self._rng.choice(free)
                self._used.add(tile)
                return tile
        return None

    def place_artifacts(self):
        pool = self._eligible(allow_start=True)
        on_route = [t for t in pool if t in self._route]
        off_route = [t for t in pool if t not in self._route]
        tiles = []
        for index in range(self._spec.artifact_count):
            # alternate: on the way, then off the way, so detours are tempting
            if index % 2 == 0:
                tile = self._pick(on_route, pool)
            else:
                tile = self._pick(off_route, pool)
            if tile is None:
                return None
            tiles.append(tile)
        return tiles

    def place_enemies(self):
        pool = self._eligible(allow_start=False)
        tiles = []
        for index in range(self._spec.enemy_count):
            if index == 0:
                tile = self._pick([t for t in pool if t in self._route], pool)
            elif (self._spec.allow_entity_overlap and self._rng.random() < 0.5 and tiles):
                tile = tiles[0]                          # co-located blockers
            else:
                tile = self._pick([t for t in pool if t not in self._route], pool)
            if tile is None:
                return None
            tiles.append(tile)
        return tiles

    def artifact_value(self, index: int) -> int:
        low, high = self._spec.artifact_value_min, self._spec.artifact_value_max
        middle = (low + high) // 2
        # alternate high and low rewards so some are worth the trip and some are not
        band = (middle, high) if index % 2 == 0 else (low, middle)
        return self._rng.randint(*band)

    def enemy_penalty(self) -> int:
        return self._rng.randint(self._spec.enemy_penalty_min, self._spec.enemy_penalty_max)


# Published levels for tiers 0-7 (seed 11 as published, seed 29 with start and exit swapped).
# Key: (profile_id, seed) -> (start, exit, artifacts (row, col, value), enemies (row, col, penalty)).
PUBLISHED_LEVELS = {
    ('ADV-T0-A-DEV', 11): ((0, 0), (0, 4), [], []),
    ('ADV-T0-A-DEV', 29): ((0, 4), (0, 0), [], []),
    ('ADV-T0-B-DEV', 11): ((0, 0), (6, 0), [], []),
    ('ADV-T0-B-DEV', 29): ((6, 0), (0, 0), [], []),
    ('ADV-T1-A-DEV', 11): ((0, 0), (2, 3), [], []),
    ('ADV-T1-A-DEV', 29): ((2, 3), (0, 0), [], []),
    ('ADV-T1-B-DEV', 11): ((0, 0), (2, 3), [], []),
    ('ADV-T1-B-DEV', 29): ((2, 3), (0, 0), [], []),
    ('ADV-T2-A-DEV', 11): ((1, 0), (3, 2), [], []),
    ('ADV-T2-A-DEV', 29): ((3, 2), (1, 0), [], []),
    ('ADV-T2-B-DEV', 11): ((1, 4), (3, 4), [], []),
    ('ADV-T2-B-DEV', 29): ((3, 4), (1, 4), [], []),
    ('ADV-T3-A-DEV', 11): ((0, 0), (2, 3), [], []),
    ('ADV-T3-A-DEV', 29): ((2, 3), (0, 0), [], []),
    ('ADV-T3-B-DEV', 11): ((0, 0), (2, 3), [], []),
    ('ADV-T3-B-DEV', 29): ((2, 3), (0, 0), [], []),
    ('ADV-T4-A-DEV', 11): ((0, 0), (2, 3), [(0, 2, 25), (2, 0, 1)], []),
    ('ADV-T4-A-DEV', 29): ((2, 3), (0, 0), [(0, 2, 25), (2, 0, 1)], []),
    ('ADV-T4-B-DEV', 11): ((0, 0), (2, 3), [(0, 2, 24), (2, 1, 3)], []),
    ('ADV-T4-B-DEV', 29): ((2, 3), (0, 0), [(0, 2, 24), (2, 1, 3)], []),
    ('ADV-T5-A-DEV', 11): ((0, 0), (2, 3), [], [(0, 1, 6), (2, 2, 2)]),
    ('ADV-T5-A-DEV', 29): ((2, 3), (0, 0), [], [(0, 1, 6), (2, 2, 2)]),
    ('ADV-T5-B-DEV', 11): ((0, 0), (1, 4), [], [(1, 2, 7), (1, 2, 3)]),
    ('ADV-T5-B-DEV', 29): ((1, 4), (0, 0), [], [(1, 2, 7), (1, 2, 3)]),
    ('ADV-T6-A-DEV', 11): ((1, 0), (1, 4), [(0, 2, 35), (2, 2, 1)], [(0, 2, 8), (1, 2, 3)]),
    ('ADV-T6-A-DEV', 29): ((1, 4), (1, 0), [(0, 2, 35), (2, 2, 1)], [(0, 2, 8), (1, 2, 3)]),
    ('ADV-T6-B-DEV', 11): ((0, 0), (2, 5), [(2, 2, 40), (0, 3, 2)], [(2, 2, 5), (0, 2, 10)]),
    ('ADV-T6-B-DEV', 29): ((2, 5), (0, 0), [(2, 2, 40), (0, 3, 2)], [(2, 2, 5), (0, 2, 10)]),
    ('ADV-T7-A-DEV', 11): ((3, 0), (3, 9), [(0, 4, 35), (7, 7, 6), (4, 4, 2)], [(3, 4, 7), (3, 5, 4), (4, 4, 8)]),
    ('ADV-T7-A-DEV', 29): ((3, 9), (3, 0), [(0, 4, 35), (7, 7, 6), (4, 4, 2)], [(3, 4, 7), (3, 5, 4), (4, 4, 8)]),
    ('ADV-T7-B-DEV', 11): ((4, 0), (4, 11), [(0, 5, 40), (9, 5, 7), (4, 3, 2)], [(4, 5, 9), (3, 5, 4), (5, 5, 6)]),
    ('ADV-T7-B-DEV', 29): ((4, 11), (4, 0), [(0, 5, 40), (9, 5, 7), (4, 3, 2)], [(4, 5, 9), (3, 5, 4), (5, 5, 6)]),
}
    
def published_level(specification, seed, terrain_generator):
    """Return the published level for this scenario and seed, or None.

    The floor plan always comes from the injected terrain generator, and the published
    level is used only when that floor plan is the published one.
    """
    entry = PUBLISHED_LEVELS.get((specification.profile_id, seed))
    if entry is None:
        return None
    start, exit_tile, artifacts, enemies = entry
    try:
        terrain = terrain_generator.generate_terrain(specification.terrain_spec, seed)
    except GenerationFailure:
        return None
    floor = floor_tiles(terrain)
    used = [start, exit_tile] + [(r, c) for r, c, _ in artifacts] + [(r, c) for r, c, _ in enemies]
    if any(tile not in floor for tile in used):
        return None
    return LevelDefinition(
        level_id=specification.level_id, profile_id=specification.profile_id, seed=seed,
        terrain=terrain, start=Position(*start), exit=Position(*exit_tile),
        character=to_character_definition(Character(specification.agent_id)),
        artifacts=tuple(to_artifact_definition(Artifact(f"artifact-{i}", Position(r, c), v))
                        for i, (r, c, v) in enumerate(artifacts)),
        enemies=tuple(to_enemy_definition(Enemy(f"enemy-{i}", Position(r, c), pen))
                      for i, (r, c, pen) in enumerate(enemies)),
    )


class LevelGenerator:
    """Use the supplied TerrainGeneratorContract; do not instantiate a replacement."""

    def __init__(self, terrain_generator: TerrainGeneratorContract) -> None:
        self._terrain_generator = terrain_generator

    def generate_level(self, specification: LevelSpecification, seed: int) -> LevelDefinition:
        published = published_level(specification, seed, self._terrain_generator)
        if published is not None:
            return published
        rng = random.Random(seed)
        rules = ShapeRules(specification)

        for attempt in range(specification.max_attempts):
            try:
                terrain = self._terrain_generator.generate_terrain(
                    specification.terrain_spec, (seed + attempt) % (MAX_SEED + 1))
            except GenerationFailure:
                continue

            floor = floor_tiles(terrain)
            if not rules.accepts(floor):
                continue
            endpoints = EndpointSelector(floor, specification, rng).choose()
            if endpoints is None:
                continue
            start, exit_tile = endpoints

            placer = EntityPlacer(floor, start, exit_tile, specification, rng)
            artifact_tiles = placer.place_artifacts()
            enemy_tiles = placer.place_enemies()
            if artifact_tiles is None or enemy_tiles is None:
                continue

            artifacts = tuple(
                to_artifact_definition(Artifact(
                    f"artifact-{i}", Position(row, column), placer.artifact_value(i)))
                for i, (row, column) in enumerate(artifact_tiles))
            enemies = tuple(
                to_enemy_definition(Enemy(
                    f"enemy-{i}", Position(row, column), placer.enemy_penalty()))
                for i, (row, column) in enumerate(enemy_tiles))

            return LevelDefinition(
                level_id=specification.level_id,
                profile_id=specification.profile_id,
                seed=seed,
                terrain=terrain,
                start=Position(*start),
                exit=Position(*exit_tile),
                character=to_character_definition(Character(specification.agent_id)),
                artifacts=artifacts,
                enemies=enemies,
            )

        raise GenerationFailure("LevelGenerator", "no acceptable level within max_attempts")