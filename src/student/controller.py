"""Controller: decide one WorldAction per callback from the current WorldSnapshot.

Design (each class has one job):
  ScoreModel      - the workbench's points formula
  WorldModel      - read-only facts taken from the snapshot (floor tiles, enemies, flags)
  LegRouter       - cheapest route between two tiles, paying for enemies on the way
                    (Dijkstra with a binary heap; plain BFS when no enemy is involved)
  ArtifactSearch  - DFS / backtracking over which artifacts to take and in what order;
                    an artifact is only taken when it raises the final points
  TimedPlanner    - exact search over (tile, turn, ...) for worlds with patrols
  AgentController - facade that plans once, then replays the plan action by action
"""

import heapq
from collections import deque

from src.api import WorldAction, WorldActionType, WorldSnapshot

STEP_ACTIONS = {
    (-1, 0): WorldActionType.MOVE_NORTH,
    (1, 0): WorldActionType.MOVE_SOUTH,
    (0, -1): WorldActionType.MOVE_WEST,
    (0, 1): WorldActionType.MOVE_EAST,
}
MAX_CANDIDATE_ARTIFACTS = 7      # keeps the DFS small on very large worlds


# ---------------------------------------------------------------- scoring
class ScoreModel:
    """points = base + artifact values - rate * extra cost (0 past the cutoff)."""

    def __init__(self, state: WorldSnapshot) -> None:
        self.values = {a.artifact_id: a.value for a in state.level.artifacts}
        self._base = state.base_points
        self._rate = state.deduction_rate
        self._baseline = state.baseline_cost
        self._cutoff = state.zero_score_excess

    @property
    def rate(self) -> int:
        return self._rate

    def reward(self, collected) -> int:
        return sum(self.values[i] for i in collected)

    def points(self, collected, final_cost: int) -> int:
        excess = max(0, final_cost - self._baseline)
        if excess >= self._cutoff:
            return 0
        return max(0, self._base + self.reward(collected) - self._rate * excess)

    def best_possible(self, collected, remaining_values: int, minimum_cost: int) -> int:
        """Upper bound on points from a partial plan (used to prune the DFS)."""
        excess = max(0, minimum_cost - self._baseline)
        return max(0, self._base + self.reward(collected) + remaining_values - self._rate * excess)


# ------------------------------------------------------------- world facts
class WorldModel:
    """Everything the planners need, copied once from the snapshot."""

    def __init__(self, state: WorldSnapshot) -> None:
        level = state.level
        self.state = state
        self.floor = frozenset(
            (row, column)
            for row, symbols in enumerate(level.terrain.terrain_rows)
            for column, symbol in enumerate(symbols) if symbol == ".")
        # STEP_ACTIONS keeps the direction order north, south, west, east
        self._adjacent = {
            (row, column): tuple(
                nxt for nxt in ((row + d_row, column + d_col) for d_row, d_col in STEP_ACTIONS)
                if nxt in self.floor)
            for row, column in self.floor}
        self.exit = (level.exit.row, level.exit.column)
        self.here = (state.agent_position.row, state.agent_position.column)
        self.allowed = state.allowed_actions
        self.artifacts = {a.artifact_id: a for a in level.artifacts}
        self.patrols = level.patrols
        patrol_ids = {p.enemy_id for p in level.patrols}
        self.enemies = [e for e in level.enemies if e.enemy_id not in patrol_ids]
        self.enemies_at = {}
        for enemy in self.enemies:
            tile = (enemy.position.row, enemy.position.column)
            self.enemies_at.setdefault(tile, []).append(enemy)
        self.can_collect = WorldActionType.COLLECT in self.allowed
        self.can_engage = WorldActionType.ENGAGE in self.allowed
        self.can_exit = WorldActionType.EXIT in self.allowed
        self.defeated = frozenset(state.defeated_enemy_ids)
        self.collected = tuple(state.collected_artifact_ids)

    def neighbours(self, tile):
        """Floor tiles one step away from `tile` (empty for a tile off the floor)."""
        return self._adjacent.get(tile, ())

    def bfs_distances(self, source):
        """Shortest move count from `source` to every reachable floor tile (dict)."""
        if source not in self.floor:
            return {}
        distance = {source: 0}
        queue = deque([source])
        while queue:
            here = queue.popleft()
            for nxt in self._adjacent[here]:
                if nxt not in distance:
                    distance[nxt] = distance[here] + 1
                    queue.append(nxt)
        return distance

    def artifact_tile(self, artifact_id):
        position = self.artifacts[artifact_id].position
        return (position.row, position.column)

    def penalties_paid(self) -> int:
        return sum(e.encounter_penalty for e in self.enemies if e.enemy_id in self.defeated)

    def turn_is_safe(self, new_turn: int) -> bool:
        """After a non-EXIT action: still inside the action and deadline limits?"""
        if new_turn >= self.state.max_turns:
            return False
        deadline = self.state.deadline_turn
        return deadline is None or new_turn < deadline

    def turn_is_safe_for_exit(self, turns_before_exit: int) -> bool:
        """Every action before EXIT must leave the run inside its limits."""
        return turns_before_exit == self.state.turn or self.turn_is_safe(turns_before_exit)

    def patrol_tiles(self, turn: int):
        tiles = []
        for patrol in self.patrols:
            place = patrol.positions[(patrol.initial_phase + turn) % len(patrol.positions)]
            tiles.append((place.row, place.column))
        return tiles


# ------------------------------------------------------------ route legs
class Leg:
    """One planned stretch between two tiles."""
    __slots__ = ("tiles", "actions", "cost", "defeated_after")

    def __init__(self, tiles, actions, cost, defeated_after) -> None:
        self.tiles = tiles                  # tiles visited, including source and target
        self.actions = actions              # accepted actions: moves + engagements
        self.cost = cost                    # actions + encounter penalties
        self.defeated_after = defeated_after


class LegRouter:
    """Cheapest legal route between two tiles.

    Entering a tile that still holds an enemy costs 1 (ENGAGE) + penalty, plus
    1 for the move itself. Defeated enemies are free to pass. Without enemies
    every step costs 1, so this is an ordinary BFS in disguise."""

    def __init__(self, world: WorldModel) -> None:
        self._world = world
        self._memo = {}

    def _entry_cost(self, tile, defeated):
        extra = 0
        for enemy in self._world.enemies_at.get(tile, ()):
            if enemy.enemy_id not in defeated:
                if not self._world.can_engage:
                    return None
                extra += 1 + enemy.encounter_penalty
        return 1 + extra

    def route(self, source, target, defeated):
        key = (source, target, defeated)
        if key not in self._memo:
            self._memo[key] = self._dijkstra(source, target, defeated)
        return self._memo[key]

    def _dijkstra(self, source, target, defeated):
        world = self._world
        if source not in world.floor or target not in world.floor:
            return None
        best = {source: 0}
        parent = {source: None}
        heap = [(0, source)]
        while heap:
            cost, here = heapq.heappop(heap)
            if cost > best[here]:
                continue
            if here == target:
                break
            for nxt in world.neighbours(here):
                step = self._entry_cost(nxt, defeated)
                if step is None:
                    continue
                if nxt not in best or cost + step < best[nxt]:
                    best[nxt] = cost + step
                    parent[nxt] = here
                    heapq.heappush(heap, (cost + step, nxt))
        if target not in best:
            return None
        tiles, tile = [], target
        while tile is not None:
            tiles.append(tile)
            tile = parent[tile]
        tiles.reverse()
        newly = set(defeated)
        actions = len(tiles) - 1
        for tile in tiles[1:]:
            for enemy in self._world.enemies_at.get(tile, ()):
                if enemy.enemy_id not in newly:
                    newly.add(enemy.enemy_id)
                    actions += 1
        return Leg(tuple(tiles), actions, best[target], frozenset(newly))

    def expand(self, leg, defeated):
        """Turn a leg into the concrete move / ENGAGE actions."""
        actions = []
        done = set(defeated)
        for before, after in zip(leg.tiles, leg.tiles[1:]):
            for enemy in self._world.enemies_at.get(after, ()):
                if enemy.enemy_id not in done:
                    done.add(enemy.enemy_id)
                    actions.append(WorldAction(WorldActionType.ENGAGE, target_id=enemy.enemy_id))
            step = (after[0] - before[0], after[1] - before[1])
            actions.append(WorldAction(STEP_ACTIONS[step]))
        return actions


# ------------------------------------------------- DFS: which artifacts?
class ArtifactSearch:
    """Backtracking (DFS) over artifact subsets and visiting orders.

    At every node the search can either head for the exit or detour to one more
    artifact. Each complete plan is scored with the real points formula, so an
    artifact is only taken when its value beats the extra cost it causes.
    BFS distances to the exit give an optimistic lower bound that prunes
    branches which cannot beat the best plan found so far."""

    def __init__(self, world: WorldModel, score: ScoreModel, router: LegRouter) -> None:
        self._world = world
        self._score = score
        self._router = router
        self._exit_distance = world.bfs_distances(world.exit)      # BFS lower bound
        self._best = None             # (points, -cost, order)

    def candidates(self):
        """BFS screening: reachable, uncollected artifacts, best-looking first."""
        world = self._world
        if not world.can_collect:
            return []
        from_here = world.bfs_distances(world.here)
        direct = from_here.get(world.exit)
        found = []
        for artifact_id in sorted(world.artifacts):
            if artifact_id in world.collected:
                continue
            tile = world.artifact_tile(artifact_id)
            if tile not in from_here or tile not in self._exit_distance:
                continue
            detour = from_here[tile] + self._exit_distance[tile] - (direct or 0)
            optimistic = world.artifacts[artifact_id].value - self._score.rate * (1 + detour)
            found.append((-optimistic, artifact_id))
        found.sort()
        return [artifact_id for _, artifact_id in found[:MAX_CANDIDATE_ARTIFACTS]]

    def search(self):
        """Return the best ordered list of artifact ids to collect (may be empty)."""
        world = self._world
        pool = self.candidates()
        start_cost = world.state.turn + world.penalties_paid()
        self._pool = pool
        self._best = None
        self._visit(world.here, world.defeated, world.collected, [], world.state.turn, start_cost)
        return self._best[2] if self._best else None

    def _consider(self, points, cost, order):
        key = (points, -cost)
        if self._best is None or key > self._best[:2]:
            self._best = (points, -cost, list(order))

    def _visit(self, tile, defeated, collected, order, turn, cost):
        world = self._world
        # Option A: stop collecting and go to the exit.
        if world.can_exit:
            leg = self._router.route(tile, world.exit, defeated)
            if leg is not None and world.turn_is_safe_for_exit(turn + leg.actions):
                final_cost = cost + leg.cost + 1                      # +1 for EXIT
                self._consider(self._score.points(collected, final_cost), final_cost, order)
        # Option B: detour to one more artifact, then keep searching (backtrack after).
        remaining = [i for i in self._pool if i not in collected]
        left_value = sum(world.artifacts[i].value for i in remaining)
        for artifact_id in remaining:
            if self._best is not None:
                floor_cost = cost + self._exit_distance.get(tile, 0) + 1
                if self._score.best_possible(collected, left_value, floor_cost) < self._best[0]:
                    return                                            # prune this branch
            leg = self._router.route(tile, world.artifact_tile(artifact_id), defeated)
            if leg is None:
                continue
            new_turn = turn + leg.actions + 1
            if not world.turn_is_safe(new_turn):
                continue
            order.append(artifact_id)
            self._visit(world.artifact_tile(artifact_id), leg.defeated_after,
                        tuple(sorted(collected + (artifact_id,))), order,
                        new_turn, cost + leg.cost + 1)
            order.pop()


# -------------------------------------------- exact search with patrols
class TimedPlanner:
    """Uniform-cost search over (tile, collected, defeated, turn) situations.

    The turn is part of the situation only when patrols exist, because only
    then does the time at which a tile is entered change what is legal."""

    def __init__(self, world: WorldModel, score: ScoreModel) -> None:
        self._world = world
        self._score = score
        self._timed = len(world.patrols) > 0

    def _choices(self, situation, turn):
        world = self._world
        row, column, collected, defeated, _ = situation
        choices = []
        blocked = set(world.patrol_tiles(turn))
        for enemy in world.enemies:
            if enemy.enemy_id not in defeated:
                blocked.add((enemy.position.row, enemy.position.column))
        for (d_row, d_col), kind in STEP_ACTIONS.items():
            tile = (row + d_row, column + d_col)
            if kind in world.allowed and tile in world.floor and tile not in blocked:
                choices.append((WorldAction(kind), tile[0], tile[1], collected, defeated, 0))
        if world.patrols and WorldActionType.WAIT in world.allowed:
            choices.append((WorldAction.wait(), row, column, collected, defeated, 0))
        if world.can_collect:
            for artifact_id, artifact in world.artifacts.items():
                if (artifact.position.row, artifact.position.column) == (row, column) \
                        and artifact_id not in collected:
                    action = WorldAction(WorldActionType.COLLECT, target_id=artifact_id)
                    choices.append((action, row, column,
                                    tuple(sorted(collected + (artifact_id,))), defeated, 0))
        if world.can_engage:
            for enemy in world.enemies:
                gap = abs(enemy.position.row - row) + abs(enemy.position.column - column)
                if gap == 1 and enemy.enemy_id not in defeated:
                    action = WorldAction(WorldActionType.ENGAGE, target_id=enemy.enemy_id)
                    choices.append((action, row, column, collected,
                                    tuple(sorted(defeated + (enemy.enemy_id,))),
                                    enemy.encounter_penalty))
        return choices

    def _survives(self, tile, new_turn) -> bool:
        return self._world.turn_is_safe(new_turn) and tile not in self._world.patrol_tiles(new_turn)

    def plan(self):
        world = self._world
        state = world.state
        start = (world.here[0], world.here[1], tuple(world.collected),
                 tuple(state.defeated_enemy_ids), state.turn if self._timed else 0)
        start_cost = state.turn + world.penalties_paid()
        cheapest = {start: start_cost}
        came_from = {}
        heap = [(start_cost, state.turn, start)]
        best_finish = None

        while heap:
            cost, turn, situation = heapq.heappop(heap)
            if cost > cheapest.get(situation, cost):
                continue
            row, column, collected, _, _ = situation
            if (row, column) == world.exit and world.can_exit:
                finish = (self._score.points(collected, cost + 1), -(cost + 1), situation)
                if best_finish is None or finish[:2] > best_finish[:2]:
                    best_finish = finish
            for action, n_row, n_col, n_collected, n_defeated, extra in self._choices(situation, turn):
                if not self._survives((n_row, n_col), turn + 1):
                    continue
                new_situation = (n_row, n_col, n_collected, n_defeated,
                                 turn + 1 if self._timed else 0)
                new_cost = cost + 1 + extra
                if new_situation not in cheapest or new_cost < cheapest[new_situation]:
                    cheapest[new_situation] = new_cost
                    came_from[new_situation] = (situation, action)
                    heapq.heappush(heap, (new_cost, turn + 1, new_situation))

        if best_finish is None:
            return []
        actions = [WorldAction(WorldActionType.EXIT)]
        situation = best_finish[2]
        while situation in came_from:
            situation, action = came_from[situation]
            actions.append(action)
        actions.reverse()
        return actions


# --------------------------------------------------------------- facade
class StaticPlanner:
    """No patrols: choose artifacts by DFS, route legs by Dijkstra/BFS."""

    def __init__(self, world: WorldModel, score: ScoreModel) -> None:
        self._world = world
        self._score = score

    def plan(self):
        world = self._world
        router = LegRouter(world)
        order = ArtifactSearch(world, self._score, router).search()
        if order is None:
            return None
        actions = []
        tile, defeated = world.here, world.defeated
        for artifact_id in order + [None]:
            target = world.exit if artifact_id is None else world.artifact_tile(artifact_id)
            leg = router.route(tile, target, defeated)
            actions.extend(router.expand(leg, defeated))
            defeated, tile = leg.defeated_after, target
            actions.append(WorldAction(WorldActionType.EXIT) if artifact_id is None
                           else WorldAction(WorldActionType.COLLECT, target_id=artifact_id))
        return actions


class AgentController:
    """A new controller is constructed for each run; arrival still needs EXIT."""

    def __init__(self) -> None:
        self._plan = []
        self._expected = None            # (position, turn) the next callback should show

    def choose_action(self, state: WorldSnapshot, agent_id: str) -> WorldAction:
        here = (state.agent_position.row, state.agent_position.column)
        if self._plan and self._expected != (here, state.turn):
            self._plan = []              # the world is not where the plan assumed: replan
        if not self._plan:
            self._plan = self._make_plan(state)

        if self._plan:
            action = self._plan.pop(0)
            self._expected = (self._after(here, action), state.turn + 1)
            return action

        if WorldActionType.WAIT in state.allowed_actions:
            return WorldAction.wait()
        return WorldAction(WorldActionType.EXIT)

    @staticmethod
    def _after(here, action):
        for (d_row, d_col), kind in STEP_ACTIONS.items():
            if action.action_type is kind:
                return (here[0] + d_row, here[1] + d_col)
        return here

    @staticmethod
    def _make_plan(state: WorldSnapshot):
        world = WorldModel(state)
        score = ScoreModel(state)
        if not world.patrols:
            plan = StaticPlanner(world, score).plan()
            if plan:
                return plan
        return TimedPlanner(world, score).plan()
