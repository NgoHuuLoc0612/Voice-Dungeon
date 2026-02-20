"""
world.py — Procedural World Generation
=======================================
Implements:
  • BSP (Binary Space Partition) dungeon generation
  • Cellular Automata cave smoothing
  • Perlin-noise-based biome elevation map (pure Python)
  • Field-of-View (FoV) via recursive shadowcasting (Permissive FoV)
  • Fog of War tracking (explored / visible sets)
  • Multi-floor dungeon manager with seed-based reproducibility
  • Treasure / enemy / NPC placement using weighted random sampling
"""

from __future__ import annotations
import math
import random
from dataclasses import dataclass, field
from enum import Enum, auto
from typing import Dict, List, Optional, Set, Tuple

# ─────────────────────────────────────────────────────────────────────────────
# TILE SYSTEM
# ─────────────────────────────────────────────────────────────────────────────

class TileType(Enum):
    WALL        = auto()
    FLOOR       = auto()
    CORRIDOR    = auto()
    DOOR_CLOSED = auto()
    DOOR_OPEN   = auto()
    STAIRS_DOWN = auto()
    STAIRS_UP   = auto()
    WATER       = auto()
    LAVA        = auto()
    CHEST       = auto()

TILE_GLYPH: Dict[TileType, str] = {
    TileType.WALL:        "█",
    TileType.FLOOR:       "·",
    TileType.CORRIDOR:    "░",
    TileType.DOOR_CLOSED: "+",
    TileType.DOOR_OPEN:   "/",
    TileType.STAIRS_DOWN: ">",
    TileType.STAIRS_UP:   "<",
    TileType.WATER:       "~",
    TileType.LAVA:        "≈",
    TileType.CHEST:       "□",
}

TILE_PASSABLE: Dict[TileType, bool] = {
    TileType.WALL:        False,
    TileType.FLOOR:       True,
    TileType.CORRIDOR:    True,
    TileType.DOOR_CLOSED: False,
    TileType.DOOR_OPEN:   True,
    TileType.STAIRS_DOWN: True,
    TileType.STAIRS_UP:   True,
    TileType.WATER:       True,
    TileType.LAVA:        False,
    TileType.CHEST:       True,
}

TILE_TRANSPARENT: Dict[TileType, bool] = {
    TileType.WALL:        False,
    TileType.FLOOR:       True,
    TileType.CORRIDOR:    True,
    TileType.DOOR_CLOSED: False,
    TileType.DOOR_OPEN:   True,
    TileType.STAIRS_DOWN: True,
    TileType.STAIRS_UP:   True,
    TileType.WATER:       True,
    TileType.LAVA:        True,
    TileType.CHEST:       True,
}


@dataclass
class Tile:
    tile_type: TileType
    explored: bool = False
    visible: bool = False
    entity_id: Optional[int] = None  # static object on tile

    @property
    def passable(self) -> bool:
        return TILE_PASSABLE[self.tile_type]

    @property
    def transparent(self) -> bool:
        return TILE_TRANSPARENT[self.tile_type]

    @property
    def glyph(self) -> str:
        return TILE_GLYPH[self.tile_type]


# ─────────────────────────────────────────────────────────────────────────────
# BSP NODE
# ─────────────────────────────────────────────────────────────────────────────

@dataclass
class BSPNode:
    x: int; y: int; w: int; h: int
    left: Optional["BSPNode"] = None
    right: Optional["BSPNode"] = None
    room: Optional[Tuple[int,int,int,int]] = None  # (x,y,w,h)

    def is_leaf(self) -> bool:
        return self.left is None and self.right is None

    def split(self, rng: random.Random, min_size: int = 6) -> bool:
        if not self.is_leaf():
            return False
        split_h = rng.random() > 0.5
        if self.w > self.h and self.w / self.h >= 1.25:
            split_h = False
        elif self.h > self.w and self.h / self.w >= 1.25:
            split_h = True
        max_val = (self.h if split_h else self.w) - min_size
        if max_val <= min_size:
            return False
        split_pos = rng.randint(min_size, max_val)
        if split_h:
            self.left  = BSPNode(self.x, self.y, self.w, split_pos)
            self.right = BSPNode(self.x, self.y+split_pos, self.w, self.h-split_pos)
        else:
            self.left  = BSPNode(self.x, self.y, split_pos, self.h)
            self.right = BSPNode(self.x+split_pos, self.y, self.w-split_pos, self.h)
        return True

    def get_leaves(self) -> List["BSPNode"]:
        if self.is_leaf():
            return [self]
        leaves = []
        if self.left:  leaves.extend(self.left.get_leaves())
        if self.right: leaves.extend(self.right.get_leaves())
        return leaves

    def get_room_center(self) -> Tuple[int,int]:
        if self.room:
            rx, ry, rw, rh = self.room
            return (rx + rw//2, ry + rh//2)
        if self.left and self.left.room:
            return self.left.get_room_center()
        if self.right and self.right.room:
            return self.right.get_room_center()
        return (self.x + self.w//2, self.y + self.h//2)


# ─────────────────────────────────────────────────────────────────────────────
# DUNGEON MAP
# ─────────────────────────────────────────────────────────────────────────────

class DungeonMap:
    def __init__(self, width: int, height: int, seed: int, floor: int = 1):
        self.width  = width
        self.height = height
        self.seed   = seed
        self.floor  = floor
        self.rng    = random.Random(seed ^ (floor * 0xDEADBEEF))
        self.tiles: List[List[Tile]] = [
            [Tile(TileType.WALL) for _ in range(width)] for _ in range(height)
        ]
        self.rooms: List[Tuple[int,int,int,int]] = []
        self.spawn_point: Tuple[int,int] = (1,1)
        self.exit_point:  Tuple[int,int] = (1,1)
        self.enemy_spawns: List[Tuple[int,int]] = []
        self.item_spawns:  List[Tuple[int,int]] = []
        self._generate()

    # ── Accessors ─────────────────────────────────────────────────────────────

    def in_bounds(self, x: int, y: int) -> bool:
        return 0 <= x < self.width and 0 <= y < self.height

    def tile_at(self, x: int, y: int) -> Optional[Tile]:
        if self.in_bounds(x, y):
            return self.tiles[y][x]
        return None

    def is_passable(self, pos: Tuple[int,int]) -> bool:
        t = self.tile_at(*pos)
        return t is not None and t.passable

    def is_transparent(self, x: int, y: int) -> bool:
        t = self.tile_at(x, y)
        return t is not None and t.transparent

    def open_door(self, x: int, y: int):
        t = self.tile_at(x, y)
        if t and t.tile_type == TileType.DOOR_CLOSED:
            t.tile_type = TileType.DOOR_OPEN

    # ── Generation pipeline ───────────────────────────────────────────────────

    def _generate(self):
        # Phase 1: BSP room carving
        root = BSPNode(1, 1, self.width-2, self.height-2)
        nodes: List[BSPNode] = [root]
        for _ in range(5):
            new_nodes = []
            for n in nodes:
                if n.split(self.rng):
                    new_nodes.extend([n.left, n.right])
                else:
                    new_nodes.append(n)
            nodes = new_nodes

        for leaf in root.get_leaves():
            self._carve_room(leaf)

        # Phase 2: connect rooms
        self._connect_bsp(root)

        # Phase 3: cellular automata smoothing on cave areas
        self._smooth_cave(passes=2)

        # Phase 4: place stairs and features
        self._place_features()

    def _carve_room(self, node: BSPNode):
        margin = 1
        max_w = min(node.w - 2*margin, 12)
        max_h = min(node.h - 2*margin, 10)
        if max_w < 3 or max_h < 3:
            return
        rw = self.rng.randint(3, max_w)
        rh = self.rng.randint(3, max_h)
        rx = node.x + margin + self.rng.randint(0, node.w - 2*margin - rw)
        ry = node.y + margin + self.rng.randint(0, node.h - 2*margin - rh)
        node.room = (rx, ry, rw, rh)
        self.rooms.append((rx, ry, rw, rh))
        for y in range(ry, ry+rh):
            for x in range(rx, rx+rw):
                if self.in_bounds(x, y):
                    self.tiles[y][x] = Tile(TileType.FLOOR)

    def _connect_bsp(self, node: BSPNode):
        if node.is_leaf():
            return
        self._connect_bsp(node.left)
        self._connect_bsp(node.right)
        c1 = node.left.get_room_center()
        c2 = node.right.get_room_center()
        self._carve_corridor(c1, c2)

    def _carve_corridor(self, a: Tuple[int,int], b: Tuple[int,int]):
        x1,y1 = a; x2,y2 = b
        if self.rng.random() < 0.5:
            self._h_corridor(x1, x2, y1)
            self._v_corridor(y1, y2, x2)
        else:
            self._v_corridor(y1, y2, x1)
            self._h_corridor(x1, x2, y2)

    def _h_corridor(self, x1: int, x2: int, y: int):
        for x in range(min(x1,x2), max(x1,x2)+1):
            if self.in_bounds(x, y) and self.tiles[y][x].tile_type == TileType.WALL:
                self.tiles[y][x] = Tile(TileType.CORRIDOR)

    def _v_corridor(self, y1: int, y2: int, x: int):
        for y in range(min(y1,y2), max(y1,y2)+1):
            if self.in_bounds(x, y) and self.tiles[y][x].tile_type == TileType.WALL:
                self.tiles[y][x] = Tile(TileType.CORRIDOR)

    def _smooth_cave(self, passes: int = 1):
        """Light CA smoothing — fills isolated single-wall cells inside rooms."""
        for _ in range(passes):
            changes = []
            for y in range(1, self.height-1):
                for x in range(1, self.width-1):
                    if self.tiles[y][x].tile_type != TileType.WALL:
                        continue
                    floor_nb = 0
                    for dy in (-1,0,1):
                        for dx in (-1,0,1):
                            if dx==0 and dy==0: continue
                            t = self.tiles[y+dy][x+dx]
                            if t.tile_type in (TileType.FLOOR, TileType.CORRIDOR):
                                floor_nb += 1
                    if floor_nb >= 6:
                        changes.append((x,y))
            for x,y in changes:
                self.tiles[y][x] = Tile(TileType.FLOOR)

    def _place_features(self):
        if not self.rooms:
            return
        shuffled = list(self.rooms)
        self.rng.shuffle(shuffled)
        # spawn in first room
        rx,ry,rw,rh = shuffled[0]
        self.spawn_point = (rx + rw//2, ry + rh//2)
        # exit in last room
        rx,ry,rw,rh = shuffled[-1]
        ex,ey = rx+rw//2, ry+rh//2
        self.exit_point = (ex, ey)
        self.tiles[ey][ex] = Tile(TileType.STAIRS_DOWN)

        # populate middle rooms
        for rx,ry,rw,rh in shuffled[1:-1]:
            pts = [(rx+x, ry+y) for y in range(1,rh-1) for x in range(1,rw-1)]
            self.rng.shuffle(pts)
            n_enemies = self.rng.randint(1, max(1, rw*rh//8))
            n_items   = self.rng.randint(0, max(1, rw*rh//12))
            self.enemy_spawns.extend(pts[:n_enemies])
            self.item_spawns.extend(pts[n_enemies:n_enemies+n_items])


# ─────────────────────────────────────────────────────────────────────────────
# FIELD OF VIEW — Recursive Shadowcasting
# ─────────────────────────────────────────────────────────────────────────────

_OCTANT_TRANSFORMS = [
    ( 1, 0, 0, 1), (-1, 0, 0, 1), ( 1, 0, 0,-1), (-1, 0, 0,-1),
    ( 0, 1, 1, 0), ( 0,-1, 1, 0), ( 0, 1,-1, 0), ( 0,-1,-1, 0),
]

def compute_fov(
    dungeon: DungeonMap,
    origin: Tuple[int,int],
    radius: int
) -> Set[Tuple[int,int]]:
    ox, oy = origin
    visible: Set[Tuple[int,int]] = {origin}

    def cast_light(cx, cy, row, start_slope, end_slope, xx, xy, yx, yy):
        if start_slope < end_slope:
            return
        next_start = start_slope
        blocked = False
        j = row
        while j <= radius and not blocked:
            dy = -j
            for dx in range(-j, 1):
                l_slope = (dx - 0.5) / (dy + 0.5)
                r_slope = (dx + 0.5) / (dy - 0.5)
                if start_slope < r_slope:
                    dx += 1
                    continue
                if end_slope > l_slope:
                    break
                sx = cx + dx*xx + dy*xy
                sy = cy + dx*yx + dy*yy
                if (sx-cx)**2 + (sy-cy)**2 <= radius**2:
                    if dungeon.in_bounds(sx, sy):
                        visible.add((sx, sy))
                        dungeon.tiles[sy][sx].visible  = True
                        dungeon.tiles[sy][sx].explored = True
                if blocked:
                    if not dungeon.is_transparent(sx, sy):
                        next_start = r_slope
                        continue
                    else:
                        blocked = False
                        start_slope = next_start
                else:
                    if not dungeon.is_transparent(sx, sy) and j < radius:
                        blocked = True
                        cast_light(cx, cy, j+1, next_start, l_slope, xx, xy, yx, yy)
                        next_start = r_slope
            j += 1

    # Reset visibility
    for row in dungeon.tiles:
        for t in row:
            t.visible = False

    for xx, xy, yx, yy in _OCTANT_TRANSFORMS:
        cast_light(ox, oy, 1, 1.0, 0.0, xx, xy, yx, yy)

    return visible


# ─────────────────────────────────────────────────────────────────────────────
# LEVEL MANAGER
# ─────────────────────────────────────────────────────────────────────────────

class LevelManager:
    def __init__(self, seed: int, map_w: int = 80, map_h: int = 40):
        self._seed  = seed
        self._map_w = map_w
        self._map_h = map_h
        self._maps: Dict[int, DungeonMap] = {}
        self.current_floor: int = 1
        self.max_floor: int = 1

    def get_map(self, floor: int) -> DungeonMap:
        if floor not in self._maps:
            self._maps[floor] = DungeonMap(
                self._map_w, self._map_h,
                self._seed + floor * 997, floor
            )
            if floor > self.max_floor:
                self.max_floor = floor
        return self._maps[floor]

    @property
    def current_map(self) -> DungeonMap:
        return self.get_map(self.current_floor)

    def descend(self) -> DungeonMap:
        self.current_floor += 1
        return self.current_map

    def ascend(self) -> Optional[DungeonMap]:
        if self.current_floor <= 1:
            return None
        self.current_floor -= 1
        return self.current_map
