from src.api import Position, WorldAction, WorldActionType, WorldSnapshot
from collections import deque

DIRECTIONS = ((-1, 0), (1, 0), (0, -1), (0, 1))

MOVES = {
    WorldActionType.MOVE_NORTH: (-1, 0),
    WorldActionType.MOVE_SOUTH: (1, 0),
    WorldActionType.MOVE_WEST: (0, -1),
    WorldActionType.MOVE_EAST: (0, 1),
}


class AgentController:
    """A new controller is constructed for each run; arrival still needs EXIT."""

    def __init__(self) -> None:
        self._actions = []        

    def choose_action(self, state: WorldSnapshot, agent_id: str) -> WorldAction:
        if not self._actions:
            self._actions = find_best_actions(state)

        if self._actions:
            return self._actions.pop(0)
        
        if WorldActionType.WAIT in state.allowed_actions:
            return WorldAction.wait()
        return WorldAction(WorldActionType.EXIT)


def patrol_tiles(level, turn):
    """The tiles patrol enemies stand on at this turn."""
    tiles = []
    for patrol in level.patrols:
        place = patrol.positions[(patrol.initial_phase + turn) % patrol.period]
        tiles.append((place.row, place.column))
    return tiles


def legal_choices(state, enemies, situation, turn):
    """Every legal action from a situation at a given turn.

    Each choice is (action, new_row, new_column, new_collected, new_defeated, extra_cost).
    """
    row, column, collected, defeated, _ = situation
    level = state.level
    allowed = state.allowed_actions
    choices = []

   
    blocked = patrol_tiles(level, turn)
    for enemy in enemies:
        if enemy.enemy_id not in defeated:
            blocked.append((enemy.position.row, enemy.position.column))

    
    for kind, (d_row, d_col) in MOVES.items():
        tile = (row + d_row, column + d_col)
        if kind in allowed and state.is_traversable(Position(*tile)) and tile not in blocked:
            choices.append((WorldAction(kind), tile[0], tile[1], collected, defeated, 0))

    
    if level.patrols and WorldActionType.WAIT in allowed:
        choices.append((WorldAction.wait(), row, column, collected, defeated, 0))


    if WorldActionType.COLLECT in allowed:
        for artifact in level.artifacts:
            here = (artifact.position.row, artifact.position.column) == (row, column)
            if here and artifact.artifact_id not in collected:
                action = WorldAction(WorldActionType.COLLECT, target_id=artifact.artifact_id)
                new_collected = tuple(sorted(collected + (artifact.artifact_id,)))
                choices.append((action, row, column, new_collected, defeated, 0))

   
    if WorldActionType.ENGAGE in allowed:
        for enemy in enemies:
            distance = abs(enemy.position.row - row) + abs(enemy.position.column - column)
            if distance == 1 and enemy.enemy_id not in defeated:
                action = WorldAction(WorldActionType.ENGAGE, target_id=enemy.enemy_id)
                new_defeated = tuple(sorted(defeated + (enemy.enemy_id,)))
                choices.append((action, row, column, collected, new_defeated, enemy.encounter_penalty))

    return choices


def is_safe(state, tile, new_turn):
    """After a non-EXIT action: is the run still alive and inside its limits?"""
    if new_turn >= state.max_turns:
        return False                                 
    if state.deadline_turn is not None and new_turn >= state.deadline_turn:
        return False                                 
    return tile not in patrol_tiles(state.level, new_turn)   


def points(state, collected, final_cost):
    """The workbench's points: base + artifact values - rate * extra cost."""
    reward = sum(a.value for a in state.level.artifacts if a.artifact_id in collected)
    excess = max(0, final_cost - state.baseline_cost)
    if excess >= state.zero_score_excess:
        return 0
    return max(0, state.base_points + reward - state.deduction_rate * excess)


def find_best_actions(state):
    """Return the list of actions of the best route (empty if there is none)."""
    level = state.level
    exit_tile = (level.exit.row, level.exit.column)

    # Fast path: no artifacts, enemies or patrols -> plain BFS minimum-move route.
    if not level.artifacts and not level.enemies and not level.patrols:
        return _bfs_actions(state, exit_tile)

    patrol_ids = [patrol.enemy_id for patrol in level.patrols]
    enemies = [e for e in level.enemies if e.enemy_id not in patrol_ids]

   
    paid = sum(e.encounter_penalty for e in enemies if e.enemy_id in state.defeated_enemy_ids)
    
 
    has_patrols = len(level.patrols) > 0
    start = (state.agent_position.row, state.agent_position.column,
             state.collected_artifact_ids, state.defeated_enemy_ids,
             state.turn if has_patrols else 0)
    start_cost = state.turn + paid

    cheapest = {start: start_cost}      
    came_from = {}                      
    to_explore = [(start_cost, state.turn, start)] 
    best_finish = None                  

    while to_explore:
        item = min(to_explore)         
        to_explore.remove(item)
        cost, turn, situation = item
        row, column, collected, defeated, _ = situation

        if (row, column) == exit_tile and WorldActionType.EXIT in state.allowed_actions:
            finish = (points(state, collected, cost + 1), -(cost + 1), situation)
            if best_finish is None or finish[:2] > best_finish[:2]:
                best_finish = finish

        for action, new_row, new_col, new_collected, new_defeated, extra in \
                legal_choices(state, enemies, situation, turn):
            if not is_safe(state, (new_row, new_col), turn + 1):
                continue
            new_situation = (new_row, new_col, new_collected, new_defeated,
                             turn + 1 if has_patrols else 0)
            new_cost = cost + 1 + extra
            if new_situation not in cheapest or new_cost < cheapest[new_situation]:
                if new_situation in cheapest:
                    to_explore = [x for x in to_explore if x[2] != new_situation]
                cheapest[new_situation] = new_cost
                came_from[new_situation] = (situation, action)
                to_explore.append((new_cost, turn + 1, new_situation))

    if best_finish is None:
        return []

    actions = [WorldAction(WorldActionType.EXIT)]
    situation = best_finish[2]
    while situation in came_from:
        situation, action = came_from[situation]
        actions.append(action)
    actions.reverse()
    return actions


def _bfs_actions(state, exit_tile):
    """Actions for an empty world: BFS shortest route, then EXIT."""
    floor = {(r, c) for r in range(state.level.terrain.rows)
             for c in range(state.level.terrain.columns)
             if state.is_traversable(Position(r, c))}
    here = (state.agent_position.row, state.agent_position.column)
    path = bfs_path(floor, here, exit_tile)
    if path is None:
        return []
    by_step = {delta: kind for kind, delta in MOVES.items()}
    actions = [WorldAction(by_step[(b[0] - a[0], b[1] - a[1])])
               for a, b in zip(path, path[1:])]
    actions.append(WorldAction(WorldActionType.EXIT))
    return actions


# ---- Graph search (BFS) ----

def grid_neighbors(tile, floor):
    """Floor tiles one step away from `tile`, in fixed order."""
    row, column = tile
    return [(row + dr, column + dc) for dr, dc in DIRECTIONS
            if (row + dr, column + dc) in floor]


def bfs(floor, start, skip=None):
    """Breadth-first search. Returns (order, parent, distance).

    A tile is marked when it is enqueued, so it is queued only once and the
    first distance found is the minimum number of moves.
    `skip` (optional) is a frozenset of two tiles: that one edge is blocked.
    """
    if start not in floor:
        raise KeyError(start)
    queue = deque([start])
    seen = {start}
    order = []
    parent = {start: None}
    distance = {start: 0}
    while queue:
        current = queue.popleft()
        order.append(current)
        for neighbor in grid_neighbors(current, floor):
            if neighbor in seen or frozenset((current, neighbor)) == skip:
                continue
            seen.add(neighbor)
            parent[neighbor] = current
            distance[neighbor] = distance[current] + 1
            queue.append(neighbor)
    return order, parent, distance


def reconstruct_path(parent, target):
    """Walk the parent chain back to the start. [] if target was not reached."""
    if target not in parent:
        return []
    path = []
    current = target
    while current is not None:
        path.append(current)
        current = parent[current]
    path.reverse()
    return path


def bfs_path(floor, start, goal, skip=None):
    """Minimum-move path from start to goal as a list of tiles, or None."""
    if start not in floor or goal not in floor:
        return None
    _, parent, _ = bfs(floor, start, skip)
    path = reconstruct_path(parent, goal)
    return path or None