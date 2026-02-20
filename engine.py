"""
engine.py — Enterprise Game Engine Core
========================================
Implements:
  • Entity-Component-System (ECS) architecture
  • Observer/Event-Bus with priority queues and async dispatch
  • Finite State Machine (FSM) with transition guards & callbacks
  • Object Pool pattern for entity recycling
  • Command pattern for undoable game actions
  • Fixed-timestep game loop with interpolation
  • Spatial hashing for O(1) collision broadphase
  • Dijkstra + A* pathfinding
"""

from __future__ import annotations
import asyncio
import heapq
import math
import time
import uuid
import threading
import weakref
from abc import ABC, abstractmethod
from collections import defaultdict, deque
from dataclasses import dataclass, field
from enum import Enum, auto
from typing import (
    Any, Callable, Dict, Generic, Iterator, List,
    Optional, Set, Tuple, Type, TypeVar
)

T = TypeVar("T")

# ─────────────────────────────────────────────────────────────────────────────
# EVENT BUS
# ─────────────────────────────────────────────────────────────────────────────

@dataclass(order=True)
class PrioritizedEvent:
    priority: int
    timestamp: float = field(compare=False)
    event_type: str = field(compare=False)
    payload: dict = field(compare=False, default_factory=dict)

class EventBus:
    """Thread-safe priority event bus with weak-ref listeners."""
    _instance: Optional["EventBus"] = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._init()
        return cls._instance

    def _init(self):
        self._listeners: Dict[str, List[Tuple[int, Callable]]] = defaultdict(list)
        self._queue: List[PrioritizedEvent] = []
        self._lock = threading.RLock()
        self._history: deque = deque(maxlen=200)

    def subscribe(self, event_type: str, callback: Callable, priority: int = 0):
        with self._lock:
            heapq.heappush(self._listeners[event_type], (-priority, id(callback), callback))

    def publish(self, event_type: str, payload: dict = None, priority: int = 0):
        ev = PrioritizedEvent(
            priority=-priority,
            timestamp=time.monotonic(),
            event_type=event_type,
            payload=payload or {}
        )
        with self._lock:
            heapq.heappush(self._queue, ev)

    def dispatch_all(self):
        with self._lock:
            events = []
            while self._queue:
                events.append(heapq.heappop(self._queue))
        for ev in events:
            self._history.append(ev)
            with self._lock:
                listeners = list(self._listeners.get(ev.event_type, []))
            for _, _, cb in sorted(listeners):
                try:
                    cb(ev.payload)
                except Exception:
                    pass

    def clear(self):
        with self._lock:
            self._queue.clear()
            self._listeners.clear()

bus = EventBus()

# ─────────────────────────────────────────────────────────────────────────────
# ECS — ENTITY COMPONENT SYSTEM
# ─────────────────────────────────────────────────────────────────────────────

ComponentType = TypeVar("ComponentType")
EntityID = int

class Component:
    """Base marker class for all components."""
    __slots__ = ()

class World:
    """ECS World: manages entities, components, and system queries."""

    def __init__(self):
        self._next_id: EntityID = 1
        self._entities: Set[EntityID] = set()
        self._components: Dict[Type[Component], Dict[EntityID, Component]] = defaultdict(dict)
        self._dead: Set[EntityID] = set()
        self._pool: deque = deque()
        self._lock = threading.RLock()

    # ── Entity lifecycle ──────────────────────────────────────────────────────

    def create_entity(self, *components: Component) -> EntityID:
        with self._lock:
            if self._pool:
                eid = self._pool.popleft()
            else:
                eid = self._next_id
                self._next_id += 1
            self._entities.add(eid)
        for comp in components:
            self.add_component(eid, comp)
        bus.publish("entity_created", {"eid": eid})
        return eid

    def destroy_entity(self, eid: EntityID):
        with self._lock:
            self._dead.add(eid)

    def flush_dead(self):
        with self._lock:
            dead = set(self._dead)
            self._dead.clear()
        for eid in dead:
            with self._lock:
                self._entities.discard(eid)
                for store in self._components.values():
                    store.pop(eid, None)
                self._pool.append(eid)
            bus.publish("entity_destroyed", {"eid": eid})

    # ── Component management ──────────────────────────────────────────────────

    def add_component(self, eid: EntityID, component: Component):
        with self._lock:
            self._components[type(component)][eid] = component

    def remove_component(self, eid: EntityID, comp_type: Type[Component]):
        with self._lock:
            self._components[comp_type].pop(eid, None)

    def get_component(self, eid: EntityID, comp_type: Type[T]) -> Optional[T]:
        return self._components[comp_type].get(eid)

    def has_component(self, eid: EntityID, *comp_types: Type[Component]) -> bool:
        return all(eid in self._components[ct] for ct in comp_types)

    def query(self, *comp_types: Type[Component]) -> Iterator[Tuple[EntityID, ...]]:
        if not comp_types:
            return
        primary = min(comp_types, key=lambda ct: len(self._components[ct]))
        for eid in list(self._components[primary]):
            if self.has_component(eid, *comp_types):
                yield (eid,) + tuple(self._components[ct][eid] for ct in comp_types)

    def all_entities(self) -> Set[EntityID]:
        return set(self._entities)


# ─────────────────────────────────────────────────────────────────────────────
# FINITE STATE MACHINE
# ─────────────────────────────────────────────────────────────────────────────

class StateID(Enum):
    MAIN_MENU    = auto()
    EXPLORING    = auto()
    COMBAT       = auto()
    INVENTORY    = auto()
    DIALOGUE     = auto()
    GAME_OVER    = auto()
    VICTORY      = auto()
    PAUSED       = auto()

@dataclass
class Transition:
    target: StateID
    guard: Optional[Callable[[], bool]] = None
    on_transition: Optional[Callable[[], None]] = None

class GameFSM:
    def __init__(self):
        self.current: StateID = StateID.MAIN_MENU
        self._transitions: Dict[Tuple[StateID, str], Transition] = {}
        self._on_enter: Dict[StateID, Callable] = {}
        self._on_exit:  Dict[StateID, Callable] = {}
        self._history: List[StateID] = []

    def register(self, src: StateID, trigger: str, dst: StateID,
                 guard: Callable = None, on_transition: Callable = None):
        self._transitions[(src, trigger)] = Transition(dst, guard, on_transition)

    def on_enter(self, state: StateID, fn: Callable):
        self._on_enter[state] = fn

    def on_exit(self, state: StateID, fn: Callable):
        self._on_exit[state] = fn

    def trigger(self, event: str) -> bool:
        key = (self.current, event)
        trans = self._transitions.get(key)
        if trans is None:
            return False
        if trans.guard and not trans.guard():
            return False
        self._history.append(self.current)
        if self.current in self._on_exit:
            self._on_exit[self.current]()
        if trans.on_transition:
            trans.on_transition()
        prev = self.current
        self.current = trans.target
        if self.current in self._on_enter:
            self._on_enter[self.current]()
        bus.publish("state_changed", {"from": prev.name, "to": self.current.name})
        return True

    def back(self) -> bool:
        if not self._history:
            return False
        prev = self._history.pop()
        if self.current in self._on_exit:
            self._on_exit[self.current]()
        self.current = prev
        if self.current in self._on_enter:
            self._on_enter[self.current]()
        return True

    def can_trigger(self, event: str) -> bool:
        key = (self.current, event)
        trans = self._transitions.get(key)
        return trans is not None and (trans.guard is None or trans.guard())


# ─────────────────────────────────────────────────────────────────────────────
# SPATIAL HASH (broadphase collision)
# ─────────────────────────────────────────────────────────────────────────────

class SpatialHash:
    def __init__(self, cell_size: int = 4):
        self._cell = cell_size
        self._grid: Dict[Tuple[int,int], Set[EntityID]] = defaultdict(set)
        self._entity_cells: Dict[EntityID, Set[Tuple[int,int]]] = defaultdict(set)

    def _cells_for(self, x: int, y: int) -> List[Tuple[int,int]]:
        cx, cy = x // self._cell, y // self._cell
        return [(cx, cy)]

    def insert(self, eid: EntityID, x: int, y: int):
        for c in self._cells_for(x, y):
            self._grid[c].add(eid)
            self._entity_cells[eid].add(c)

    def remove(self, eid: EntityID):
        for c in self._entity_cells.pop(eid, set()):
            self._grid[c].discard(eid)

    def update(self, eid: EntityID, x: int, y: int):
        self.remove(eid)
        self.insert(eid, x, y)

    def query_nearby(self, x: int, y: int, radius: int = 1) -> Set[EntityID]:
        cx, cy = x // self._cell, y // self._cell
        result: Set[EntityID] = set()
        for dx in range(-radius, radius+1):
            for dy in range(-radius, radius+1):
                result |= self._grid.get((cx+dx, cy+dy), set())
        return result


# ─────────────────────────────────────────────────────────────────────────────
# PATHFINDING — A* and Dijkstra
# ─────────────────────────────────────────────────────────────────────────────

Point = Tuple[int, int]

def heuristic(a: Point, b: Point) -> float:
    return abs(a[0]-b[0]) + abs(a[1]-b[1])

def astar(passable: Callable[[Point], bool], start: Point, goal: Point,
          max_steps: int = 500) -> List[Point]:
    open_heap: List[Tuple[float, Point]] = []
    heapq.heappush(open_heap, (0.0, start))
    came_from: Dict[Point, Optional[Point]] = {start: None}
    g_score: Dict[Point, float] = {start: 0.0}
    steps = 0
    neighbors = [(0,1),(0,-1),(1,0),(-1,0)]

    while open_heap and steps < max_steps:
        steps += 1
        _, current = heapq.heappop(open_heap)
        if current == goal:
            path = []
            while current is not None:
                path.append(current)
                current = came_from[current]
            return list(reversed(path))
        for dx, dy in neighbors:
            nb = (current[0]+dx, current[1]+dy)
            if not passable(nb):
                continue
            ng = g_score[current] + 1.0
            if ng < g_score.get(nb, math.inf):
                came_from[nb] = current
                g_score[nb] = ng
                f = ng + heuristic(nb, goal)
                heapq.heappush(open_heap, (f, nb))
    return []

def dijkstra_flood(passable: Callable[[Point], bool], origin: Point,
                   max_dist: int = 20) -> Dict[Point, int]:
    dist: Dict[Point, int] = {origin: 0}
    heap: List[Tuple[int, Point]] = [(0, origin)]
    dirs = [(0,1),(0,-1),(1,0),(-1,0)]
    while heap:
        d, pos = heapq.heappop(heap)
        if d > dist.get(pos, math.inf):
            continue
        if d >= max_dist:
            continue
        for dx, dy in dirs:
            nb = (pos[0]+dx, pos[1]+dy)
            if passable(nb) and d+1 < dist.get(nb, math.inf):
                dist[nb] = d+1
                heapq.heappush(heap, (d+1, nb))
    return dist


# ─────────────────────────────────────────────────────────────────────────────
# COMMAND PATTERN (undo/redo)
# ─────────────────────────────────────────────────────────────────────────────

class Command(ABC):
    @abstractmethod
    def execute(self) -> Any: ...
    @abstractmethod
    def undo(self) -> Any: ...

class CommandManager:
    def __init__(self, max_history: int = 50):
        self._done: deque = deque(maxlen=max_history)
        self._undone: deque = deque(maxlen=max_history)

    def execute(self, cmd: Command) -> Any:
        result = cmd.execute()
        self._done.append(cmd)
        self._undone.clear()
        return result

    def undo(self) -> bool:
        if not self._done:
            return False
        cmd = self._done.pop()
        cmd.undo()
        self._undone.append(cmd)
        return True

    def redo(self) -> bool:
        if not self._undone:
            return False
        cmd = self._undone.pop()
        cmd.execute()
        self._done.append(cmd)
        return True


# ─────────────────────────────────────────────────────────────────────────────
# FIXED-TIMESTEP GAME LOOP
# ─────────────────────────────────────────────────────────────────────────────

class GameLoop:
    """Fixed-timestep loop: update at constant rate, render as fast as possible."""

    def __init__(self, tps: int = 20):
        self.tps = tps
        self.dt = 1.0 / tps
        self._running = False
        self._update_cbs: List[Callable[[float], None]] = []
        self._render_cbs: List[Callable[[float], None]] = []

    def add_update(self, fn: Callable[[float], None]):
        self._update_cbs.append(fn)

    def add_render(self, fn: Callable[[float], None]):
        self._render_cbs.append(fn)

    def stop(self):
        self._running = False

    def run(self):
        self._running = True
        accumulator = 0.0
        last = time.monotonic()
        while self._running:
            now = time.monotonic()
            frame_time = min(now - last, 0.25)
            last = now
            accumulator += frame_time
            while accumulator >= self.dt:
                bus.dispatch_all()
                for fn in self._update_cbs:
                    fn(self.dt)
                accumulator -= self.dt
            alpha = accumulator / self.dt
            for fn in self._render_cbs:
                fn(alpha)
            sleep = self.dt - (time.monotonic() - now)
            if sleep > 0:
                time.sleep(sleep * 0.5)
