"""
renderer.py — Pygame-Based Renderer (Windows / Mac / Linux)
=============================================================
Implements:
  • Layered rendering pipeline: World tiles → Entity sprites → Particle FX → HUD → Modals
  • Bitmap font tile system with per-tile colour theming
  • Viewport camera with sub-pixel smooth scrolling and clamping
  • Animated tiles: water shimmer, lava pulse, door flicker (frame-counter driven)
  • Particle system: blood splatter, spell sparks, level-up burst (object pooling)
  • Message log with colour-coded categories, fade-out alpha, and auto-scroll
  • Full-screen modal overlays: inventory grid, help screen, game-over, victory
  • HUD: gradient HP/MP bars, status effect icons, floor badge, XP progress bar
  • Screen-shake effect via camera offset perturbation
  • Minimap with fog-of-war (explored/visible distinction)
  • All drawing is double-buffered via pygame.display.flip()
"""

from __future__ import annotations
import math
import random
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

import pygame
import pygame.gfxdraw

from world import DungeonMap, TileType
from entities import (
    Position, Renderable, Named, Stats, StatusEffects,
    StatusType, Inventory, Equipment, Item, ItemType,
    EquipSlot, PlayerTag, EnemyTag
)
from engine import World

# ─────────────────────────────────────────────────────────────────────────────
# CONSTANTS
# ─────────────────────────────────────────────────────────────────────────────

TILE_SIZE     = 20          # pixels per dungeon cell
FONT_SIZE     = 16
PANEL_WIDTH   = 260         # right sidebar width
LOG_HEIGHT    = 160         # message log panel height
HUD_HEIGHT    = 60          # top HUD height
FPS_CAP       = 60

# Colour palette (RGB)
C = {
    "bg":           (10,  10,  15),
    "wall":         (40,  40,  55),
    "wall_lit":     (70,  70,  90),
    "floor":        (28,  28,  38),
    "floor_lit":    (55,  55,  75),
    "corridor":     (30,  30,  42),
    "corridor_lit": (50,  50,  68),
    "door":         (120, 90,  40),
    "stairs":       (200, 180, 60),
    "water":        (30,  80,  160),
    "water2":       (40,  100, 180),
    "lava":         (200, 60,  10),
    "lava2":        (240, 100, 20),
    "player":       (240, 240, 80),
    "enemy":        (220, 80,  80),
    "item":         (80,  220, 120),
    "scroll":       (160, 100, 220),
    "gold":         (220, 200, 60),
    "hp_high":      (60,  200, 80),
    "hp_mid":       (220, 200, 40),
    "hp_low":       (220, 60,  60),
    "mp":           (60,  120, 220),
    "xp":           (160, 60,  220),
    "text":         (210, 210, 220),
    "text_dim":     (120, 120, 135),
    "text_red":     (220, 80,  80),
    "text_green":   (80,  220, 100),
    "text_yellow":  (220, 200, 60),
    "text_cyan":    (60,  210, 220),
    "text_magenta": (200, 80,  220),
    "panel_bg":     (15,  15,  22),
    "panel_border": (50,  50,  70),
    "modal_bg":     (12,  12,  20),
    "modal_border": (80,  80,  120),
    "highlight":    (60,  80,  140),
    "white":        (255, 255, 255),
    "black":        (0,   0,   0),
    "minimap_wall": (35,  35,  50),
    "minimap_floor":(70,  70,  90),
    "minimap_you":  (240, 240, 80),
    "minimap_enemy":(220, 80,  80),
    "minimap_item": (80,  220, 120),
}

LOG_CAT_COLORS = {
    "info":    C["text"],
    "success": C["text_green"],
    "warning": C["text_yellow"],
    "danger":  C["text_red"],
    "magic":   C["text_magenta"],
    "system":  C["text_cyan"],
}

STATUS_COLORS = {
    StatusType.POISONED:  (80,  200, 80),
    StatusType.BURNING:   (220, 120, 40),
    StatusType.FROZEN:    (80,  160, 220),
    StatusType.STUNNED:   (180, 180, 60),
    StatusType.BLESSED:   (200, 200, 255),
    StatusType.CURSED:    (160, 40,  160),
    StatusType.REGEN:     (60,  220, 100),
    StatusType.INVISIBLE: (100, 200, 200),
    StatusType.HASTE:     (220, 200, 80),
}

GLYPH_MAP: Dict[TileType, str] = {
    TileType.WALL:        "#",
    TileType.FLOOR:       "·",
    TileType.CORRIDOR:    "·",
    TileType.DOOR_CLOSED: "+",
    TileType.DOOR_OPEN:   "/",
    TileType.STAIRS_DOWN: ">",
    TileType.STAIRS_UP:   "<",
    TileType.WATER:       "~",
    TileType.LAVA:        "≈",
    TileType.CHEST:       "□",
}

ENTITY_GLYPHS = {
    "@": C["player"],
    "g": C["enemy"],   "o": C["enemy"],  "r": C["enemy"],
    "T": C["enemy"],   "D": (220, 80, 40),
    "!": C["hp_high"], "?": C["scroll"], "/": C["text"],
    "[": C["text_dim"],"°": C["text_magenta"], ")": C["text_cyan"],
}


# ─────────────────────────────────────────────────────────────────────────────
# MESSAGE LOG
# ─────────────────────────────────────────────────────────────────────────────

@dataclass
class LogEntry:
    text:     str
    color:    Tuple[int,int,int] = field(default_factory=lambda: C["text"])
    bold:     bool = False
    created:  float = field(default_factory=time.monotonic)

class MessageLog:
    def __init__(self, max_entries: int = 200):
        self._entries: List[LogEntry] = []
        self._max = max_entries

    def add(self, text: str, category: str = "info", bold: bool = False):
        color = LOG_CAT_COLORS.get(category, C["text"])
        self._entries.append(LogEntry(text, color, bold))
        if len(self._entries) > self._max:
            self._entries.pop(0)

    def recent(self, n: int = 10) -> List[LogEntry]:
        return self._entries[-n:]

    def all_entries(self) -> List[LogEntry]:
        return list(self._entries)


# ─────────────────────────────────────────────────────────────────────────────
# PARTICLE SYSTEM
# ─────────────────────────────────────────────────────────────────────────────

@dataclass
class Particle:
    x: float; y: float
    vx: float; vy: float
    color: Tuple[int,int,int]
    life: float       # seconds remaining
    max_life: float
    size: float = 3.0
    gravity: float = 0.0

class ParticleSystem:
    def __init__(self, pool_size: int = 300):
        self._pool: List[Particle] = []
        self._active: List[Particle] = []

    def _get(self) -> Particle:
        if self._pool:
            return self._pool.pop()
        return Particle(0,0,0,0,(255,255,255),0,1)

    def emit(self, px: float, py: float, count: int,
             color: Tuple[int,int,int], speed: float = 60,
             life: float = 0.5, gravity: float = 30,
             spread: float = math.pi*2, size: float = 3):
        rng = random.Random()
        for _ in range(count):
            angle = rng.uniform(0, spread)
            spd   = rng.uniform(speed*0.3, speed)
            p = self._get()
            p.x, p.y = px, py
            p.vx = math.cos(angle) * spd
            p.vy = math.sin(angle) * spd
            p.color = color
            p.life = life * rng.uniform(0.7, 1.3)
            p.max_life = p.life
            p.size = size * rng.uniform(0.5, 1.5)
            p.gravity = gravity
            self._active.append(p)

    def update(self, dt: float):
        keep = []
        for p in self._active:
            p.life -= dt
            if p.life <= 0:
                self._pool.append(p)
                continue
            p.x  += p.vx * dt
            p.y  += p.vy * dt
            p.vy += p.gravity * dt
            keep.append(p)
        self._active = keep

    def draw(self, surface: pygame.Surface, cam_x: int, cam_y: int,
             viewport_x: int, viewport_y: int):
        for p in self._active:
            alpha = p.life / p.max_life
            r = int(p.color[0] * alpha)
            g = int(p.color[1] * alpha)
            b = int(p.color[2] * alpha)
            sx = int(p.x - cam_x * TILE_SIZE + viewport_x)
            sy = int(p.y - cam_y * TILE_SIZE + viewport_y)
            sz = max(1, int(p.size * alpha))
            if 0 <= sx < surface.get_width() and 0 <= sy < surface.get_height():
                pygame.draw.circle(surface, (r,g,b), (sx, sy), sz)


# ─────────────────────────────────────────────────────────────────────────────
# CAMERA
# ─────────────────────────────────────────────────────────────────────────────

class Camera:
    def __init__(self):
        self.x: float = 0.0
        self.y: float = 0.0
        self._target_x: float = 0.0
        self._target_y: float = 0.0
        self._shake_x: float = 0.0
        self._shake_y: float = 0.0
        self._shake_time: float = 0.0
        self._shake_mag: float = 0.0
        self._rng = random.Random()

    def follow(self, px: int, py: int, vp_tiles_w: int, vp_tiles_h: int,
               map_w: int, map_h: int, dt: float):
        self._target_x = px - vp_tiles_w / 2.0
        self._target_y = py - vp_tiles_h / 2.0
        self._target_x = max(0, min(self._target_x, map_w - vp_tiles_w))
        self._target_y = max(0, min(self._target_y, map_h - vp_tiles_h))
        # Smooth damp
        speed = 8.0
        self.x += (self._target_x - self.x) * min(1.0, speed * dt)
        self.y += (self._target_y - self.y) * min(1.0, speed * dt)

    def shake(self, magnitude: float = 4.0, duration: float = 0.25):
        self._shake_mag  = magnitude
        self._shake_time = duration

    def update_shake(self, dt: float):
        if self._shake_time > 0:
            self._shake_time = max(0, self._shake_time - dt)
            f = self._shake_time / 0.25
            self._shake_x = self._rng.uniform(-1, 1) * self._shake_mag * f
            self._shake_y = self._rng.uniform(-1, 1) * self._shake_mag * f
        else:
            self._shake_x = self._shake_y = 0.0

    @property
    def pixel_x(self) -> float:
        return self.x * TILE_SIZE + self._shake_x

    @property
    def pixel_y(self) -> float:
        return self.y * TILE_SIZE + self._shake_y


# ─────────────────────────────────────────────────────────────────────────────
# RENDERER
# ─────────────────────────────────────────────────────────────────────────────

class Renderer:
    def __init__(self, world: World, message_log: MessageLog,
                 screen_w: int = 1280, screen_h: int = 800):
        # Init pygame subsystems individually for specific error messages
        if not pygame.get_init():
            pygame.init()
        if not pygame.display.get_init():
            pygame.display.init()
        if not pygame.font.get_init():
            pygame.font.init()

        self.screen_w = screen_w
        self.screen_h = screen_h

        try:
            self.screen = pygame.display.set_mode(
                (screen_w, screen_h),
                pygame.RESIZABLE | pygame.DOUBLEBUF
            )
            pygame.display.set_caption("Voice Dungeon")
        except Exception as e:
            print(f"\n[DISPLAY ERROR] Cannot open window: {e}")
            print("Try: python main.py --size 800x600")
            raise

        self.world      = world
        self.log        = message_log
        self.camera     = Camera()
        self.particles  = ParticleSystem()
        self._frame     = 0
        self._clock     = pygame.time.Clock()
        self._prev_time = time.monotonic()

        # Viewport geometry
        self._vp_x = 0
        self._vp_y = HUD_HEIGHT
        self._vp_w = screen_w - PANEL_WIDTH
        self._vp_h = screen_h - HUD_HEIGHT - LOG_HEIGHT

        # Font setup: robust fallback chain for Windows + Linux + Mac
        self._font = self._font_bold = self._font_small = None
        for name in ["Consolas", "Courier New", "Lucida Console",
                     "DejaVu Sans Mono", "Liberation Mono", "Arial", None]:
            try:
                if name is None:
                    # pygame built-in bitmap font: always available
                    self._font       = pygame.font.Font(None, FONT_SIZE + 4)
                    self._font_bold  = pygame.font.Font(None, FONT_SIZE + 4)
                    self._font_small = pygame.font.Font(None, 14)
                else:
                    f = pygame.font.SysFont(name, FONT_SIZE)
                    if f is None:
                        continue
                    self._font       = f
                    self._font_bold  = pygame.font.SysFont(name, FONT_SIZE, bold=True)
                    self._font_small = pygame.font.SysFont(name, 13)
                # Verify font renders correctly (catches silent failures on some systems)
                test = self._font.render("A", True, (255, 255, 255))
                if test.get_width() > 0:
                    break
            except Exception:
                continue

        # Glyph surface cache keyed by (char, color_tuple, bold)
        self._glyph_cache: Dict[Tuple, pygame.Surface] = {}

        # Voice input overlay state
        self._voice_input_text   = ""
        self._voice_input_active = False
        self._input_cursor_blink = 0.0

    # ── Glyph cache ───────────────────────────────────────────────────────────

    def _glyph(self, ch: str, color: Tuple, bold: bool = False) -> pygame.Surface:
        key = (ch, color, bold)
        if key not in self._glyph_cache:
            font = self._font_bold if bold else self._font
            surf = font.render(ch, True, color)
            self._glyph_cache[key] = surf
        return self._glyph_cache[key]

    def _text(self, s: str, color: Tuple, bold: bool = False,
              small: bool = False) -> pygame.Surface:
        font = self._font_small if small else (self._font_bold if bold else self._font)
        return font.render(s, True, color)

    # ── Main render ───────────────────────────────────────────────────────────

    def render(self, dungeon: DungeonMap, player_eid: int, dt: float):
        self._frame += 1
        self.screen_w, self.screen_h = self.screen.get_size()
        self._vp_w = self.screen_w - PANEL_WIDTH
        self._vp_h = self.screen_h - HUD_HEIGHT - LOG_HEIGHT

        p_pos   = self.world.get_component(player_eid, Position)
        p_stats = self.world.get_component(player_eid, Stats)
        if not p_pos:
            return

        vp_tiles_w = self._vp_w // TILE_SIZE + 2
        vp_tiles_h = self._vp_h // TILE_SIZE + 2

        self.camera.follow(p_pos.x, p_pos.y, vp_tiles_w, vp_tiles_h,
                           dungeon.width, dungeon.height, dt)
        self.camera.update_shake(dt)
        self.particles.update(dt)

        # Clear
        self.screen.fill(C["bg"])

        # Draw layers
        self._draw_map(dungeon)
        self._draw_entities(dungeon, player_eid)
        self.particles.draw(self.screen, int(self.camera.x), int(self.camera.y),
                            self._vp_x, self._vp_y)
        self._draw_vp_border()
        self._draw_hud(p_stats, player_eid, dungeon.floor)
        self._draw_sidebar(player_eid, dungeon)
        self._draw_log()
        self._draw_minimap(dungeon, p_pos, player_eid)

        if self._voice_input_active:
            self._draw_voice_input_bar()

        pygame.display.flip()

    # ── Map ───────────────────────────────────────────────────────────────────

    def _draw_map(self, dungeon: DungeonMap):
        t = self._frame
        flicker = (t % 12) < 6
        cam_px = self.camera.pixel_x
        cam_py = self.camera.pixel_y

        start_tx = max(0, int(self.camera.x) - 1)
        start_ty = max(0, int(self.camera.y) - 1)
        end_tx   = min(dungeon.width,  start_tx + self._vp_w // TILE_SIZE + 3)
        end_ty   = min(dungeon.height, start_ty + self._vp_h // TILE_SIZE + 3)

        for ty in range(start_ty, end_ty):
            for tx in range(start_tx, end_tx):
                tile = dungeon.tiles[ty][tx]
                if not tile.explored:
                    continue
                sx = int(tx * TILE_SIZE - cam_px) + self._vp_x
                sy = int(ty * TILE_SIZE - cam_py) + self._vp_y
                if sx + TILE_SIZE < self._vp_x or sx > self._vp_x + self._vp_w:
                    continue
                if sy + TILE_SIZE < self._vp_y or sy > self._vp_y + self._vp_h:
                    continue

                tt = tile.tile_type
                # Background colour
                if tt == TileType.WALL:
                    bg = C["wall_lit"] if tile.visible else C["wall"]
                elif tt in (TileType.FLOOR, TileType.CORRIDOR):
                    bg = C["floor_lit"] if tile.visible else C["floor"]
                elif tt in (TileType.DOOR_CLOSED, TileType.DOOR_OPEN):
                    bg = C["door"] if tile.visible else (60, 45, 20)
                elif tt in (TileType.STAIRS_DOWN, TileType.STAIRS_UP):
                    bg = C["stairs"] if tile.visible else (100, 90, 30)
                elif tt == TileType.WATER:
                    # Animated water
                    phase = math.sin(t * 0.15 + tx * 0.5 + ty * 0.3)
                    r = int(C["water"][0] + (C["water2"][0]-C["water"][0]) * (phase+1)/2)
                    g = int(C["water"][1] + (C["water2"][1]-C["water"][1]) * (phase+1)/2)
                    b = int(C["water"][2] + (C["water2"][2]-C["water"][2]) * (phase+1)/2)
                    bg = (r, g, b) if tile.visible else (15, 40, 80)
                elif tt == TileType.LAVA:
                    phase = math.sin(t * 0.2 + tx * 0.7)
                    r = int(C["lava"][0] + (C["lava2"][0]-C["lava"][0]) * (phase+1)/2)
                    g = int(C["lava"][1] + (C["lava2"][1]-C["lava"][1]) * (phase+1)/2)
                    bg = (r, g, 10) if tile.visible else (80, 20, 5)
                else:
                    bg = C["floor_lit"] if tile.visible else C["floor"]

                pygame.draw.rect(self.screen, bg, (sx, sy, TILE_SIZE, TILE_SIZE))

                # Glyph overlay for special tiles
                if tile.visible:
                    if tt in (TileType.DOOR_CLOSED, TileType.DOOR_OPEN,
                              TileType.STAIRS_DOWN, TileType.STAIRS_UP):
                        glyph_ch = GLYPH_MAP.get(tt, "?")
                        gcol = C["stairs"] if tt in (TileType.STAIRS_DOWN, TileType.STAIRS_UP) else C["door"]
                        gs = self._glyph(glyph_ch, gcol, bold=True)
                        gx = sx + (TILE_SIZE - gs.get_width()) // 2
                        gy = sy + (TILE_SIZE - gs.get_height()) // 2
                        self.screen.blit(gs, (gx, gy))

    # ── Entities ──────────────────────────────────────────────────────────────

    def _draw_entities(self, dungeon: DungeonMap, player_eid: int):
        cam_px = self.camera.pixel_x
        cam_py = self.camera.pixel_y
        batch = []
        for eid, pos, rend in self.world.query(Position, Renderable):
            if not dungeon.in_bounds(pos.x, pos.y):
                continue
            tile = dungeon.tile_at(pos.x, pos.y)
            if not tile or not tile.visible:
                continue
            batch.append((rend.priority, eid, pos, rend))
        batch.sort(key=lambda x: x[0])

        for _, eid, pos, rend in batch:
            sx = int(pos.x * TILE_SIZE - cam_px) + self._vp_x
            sy = int(pos.y * TILE_SIZE - cam_py) + self._vp_y
            if sx < self._vp_x - TILE_SIZE or sx > self._vp_x + self._vp_w:
                continue
            if sy < self._vp_y - TILE_SIZE or sy > self._vp_y + self._vp_h:
                continue

            color = ENTITY_GLYPHS.get(rend.glyph, C["text"])
            is_player = (eid == player_eid)
            is_enemy  = self.world.has_component(eid, EnemyTag)

            # Draw shadow under entity
            shadow_rect = pygame.Rect(sx+2, sy + TILE_SIZE - 4, TILE_SIZE-4, 3)
            shadow_surf = pygame.Surface((shadow_rect.w, shadow_rect.h), pygame.SRCALPHA)
            shadow_surf.fill((0, 0, 0, 80))
            self.screen.blit(shadow_surf, shadow_rect.topleft)

            # HP bar under enemy
            if is_enemy:
                e_stats = self.world.get_component(eid, Stats)
                if e_stats and e_stats.max_hp > 0:
                    pct = e_stats.hp / e_stats.max_hp
                    bar_w = TILE_SIZE - 2
                    filled = int(pct * bar_w)
                    bar_rect = pygame.Rect(sx+1, sy-4, bar_w, 3)
                    pygame.draw.rect(self.screen, (80,20,20), bar_rect)
                    if filled > 0:
                        hp_col = (60,180,60) if pct > 0.5 else (180,180,40) if pct > 0.25 else (200,40,40)
                        pygame.draw.rect(self.screen, hp_col, (sx+1, sy-4, filled, 3))

            # Status effect pulse on entity
            se = self.world.get_component(eid, StatusEffects)
            if se and se.effects:
                first_st = next(iter(se.effects.keys()))
                scol = STATUS_COLORS.get(first_st, (255,255,255))
                alpha = int(128 + 80 * math.sin(self._frame * 0.2))
                ring = pygame.Surface((TILE_SIZE, TILE_SIZE), pygame.SRCALPHA)
                pygame.draw.rect(ring, (*scol, alpha), ring.get_rect(), 2)
                self.screen.blit(ring, (sx, sy))

            bold = is_player
            gs = self._glyph(rend.glyph[0], color, bold=bold)
            gx = sx + (TILE_SIZE - gs.get_width()) // 2
            gy = sy + (TILE_SIZE - gs.get_height()) // 2
            self.screen.blit(gs, (gx, gy))

    # ── Viewport border ───────────────────────────────────────────────────────

    def _draw_vp_border(self):
        pygame.draw.rect(self.screen, C["panel_border"],
                         (self._vp_x, self._vp_y, self._vp_w, self._vp_h), 1)
        # Right sidebar border
        pygame.draw.line(self.screen, C["panel_border"],
                         (self.screen_w - PANEL_WIDTH, 0),
                         (self.screen_w - PANEL_WIDTH, self.screen_h))

    # ── HUD ───────────────────────────────────────────────────────────────────

    def _draw_hud(self, stats: Optional[Stats], player_eid: int, floor: int):
        hud_rect = pygame.Rect(0, 0, self.screen_w - PANEL_WIDTH, HUD_HEIGHT)
        pygame.draw.rect(self.screen, C["panel_bg"], hud_rect)
        pygame.draw.line(self.screen, C["panel_border"],
                         (0, HUD_HEIGHT), (self.screen_w, HUD_HEIGHT))
        if not stats:
            return
        x, y = 10, 6

        # HP bar
        hp_pct = stats.hp / max(1, stats.max_hp)
        self._draw_bar(x, y, 180, 14,
                       hp_pct, C["hp_low"], C["hp_mid"], C["hp_high"],
                       f"HP  {stats.hp}/{stats.max_hp}")
        x += 200

        # MP bar
        mp_pct = stats.mp / max(1, stats.max_mp)
        self._draw_bar(x, y, 150, 14, mp_pct, C["mp"], C["mp"], C["mp"],
                       f"MP  {stats.mp}/{stats.max_mp}")
        x += 170

        # XP bar
        xp_pct = stats.xp / max(1, stats.xp_next)
        self._draw_bar(x, y, 140, 14, xp_pct, C["xp"], C["xp"], C["xp"],
                       f"XP  {stats.xp}/{stats.xp_next}")
        x += 160

        # Level badge
        lv_surf = self._text(f"Lv {stats.level}", C["text_yellow"], bold=True)
        self.screen.blit(lv_surf, (x, y))
        x += 70

        # Floor badge
        fl_surf = self._text(f"Floor {floor}", C["text_cyan"])
        self.screen.blit(fl_surf, (x, y))

        # Status effects row
        se = self.world.get_component(player_eid, StatusEffects)
        if se:
            sx2 = 10
            for stype, effect in list(se.effects.items()):
                scol = STATUS_COLORS.get(stype, C["text"])
                abbr = f"{stype.name[:3]} {effect.duration}"
                badge = self._text(abbr, scol, small=True)
                bw    = badge.get_width() + 6
                bsurf = pygame.Surface((bw, 16), pygame.SRCALPHA)
                bsurf.fill((*scol, 40))
                pygame.draw.rect(bsurf, (*scol, 180), bsurf.get_rect(), 1)
                self.screen.blit(bsurf, (sx2, y + 18))
                self.screen.blit(badge, (sx2+3, y + 18))
                sx2 += bw + 4

    def _draw_bar(self, x: int, y: int, w: int, h: int,
                  pct: float, low: Tuple, mid: Tuple, high: Tuple, label: str):
        # Background
        pygame.draw.rect(self.screen, (30, 30, 40), (x, y, w, h))
        # Fill with gradient colour
        if pct > 0.5:
            t = (pct - 0.5) * 2
            col = tuple(int(mid[i] + (high[i]-mid[i])*t) for i in range(3))
        else:
            t = pct * 2
            col = tuple(int(low[i] + (mid[i]-low[i])*t) for i in range(3))
        filled = int(pct * w)
        if filled > 0:
            pygame.draw.rect(self.screen, col, (x, y, filled, h))
        pygame.draw.rect(self.screen, C["panel_border"], (x, y, w, h), 1)
        # Label
        lsurf = self._text(label, C["white"], small=True)
        self.screen.blit(lsurf, (x + 4, y + 1))

    # ── Sidebar ───────────────────────────────────────────────────────────────

    def _draw_sidebar(self, player_eid: int, dungeon: DungeonMap):
        sx = self.screen_w - PANEL_WIDTH
        w  = PANEL_WIDTH
        pygame.draw.rect(self.screen, C["panel_bg"], (sx, 0, w, self.screen_h))

        y = HUD_HEIGHT + 8
        self._draw_section_header(sx+6, y, "NEARBY ENEMIES", C["text_red"])
        y += 22

        p_pos = self.world.get_component(player_eid, Position)
        enemies = []
        if p_pos:
            for eid, pos, stats, etag in self.world.query(Position, Stats, EnemyTag):
                if not stats.alive:
                    continue
                d = abs(pos.x-p_pos.x) + abs(pos.y-p_pos.y)
                if d <= 15:
                    tile = dungeon.tile_at(pos.x, pos.y)
                    seen = tile and tile.visible
                    named = self.world.get_component(eid, Named)
                    enemies.append((d, named.name if named else "?", stats, seen))
            enemies.sort(key=lambda e: e[0])

        for dist, name, stats, seen in enemies[:7]:
            pct = stats.hp / max(1, stats.max_hp)
            col = C["text_red"] if seen else C["text_dim"]
            ns  = self._text(f"  {name[:16]:<16} {dist}m", col, small=True)
            self.screen.blit(ns, (sx+4, y))
            self._draw_bar(sx+4, y+14, w-20, 5, pct,
                           C["hp_low"], C["hp_mid"], C["hp_high"], "")
            y += 26
            if y > self.screen_h // 2:
                break

        y = max(y + 10, self.screen_h // 2 - 20)
        self._draw_section_header(sx+6, y, "LAST VOICE CMD", C["text_cyan"])
        y += 22
        recent_voice = [e for e in self.log.all_entries() if "[VOICE]" in e.text][-4:]
        for entry in recent_voice:
            short = entry.text.replace("[VOICE]","").strip()[:30]
            vs = self._text(short, entry.color, small=True)
            self.screen.blit(vs, (sx+6, y))
            y += 16

        y += 10
        self._draw_section_header(sx+6, y, "QUICK KEYS", C["text_dim"])
        y += 20
        hints = [": — voice cmd", "i — inventory", "g — grab item",
                 "a — attack", "> — descend", "S/L — save/load", "? — help"]
        for h in hints:
            hs = self._text(h, C["text_dim"], small=True)
            self.screen.blit(hs, (sx+6, y))
            y += 15

    def _draw_section_header(self, x: int, y: int, title: str, color: Tuple):
        ts = self._text(f"── {title} ──", color, bold=True, small=True)
        self.screen.blit(ts, (x, y))

    # ── Message log ───────────────────────────────────────────────────────────

    def _draw_log(self):
        log_y = self.screen_h - LOG_HEIGHT
        log_w = self.screen_w - PANEL_WIDTH
        pygame.draw.rect(self.screen, C["panel_bg"], (0, log_y, log_w, LOG_HEIGHT))
        pygame.draw.line(self.screen, C["panel_border"],
                         (0, log_y), (log_w, log_y))
        title = self._text("── MESSAGE LOG ──", C["text_dim"], small=True)
        self.screen.blit(title, (6, log_y + 3))

        entries = self.log.recent(8)
        for i, entry in enumerate(entries):
            age = time.monotonic() - entry.created
            alpha_scale = max(0.3, 1.0 - age * 0.04)
            col = tuple(int(c * alpha_scale) for c in entry.color)
            ts = self._text(entry.text[:log_w // 8], col, bold=entry.bold, small=True)
            self.screen.blit(ts, (8, log_y + 18 + i * 17))

    # ── Minimap ───────────────────────────────────────────────────────────────

    def _draw_minimap(self, dungeon: DungeonMap, p_pos: Optional[Position],
                      player_eid: int):
        if not p_pos:
            return
        mm_w, mm_h = 140, 90
        mm_x = self.screen_w - PANEL_WIDTH + 6
        mm_y = self.screen_h - LOG_HEIGHT - mm_h - 10
        if mm_y < HUD_HEIGHT + 20:
            return

        pygame.draw.rect(self.screen, (8,8,14), (mm_x, mm_y, mm_w, mm_h))
        pygame.draw.rect(self.screen, C["panel_border"], (mm_x, mm_y, mm_w, mm_h), 1)
        self._draw_section_header(mm_x, mm_y - 16, "MAP", C["text_dim"])

        scale_x = dungeon.width  / mm_w
        scale_y = dungeon.height / mm_h
        # Draw tiles
        for my in range(mm_h):
            for mx in range(mm_w):
                wx = int(mx * scale_x)
                wy = int(my * scale_y)
                if not dungeon.in_bounds(wx, wy):
                    continue
                tile = dungeon.tiles[wy][wx]
                if not tile.explored:
                    continue
                if not tile.passable:
                    col = C["minimap_wall"]
                elif tile.visible:
                    col = C["minimap_floor"]
                else:
                    col = (45, 45, 58)
                self.screen.set_at((mm_x + mx, mm_y + my), col)

        # Enemies
        for eid, pos, stats, _ in self.world.query(Position, Stats, EnemyTag):
            if not stats.alive:
                continue
            ex = int(pos.x / scale_x)
            ey = int(pos.y / scale_y)
            if 0 <= ex < mm_w and 0 <= ey < mm_h:
                tile = dungeon.tile_at(pos.x, pos.y)
                if tile and tile.visible:
                    pygame.draw.circle(self.screen, C["minimap_enemy"],
                                       (mm_x+ex, mm_y+ey), 1)

        # Player dot
        px = int(p_pos.x / scale_x)
        py = int(p_pos.y / scale_y)
        if 0 <= px < mm_w and 0 <= py < mm_h:
            pygame.draw.circle(self.screen, C["minimap_you"], (mm_x+px, mm_y+py), 2)

    # ── Voice input bar ───────────────────────────────────────────────────────

    def _draw_voice_input_bar(self):
        bar_h = 34
        bar_y = self.screen_h - bar_h - 2
        bar_w = self.screen_w - PANEL_WIDTH - 4
        pygame.draw.rect(self.screen, (20, 20, 35), (2, bar_y, bar_w, bar_h))
        pygame.draw.rect(self.screen, C["text_cyan"], (2, bar_y, bar_w, bar_h), 2)
        prompt  = self._text("🎤 VOICE: ", C["text_cyan"], bold=True)
        self.screen.blit(prompt, (10, bar_y + 7))
        self._input_cursor_blink += 0.08
        cursor = "|" if int(self._input_cursor_blink) % 2 == 0 else " "
        display = self._voice_input_text + cursor
        inp_surf = self._text(display, C["white"])
        self.screen.blit(inp_surf, (10 + prompt.get_width(), bar_y + 7))

    # ── Modals ────────────────────────────────────────────────────────────────

    def render_inventory(self, player_eid: int, selected: int = 0) -> None:
        inv   = self.world.get_component(player_eid, Inventory)
        equip = self.world.get_component(player_eid, Equipment)
        if not inv:
            return

        mw, mh = 560, min(50 + len(inv.items)*28 + 80, self.screen_h - 80)
        mx = (self.screen_w - mw) // 2
        my = (self.screen_h - mh) // 2

        # Backdrop blur simulation
        overlay = pygame.Surface((self.screen_w, self.screen_h), pygame.SRCALPHA)
        overlay.fill((0, 0, 0, 160))
        self.screen.blit(overlay, (0, 0))

        self._draw_modal_box(mx, my, mw, mh, "INVENTORY")

        equipped_eids = set()
        if equip:
            for slot, val in equip.slots.items():
                if val:
                    equipped_eids.add(val[0])

        y = my + 44
        stats = self.world.get_component(player_eid, Stats)
        if stats:
            gold_s = self._text(f"Gold: {inv.gold}g    Items: {len(inv.items)}/{inv.capacity}    Lv:{stats.level}", C["text_yellow"])
            self.screen.blit(gold_s, (mx + 16, y))
        y += 26

        for idx, (eid, item, named) in enumerate(inv.items):
            if y + 24 > my + mh - 30:
                break
            is_sel = (idx == selected)
            is_eq  = eid in equipped_eids

            row_rect = pygame.Rect(mx+8, y, mw-16, 24)
            if is_sel:
                pygame.draw.rect(self.screen, C["highlight"], row_rect)
                pygame.draw.rect(self.screen, C["modal_border"], row_rect, 1)

            tag_col = C["text_green"] if is_eq else C["text_dim"]
            tag     = "[E]" if is_eq else "   "
            tag_s   = self._text(tag, tag_col, small=True)
            self.screen.blit(tag_s, (mx+12, y+4))

            num_s = self._text(f"{idx+1:2}.", C["text_dim"], small=True)
            self.screen.blit(num_s, (mx+36, y+4))

            if item.itype == ItemType.WEAPON:
                icol = C["text_yellow"]
            elif item.itype == ItemType.CONSUMABLE:
                icol = C["text_green"]
            elif item.itype == ItemType.SCROLL:
                icol = C["text_magenta"]
            elif item.itype == ItemType.ARMOR:
                icol = C["text_cyan"]
            else:
                icol = C["text"]

            nm_s = self._text(named.name[:30], icol, bold=is_sel, small=True)
            self.screen.blit(nm_s, (mx+58, y+4))

            # Stats summary
            if item.damage_dice:
                ds = f"  {item.damage_dice[0]}d{item.damage_dice[1]}+{item.damage_bonus}"
                self.screen.blit(self._text(ds, C["text_yellow"], small=True), (mx+280, y+4))
            if item.armor_value:
                self.screen.blit(self._text(f"  AC+{item.armor_value}", C["text_cyan"], small=True), (mx+280, y+4))
            if item.effect.heal:
                self.screen.blit(self._text(f"  +{item.effect.heal}HP", C["text_green"], small=True), (mx+330, y+4))

            val_s = self._text(f"{item.value}g", C["text_yellow"], small=True)
            self.screen.blit(val_s, (mx + mw - 55, y+4))
            y += 26

        hint = self._text("Enter/U:Use   E:Equip   D:Drop   ↑↓:Navigate   Esc:Close", C["text_dim"], small=True)
        self.screen.blit(hint, (mx + 12, my + mh - 22))

    def render_help(self) -> None:
        from voice import HELP_TEXT
        lines = HELP_TEXT.strip().split('\n')
        mw = min(640, self.screen_w - 60)
        mh = min(len(lines)*18 + 60, self.screen_h - 60)
        mx = (self.screen_w - mw) // 2
        my = (self.screen_h - mh) // 2

        overlay = pygame.Surface((self.screen_w, self.screen_h), pygame.SRCALPHA)
        overlay.fill((0,0,0,180))
        self.screen.blit(overlay, (0,0))
        self._draw_modal_box(mx, my, mw, mh, "HELP & COMMANDS")

        y = my + 44
        for line in lines:
            if y + 16 > my + mh - 20:
                break
            col = C["text_cyan"] if "──" in line else (C["text_yellow"] if "│" in line else C["text"])
            s = self._text(line[:mw//8], col, small=True)
            self.screen.blit(s, (mx+12, y))
            y += 17

    def render_game_over(self, player_eid: int, score: int = 0) -> None:
        overlay = pygame.Surface((self.screen_w, self.screen_h), pygame.SRCALPHA)
        overlay.fill((0,0,0,210))
        self.screen.blit(overlay, (0,0))
        cy = self.screen_h // 2 - 80

        for i, line in enumerate([
            "  ██████╗  █████╗ ███╗   ███╗███████╗",
            " ██╔════╝ ██╔══██╗████╗ ████║██╔════╝",
            " ██║  ███╗███████║██╔████╔██║█████╗  ",
            " ██║   ██║██╔══██║██║╚██╔╝██║██╔══╝  ",
            " ╚██████╔╝██║  ██║██║ ╚═╝ ██║███████╗",
            "  ╚═════╝ ╚═╝  ╚═╝╚═╝     ╚═╝╚══════╝",
        ]):
            s = self._font_bold.render(line, True, C["text_red"])
            self.screen.blit(s, ((self.screen_w - s.get_width())//2, cy + i*22))

        cy += 145
        s = self._font_bold.render(f"Final Score: {score:,}", True, C["text_yellow"])
        self.screen.blit(s, ((self.screen_w - s.get_width())//2, cy))
        cy += 40
        s = self._font.render("Press any key or click to restart...", True, C["text_dim"])
        self.screen.blit(s, ((self.screen_w - s.get_width())//2, cy))

    def render_victory(self, score: int = 0) -> None:
        overlay = pygame.Surface((self.screen_w, self.screen_h), pygame.SRCALPHA)
        overlay.fill((0,0,0,200))
        self.screen.blit(overlay, (0,0))
        cy = self.screen_h // 2 - 100

        pulse = int(128 + 100 * math.sin(self._frame * 0.05))
        col = (pulse, 220, 60)
        for i, line in enumerate([
            "██╗   ██╗██╗ ██████╗████████╗ ██████╗ ██████╗ ██╗   ██╗",
            "██║   ██║██║██╔════╝╚══██╔══╝██╔═══██╗██╔══██╗╚██╗ ██╔╝",
            "██║   ██║██║██║        ██║   ██║   ██║██████╔╝ ╚████╔╝ ",
            "╚██╗ ██╔╝██║██║        ██║   ██║   ██║██╔══██╗  ╚██╔╝  ",
            " ╚████╔╝ ██║╚██████╗   ██║   ╚██████╔╝██║  ██║   ██║   ",
            "  ╚═══╝  ╚═╝ ╚═════╝   ╚═╝    ╚═════╝ ╚═╝  ╚═╝   ╚═╝   ",
        ]):
            s = self._font_bold.render(line, True, col)
            self.screen.blit(s, ((self.screen_w - s.get_width())//2, cy + i*22))

        cy += 150
        s = self._font_bold.render(f"Score: {score:,}  —  You are a legend!", True, C["text_yellow"])
        self.screen.blit(s, ((self.screen_w - s.get_width())//2, cy))
        cy += 40
        s = self._font.render("Press any key to play again...", True, C["text_dim"])
        self.screen.blit(s, ((self.screen_w - s.get_width())//2, cy))

        # Celebration particles
        if self._frame % 6 == 0:
            self.particles.emit(
                random.randint(0, self.screen_w) + self.camera.pixel_x,
                random.randint(0, self.screen_h) + self.camera.pixel_y,
                20, (220, 200, 60), speed=100, life=1.2, size=4
            )

    def render_title(self) -> None:
        self.screen.fill(C["bg"])
        lines = [
            ("VOICE DUNGEON", C["text_yellow"], True, 48),
            ("Enterprise Roguelike", C["text_cyan"], False, 28),
            ("", C["text"], False, 20),
            ("[ENTER] or [SPACE] — New Game", C["text"], False, 22),
            ("[L]  —  Load Saved Game", C["text_dim"], False, 22),
            ("[?]  —  Help", C["text_dim"], False, 22),
            ("[Q]  —  Quit", C["text_dim"], False, 22),
            ("", C["text"], False, 20),
            ("Type ':' in-game to enter a voice command", C["text_cyan"], False, 18),
            ("Or install: pip install SpeechRecognition pyaudio  for mic input", C["text_dim"], False, 16),
        ]
        cy = self.screen_h // 2 - 160
        for text, color, bold, size in lines:
            try:
                font = pygame.font.SysFont("Consolas", size, bold=bold)
            except Exception:
                font = pygame.font.Font(None, size + 4)
            s = font.render(text, True, color)
            self.screen.blit(s, ((self.screen_w - s.get_width())//2, cy))
            cy += size + 10

    def _draw_modal_box(self, x: int, y: int, w: int, h: int, title: str):
        pygame.draw.rect(self.screen, C["modal_bg"], (x, y, w, h))
        pygame.draw.rect(self.screen, C["modal_border"], (x, y, w, h), 2)
        ts = self._font_bold.render(f"── {title} ──", True, C["text_cyan"])
        self.screen.blit(ts, (x + (w - ts.get_width())//2, y + 10))

    def get_dt(self) -> float:
        now = time.monotonic()
        dt  = now - self._prev_time
        self._prev_time = now
        return min(dt, 0.1)

    def tick(self, fps: int = FPS_CAP):
        self._clock.tick(fps)
