"""
game.py — Main Game Orchestrator (Pygame)
==========================================
Wires all subsystems together with a pygame event loop.
  • Pygame event handling: KEYDOWN, MOUSEBUTTONDOWN, VIDEORESIZE, QUIT
  • Voice: `:` opens inline text input OR microphone if available
  • FSM-driven game state machine
  • Full turn management, AI ticks, status effects, death/victory detection
  • Save/Load via JSON snapshots
  • Score + Achievement system
  • Difficulty scaling per floor
"""

from __future__ import annotations
import json
import math
import os
import random
import sys
import time
from dataclasses import dataclass
from enum import Enum, auto
from typing import Dict, List, Optional, Set, Tuple

import pygame

from engine import World, GameFSM, StateID, CommandManager, bus, astar, dijkstra_flood
from world import DungeonMap, LevelManager, TileType, compute_fov
from entities import (
    Position, Renderable, Named, Stats, StatusEffects, StatusType,
    Inventory, Equipment, Item, ItemType, EquipSlot,
    PlayerTag, EnemyTag, ItemTag,
    CombatSystem, AISystem, EntityFactory, StatusEffect,
    LOOT_TABLE, CombatResult
)
from voice import VoiceSession, VoiceMode, Intent, ParsedCommand, HELP_TEXT
from renderer import Renderer, MessageLog

SAVE_FILE  = os.path.join(os.path.dirname(__file__), "savegame.json")
FLOOR_WIN  = 5     # reach this floor to trigger victory
SCREEN_W   = 1280
SCREEN_H   = 800


# ─────────────────────────────────────────────────────────────────────────────
# ACHIEVEMENTS
# ─────────────────────────────────────────────────────────────────────────────

class Achievement(Enum):
    FIRST_BLOOD  = "First Blood"
    FLOOR_3      = "Spelunker"
    FLOOR_WIN    = "Dungeon Conqueror"
    LEVEL_5      = "Veteran"
    LEVEL_10     = "Champion"
    VOICE_10     = "Voice Master"
    ITEMS_10     = "Hoarder"
    KILLS_25     = "Slayer"
    SPELL_KILL   = "Arcane Slayer"

class AchievementTracker:
    def __init__(self):
        self.unlocked: Set[Achievement] = set()
        self._newly:   List[Achievement] = []
        self._counters: Dict[str, int] = {}

    def inc(self, key: str, n: int = 1) -> int:
        self._counters[key] = self._counters.get(key, 0) + n
        return self._counters[key]

    def check(self, a: Achievement, cond: bool):
        if cond and a not in self.unlocked:
            self.unlocked.add(a)
            self._newly.append(a)

    def pop_new(self) -> List[Achievement]:
        out, self._newly = list(self._newly), []
        return out


# ─────────────────────────────────────────────────────────────────────────────
# GAME STATS
# ─────────────────────────────────────────────────────────────────────────────

@dataclass
class GameStats:
    turns:           int = 0
    kills:           int = 0
    spell_kills:     int = 0
    items_collected: int = 0
    damage_dealt:    int = 0
    damage_taken:    int = 0
    gold_collected:  int = 0
    voice_commands:  int = 0
    deepest_floor:   int = 1

    def score(self, pstats: Stats, ach: AchievementTracker) -> int:
        return max(0,
            pstats.level * 1000
            + self.kills * 50
            + self.spell_kills * 80
            + self.gold_collected * 2
            + self.deepest_floor * 500
            + len(ach.unlocked) * 250
            - self.turns // 10
        )


# ─────────────────────────────────────────────────────────────────────────────
# GAME
# ─────────────────────────────────────────────────────────────────────────────

class Game:
    def __init__(self):
        self.rng    = random.Random()
        self._seed  = int(time.time()) & 0xFFFFFF

        self.world       = World()
        self.msg_log     = MessageLog()
        self.renderer    = Renderer(self.world, self.msg_log, SCREEN_W, SCREEN_H)
        self.cmd_mgr     = CommandManager()
        self.fsm         = GameFSM()
        self.game_stats  = GameStats()
        self.achievements = AchievementTracker()

        # These are created per game start
        self.level_mgr:  Optional[LevelManager]  = None
        self.combat:     Optional[CombatSystem]   = None
        self.ai_system:  Optional[AISystem]       = None
        self.factory:    Optional[EntityFactory]  = None
        self.player_eid: int = 0
        self._last_player_hp: int = 0

        # Voice
        self._detect_voice_mode()
        self.voice = VoiceSession(self._voice_mode)
        self._register_voice_handlers()

        # UI state
        self._inv_sel    = 0
        self._show_inv   = False
        self._show_help  = False
        self._voice_active = False  # typing a voice command
        self._voice_buf    = ""

        self._setup_fsm()
        self._running = True

    # ── Voice detection ───────────────────────────────────────────────────────

    def _detect_voice_mode(self):
        try:
            import speech_recognition as sr
            import pyaudio
            self._voice_mode = VoiceMode.MICROPHONE
        except ImportError:
            self._voice_mode = VoiceMode.KEYBOARD

    # ── FSM ───────────────────────────────────────────────────────────────────

    def _setup_fsm(self):
        f = self.fsm
        f.register(StateID.MAIN_MENU,  "start",      StateID.EXPLORING)
        f.register(StateID.EXPLORING,  "inventory",  StateID.INVENTORY)
        f.register(StateID.EXPLORING,  "pause",      StateID.PAUSED)
        f.register(StateID.EXPLORING,  "die",        StateID.GAME_OVER)
        f.register(StateID.EXPLORING,  "win",        StateID.VICTORY)
        f.register(StateID.INVENTORY,  "close",      StateID.EXPLORING)
        f.register(StateID.PAUSED,     "resume",     StateID.EXPLORING)
        f.register(StateID.GAME_OVER,  "restart",    StateID.MAIN_MENU)
        f.register(StateID.VICTORY,    "restart",    StateID.MAIN_MENU)

        f.on_enter(StateID.GAME_OVER, lambda: self.msg_log.add("You have died!", "danger", bold=True))
        f.on_enter(StateID.INVENTORY, lambda: self.msg_log.add("Inventory opened.", "system"))

    # ── Voice handler registration ─────────────────────────────────────────────

    def _register_voice_handlers(self):
        v = self.voice
        v.register(Intent.START_GAME,      lambda c: self._cmd_start())
        v.register(Intent.MOVE_NORTH,      lambda c: self._move_player(0, -1))
        v.register(Intent.MOVE_SOUTH,      lambda c: self._move_player(0,  1))
        v.register(Intent.MOVE_EAST,       lambda c: self._move_player(1,  0))
        v.register(Intent.MOVE_WEST,       lambda c: self._move_player(-1, 0))
        v.register(Intent.ATTACK,          lambda c: self._attack_nearest())
        v.register(Intent.PICK_UP,         lambda c: self._pick_up())
        v.register(Intent.USE_ITEM,        lambda c: self._use_item(c.params.get("item_index", self._inv_sel)))
        v.register(Intent.EQUIP_ITEM,      lambda c: self._equip_item(c.params.get("item_index", self._inv_sel)))
        v.register(Intent.DROP_ITEM,       lambda c: self._drop_item(c.params.get("item_index", self._inv_sel)))
        v.register(Intent.OPEN_INVENTORY,  lambda c: self._toggle_inventory())
        v.register(Intent.CLOSE_MENU,      lambda c: self._close_menu())
        v.register(Intent.WAIT,            lambda c: self._wait())
        v.register(Intent.LOOK,            lambda c: self._look())
        v.register(Intent.DESCEND,         lambda c: self._descend())
        v.register(Intent.ASCEND,          lambda c: self._ascend())
        v.register(Intent.HELP,            lambda c: self._toggle_help())
        v.register(Intent.QUIT,            lambda c: self._quit())
        v.register(Intent.CAST_SPELL,      lambda c: self._cast_spell(c))
        v.set_fallback(self._voice_fallback)

    # ── Game init ─────────────────────────────────────────────────────────────

    def _cmd_start(self):
        self._start_game(self._seed)
        self.fsm.trigger("start")

    def _start_game(self, seed: int):
        self.rng   = random.Random(seed)
        self._seed = seed
        self.world = World()
        self.renderer.world  = self.world
        self.renderer.particles._active.clear()
        self.msg_log = MessageLog()
        self.renderer.log    = self.msg_log
        self.game_stats      = GameStats()
        self.achievements    = AchievementTracker()

        self.level_mgr  = LevelManager(seed, 70, 36)
        self.combat     = CombatSystem(self.rng)
        self.factory    = EntityFactory(self.world, self.rng)
        self.ai_system  = AISystem(self.world, self.combat, self.rng)

        dungeon = self.level_mgr.current_map
        sx, sy  = dungeon.spawn_point
        self.player_eid = self.factory.create_player(sx, sy)
        self._populate_floor(dungeon)
        self._compute_fov()
        self._last_player_hp = 30

        self.msg_log.add("You descend into darkness. Whisper your commands...", "system", bold=True)
        mode = "🎤 Microphone" if self._voice_mode == VoiceMode.MICROPHONE else "⌨ Keyboard — press ':' to type commands"
        self.msg_log.add(f"Voice mode: {mode}", "info")
        self._show_inv  = False
        self._show_help = False

    def _populate_floor(self, dungeon: DungeonMap):
        pool = self._floor_archetypes(dungeon.floor)
        for x, y in dungeon.enemy_spawns:
            self.factory.create_enemy(x, y, self.rng.choice(pool))
        for x, y in dungeon.item_spawns:
            self.factory.create_item_at(x, y)

    def _floor_archetypes(self, floor: int) -> List[str]:
        tiers = {1: ["rat","goblin"], 2: ["goblin","orc"], 3: ["goblin","orc","orc"],
                 4: ["orc","troll"], 5: ["orc","troll","dragon"]}
        return tiers.get(min(floor, 5), ["orc","troll"])

    # ── Player actions ────────────────────────────────────────────────────────

    def _move_player(self, dx: int, dy: int):
        if self.fsm.current not in (StateID.EXPLORING,):
            return
        pos   = self.world.get_component(self.player_eid, Position)
        stats = self.world.get_component(self.player_eid, Stats)
        se    = self.world.get_component(self.player_eid, StatusEffects)
        if not pos or not stats or not stats.alive:
            return
        if se and se.has(StatusType.FROZEN):
            self.msg_log.add("You are frozen solid!", "warning")
            self._end_turn(); return
        if se and se.has(StatusType.STUNNED):
            se.effects.pop(StatusType.STUNNED, None)
            self.msg_log.add("Stunned! You lose your turn.", "warning")
            self._end_turn(); return

        dungeon = self.level_mgr.current_map
        nx, ny  = pos.x + dx, pos.y + dy

        enemy_at = self._enemy_at(nx, ny)
        if enemy_at:
            self._melee_attack(enemy_at)
            self._end_turn()
            return

        tile = dungeon.tile_at(nx, ny)
        if tile and tile.tile_type == TileType.DOOR_CLOSED:
            dungeon.open_door(nx, ny)
            self.msg_log.add("You open the door.", "info")
            self._end_turn(); return

        if tile and tile.passable:
            pos.x, pos.y = nx, ny
            if tile.tile_type == TileType.WATER:
                self.msg_log.add("Splashing through water...", "info")
            elif tile.tile_type == TileType.STAIRS_DOWN:
                self.msg_log.add("Staircase here. Say 'descend' or press '>'.", "info")
            self._compute_fov()
            self._end_turn()
        else:
            self.msg_log.add("Blocked!", "warning")

    def _enemy_at(self, x: int, y: int) -> Optional[int]:
        for eid, pos, stats, _ in self.world.query(Position, Stats, EnemyTag):
            if pos.x == x and pos.y == y and stats.alive:
                return eid
        return None

    def _melee_attack(self, target_eid: int):
        ps = self.world.get_component(self.player_eid, Stats)
        pe = self.world.get_component(self.player_eid, Equipment)
        px_se = self.world.get_component(self.player_eid, StatusEffects)
        ts = self.world.get_component(target_eid, Stats)
        te = self.world.get_component(target_eid, Equipment)
        t_se = self.world.get_component(target_eid, StatusEffects)
        tn = self.world.get_component(target_eid, Named)
        pn = self.world.get_component(self.player_eid, Named)
        if not ps or not ts:
            return
        ev = self.combat.resolve_attack(ps, pe, ts, te, t_se,
                                        pn.name if pn else "Hero",
                                        tn.name if tn else "Enemy")
        self.game_stats.damage_dealt += ev.damage
        self.msg_log.add(self._fmt_ev(ev, attacker="you"), "danger" if ev.damage > 0 else "info")

        if ev.result == CombatResult.CRITICAL or ev.damage >= 8:
            p_pos = self.world.get_component(self.player_eid, Position)
            t_pos = self.world.get_component(target_eid, Position)
            if p_pos and t_pos:
                mid_x = (p_pos.x + t_pos.x) / 2
                mid_y = (p_pos.y + t_pos.y) / 2
                wx = mid_x * 20 + self.renderer.camera.pixel_x * 0
                wy = mid_y * 20
                self.renderer.particles.emit(
                    (mid_x + 0.5) * 20, (mid_y + 0.5) * 20,
                    15, (220, 60, 60), speed=70, life=0.4, size=3
                )
            self.renderer.camera.shake(3.0, 0.2)

        if not ts.alive:
            etag = self.world.get_component(target_eid, EnemyTag)
            xp = etag.xp_reward if etag else 25
            levelled = ps.add_xp(xp)
            self.game_stats.kills += 1
            self.msg_log.add(f"+{xp} XP!", "success")
            if levelled:
                self.msg_log.add(f"★ LEVEL UP! You are now level {ps.level}! ★", "magic", bold=True)
                self.renderer.particles.emit(
                    (self.world.get_component(self.player_eid, Position).x + 0.5) * 20,
                    (self.world.get_component(self.player_eid, Position).y + 0.5) * 20,
                    40, (220, 200, 60), speed=90, life=0.8, size=4
                )
            self.world.destroy_entity(target_eid)
            self._check_achievements()

    def _attack_nearest(self):
        if self.fsm.current != StateID.EXPLORING:
            return
        p_pos = self.world.get_component(self.player_eid, Position)
        if not p_pos:
            return
        best, best_d = None, 999
        for eid, pos, stats, _ in self.world.query(Position, Stats, EnemyTag):
            if not stats.alive:
                continue
            d = abs(pos.x-p_pos.x) + abs(pos.y-p_pos.y)
            if d < best_d:
                best_d, best = d, eid
        if best and best_d <= 2:
            self._melee_attack(best)
            self._end_turn()
        else:
            self.msg_log.add("No enemy within reach!", "warning")

    def _pick_up(self):
        if self.fsm.current != StateID.EXPLORING:
            return
        p_pos = self.world.get_component(self.player_eid, Position)
        inv   = self.world.get_component(self.player_eid, Inventory)
        if not p_pos or not inv:
            return
        for eid, pos, item, named, _ in self.world.query(Position, Item, Named, ItemTag):
            if pos.x == p_pos.x and pos.y == p_pos.y:
                if not inv.can_carry():
                    self.msg_log.add("Inventory full!", "warning"); return
                inv.add(eid, item, named)
                self.world.remove_component(eid, Position)
                self.msg_log.add(f"Picked up: {named.name}", "success")
                self.game_stats.items_collected += 1
                self._end_turn()
                self._check_achievements()
                return
        self.msg_log.add("Nothing here.", "info")

    def _use_item(self, idx: int):
        inv   = self.world.get_component(self.player_eid, Inventory)
        ps    = self.world.get_component(self.player_eid, Stats)
        p_se  = self.world.get_component(self.player_eid, StatusEffects)
        if not inv or not ps or not (0 <= idx < len(inv.items)):
            self.msg_log.add("No such item.", "warning"); return
        eid, item, named = inv.items[idx]
        if item.itype not in (ItemType.CONSUMABLE, ItemType.SCROLL):
            self.msg_log.add(f"Can't use {named.name}. Try 'equip'.", "warning"); return
        if item.effect.heal:
            h = min(item.effect.heal, ps.max_hp - ps.hp)
            ps.hp += h
            self.msg_log.add(f"Used {named.name}: +{h} HP", "success")
        if item.effect.mana_restore:
            m = min(item.effect.mana_restore, ps.max_mp - ps.mp)
            ps.mp += m
            self.msg_log.add(f"Used {named.name}: +{m} MP", "magic")
        if item.effect.status_apply and p_se:
            p_se.apply(item.effect.status_apply)
            self.msg_log.add(f"{named.name}: applied {item.effect.status_apply.stype.name}!", "magic")
        inv.remove(eid)
        self._end_turn()

    def _equip_item(self, idx: int):
        inv   = self.world.get_component(self.player_eid, Inventory)
        equip = self.world.get_component(self.player_eid, Equipment)
        if not inv or not equip or not (0 <= idx < len(inv.items)):
            self.msg_log.add("No such item.", "warning"); return
        eid, item, named = inv.items[idx]
        if item.equip_slot is None:
            self.msg_log.add(f"{named.name} can't be equipped.", "warning"); return
        equip.slots[item.equip_slot] = (eid, item)
        self.msg_log.add(f"Equipped: {named.name}", "success")
        self._end_turn()

    def _drop_item(self, idx: int):
        inv   = self.world.get_component(self.player_eid, Inventory)
        p_pos = self.world.get_component(self.player_eid, Position)
        if not inv or not p_pos or not (0 <= idx < len(inv.items)):
            self.msg_log.add("No such item.", "warning"); return
        eid, item, named = inv.items[idx]
        inv.remove(eid)
        self.world.add_component(eid, Position(p_pos.x, p_pos.y))
        self.msg_log.add(f"Dropped: {named.name}", "info")
        self._end_turn()

    def _wait(self):
        if self.fsm.current == StateID.EXPLORING:
            self.msg_log.add("You wait...", "info")
            self._end_turn()

    def _look(self):
        p_pos   = self.world.get_component(self.player_eid, Position)
        dungeon = self.level_mgr.current_map
        if not p_pos:
            return
        self.msg_log.add(f"You are at ({p_pos.x},{p_pos.y}), floor {dungeon.floor}.", "info")
        for eid, pos, stats, _ in self.world.query(Position, Stats, EnemyTag):
            tile = dungeon.tile_at(pos.x, pos.y)
            if tile and tile.visible and stats.alive:
                named = self.world.get_component(eid, Named)
                d = int(math.sqrt((pos.x-p_pos.x)**2+(pos.y-p_pos.y)**2))
                self.msg_log.add(f"  - {named.name if named else '?'} ({d}m, {stats.hp}HP)", "danger")

    def _descend(self):
        if self.fsm.current != StateID.EXPLORING:
            return
        pos     = self.world.get_component(self.player_eid, Position)
        dungeon = self.level_mgr.current_map
        tile    = dungeon.tile_at(pos.x, pos.y)
        if tile and tile.tile_type == TileType.STAIRS_DOWN:
            self._do_descend()
        else:
            self.msg_log.add("No staircase here. Find '>' to go down.", "warning")

    def _do_descend(self):
        new_map = self.level_mgr.descend()
        self._populate_floor(new_map)
        p_pos = self.world.get_component(self.player_eid, Position)
        sx, sy = new_map.spawn_point
        p_pos.x, p_pos.y = sx, sy
        self.game_stats.deepest_floor = max(self.game_stats.deepest_floor, new_map.floor)
        self._compute_fov()
        self.msg_log.add(f"You descend to floor {new_map.floor}!", "magic", bold=True)
        self._check_achievements()
        if new_map.floor >= FLOOR_WIN:
            self.fsm.trigger("win")

    def _ascend(self):
        if self.fsm.current != StateID.EXPLORING:
            return
        pos     = self.world.get_component(self.player_eid, Position)
        dungeon = self.level_mgr.current_map
        tile    = dungeon.tile_at(pos.x, pos.y)
        if tile and tile.tile_type == TileType.STAIRS_UP:
            prev = self.level_mgr.ascend()
            if prev:
                p_pos = self.world.get_component(self.player_eid, Position)
                p_pos.x, p_pos.y = prev.exit_point
                self._compute_fov()
                self.msg_log.add(f"You ascend to floor {prev.floor}.", "info")
        else:
            self.msg_log.add("No staircase going up here.", "warning")

    def _cast_spell(self, cmd: ParsedCommand):
        ps = self.world.get_component(self.player_eid, Stats)
        if not ps:
            return
        cost = 5
        if ps.mp < cost:
            self.msg_log.add("Not enough mana!", "warning"); return
        ps.mp -= cost
        text = cmd.raw_text.lower()
        if any(w in text for w in ("ice","freeze","cold","frost")):
            self._spell_ice()
        elif any(w in text for w in ("lightning","thunder","zap","shock","bolt")):
            self._spell_lightning()
        else:
            self._spell_fire()
        self._end_turn()

    def _spell_fire(self):
        p_pos = self.world.get_component(self.player_eid, Position)
        ps    = self.world.get_component(self.player_eid, Stats)
        for eid, pos, stats, _ in self.world.query(Position, Stats, EnemyTag):
            if not stats.alive:
                continue
            d = abs(pos.x-p_pos.x)+abs(pos.y-p_pos.y)
            if d <= 5:
                dmg = 8 + ps.int_mod()*2 + self.rng.randint(0,6)
                stats.hp -= dmg
                se = self.world.get_component(eid, StatusEffects)
                if se:
                    se.apply(StatusEffect(StatusType.BURNING, 3, 2))
                named = self.world.get_component(eid, Named)
                self.msg_log.add(f"🔥 Fireball hits {named.name if named else '?'} for {dmg}!", "danger", bold=True)
                self.renderer.particles.emit(
                    (pos.x+0.5)*20, (pos.y+0.5)*20, 25, (220,80,20), speed=80, life=0.5, size=4
                )
                self.renderer.camera.shake(2.0, 0.2)
                if not stats.alive:
                    self.world.destroy_entity(eid)
                    ps.add_xp(30)
                    self.game_stats.kills += 1
                    self.game_stats.spell_kills += 1
                    self._check_achievements()
                return
        self.msg_log.add("Fireball fizzles — no target nearby.", "magic")

    def _spell_ice(self):
        p_pos = self.world.get_component(self.player_eid, Position)
        ps    = self.world.get_component(self.player_eid, Stats)
        for eid, pos, stats, _ in self.world.query(Position, Stats, EnemyTag):
            if not stats.alive:
                continue
            d = abs(pos.x-p_pos.x)+abs(pos.y-p_pos.y)
            if d <= 6:
                dmg = 6 + ps.int_mod()
                stats.hp -= dmg
                se = self.world.get_component(eid, StatusEffects)
                if se:
                    se.apply(StatusEffect(StatusType.FROZEN, 3, 1))
                named = self.world.get_component(eid, Named)
                self.msg_log.add(f"❄ Ice bolt freezes {named.name if named else '?'} for {dmg}!", "magic", bold=True)
                self.renderer.particles.emit(
                    (pos.x+0.5)*20, (pos.y+0.5)*20, 18, (80,160,220), speed=60, life=0.4, size=3
                )
                if not stats.alive:
                    self.world.destroy_entity(eid)
                    ps.add_xp(25)
                    self.game_stats.kills += 1
                    self.game_stats.spell_kills += 1
                    self._check_achievements()
                return
        self.msg_log.add("Ice bolt — no target.", "magic")

    def _spell_lightning(self):
        p_pos = self.world.get_component(self.player_eid, Position)
        ps    = self.world.get_component(self.player_eid, Stats)
        hit   = 0
        for eid, pos, stats, _ in self.world.query(Position, Stats, EnemyTag):
            if not stats.alive or hit >= 3:
                continue
            d = abs(pos.x-p_pos.x)+abs(pos.y-p_pos.y)
            if d <= 8:
                dmg = 5 + ps.int_mod() + self.rng.randint(1,8)
                stats.hp -= dmg
                hit += 1
                self.renderer.particles.emit(
                    (pos.x+0.5)*20, (pos.y+0.5)*20, 10, (200,220,255), speed=120, life=0.25, gravity=-50, size=2
                )
                if not stats.alive:
                    self.world.destroy_entity(eid)
                    ps.add_xp(25)
                    self.game_stats.kills += 1
                    self.game_stats.spell_kills += 1
                    self._check_achievements()
        if hit:
            self.msg_log.add(f"⚡ Lightning chains through {hit} enemies!", "magic", bold=True)
            self.renderer.camera.shake(2.5, 0.3)
        else:
            self.msg_log.add("Lightning — no targets in range.", "magic")

    def _toggle_inventory(self):
        if self.fsm.current == StateID.EXPLORING:
            self._show_inv = not self._show_inv
            if self._show_inv:
                self.fsm.trigger("inventory")
            else:
                self.fsm.trigger("close")
        elif self.fsm.current == StateID.INVENTORY:
            self._show_inv = False
            self.fsm.trigger("close")

    def _toggle_help(self):
        self._show_help = not self._show_help

    def _close_menu(self):
        self._show_inv  = False
        self._show_help = False
        if self.fsm.current == StateID.INVENTORY:
            self.fsm.trigger("close")

    def _quit(self):
        self._running = False

    # ── Turn management ───────────────────────────────────────────────────────

    def _end_turn(self):
        if not self.level_mgr:
            return
        dungeon = self.level_mgr.current_map
        ps = self.world.get_component(self.player_eid, Stats)

        ai_msgs = self.ai_system.update(dungeon, self.player_eid)
        for m in ai_msgs:
            cat = "danger" if any(w in m.lower() for w in ("hits","kill","critical")) else "warning"
            self.msg_log.add(m, cat)

        p_se = self.world.get_component(self.player_eid, StatusEffects)
        if p_se and ps:
            for m in p_se.tick(ps):
                self.msg_log.add(m, "warning")

        self.world.flush_dead()

        if ps:
            diff = self._last_player_hp - ps.hp
            if diff > 0:
                self.game_stats.damage_taken += diff
                if diff >= 8:
                    self.renderer.camera.shake(2.0, 0.2)
            self._last_player_hp = ps.hp

        self.game_stats.turns += 1

        if ps and not ps.alive:
            self.fsm.trigger("die")

        self._check_achievements()
        self._compute_fov()

    def _compute_fov(self):
        pos = self.world.get_component(self.player_eid, Position)
        if pos and self.level_mgr:
            dungeon = self.level_mgr.current_map
            ps = self.world.get_component(self.player_eid, Stats)
            r  = 8 + (ps.wis_mod() if ps else 0)
            compute_fov(dungeon, (pos.x, pos.y), max(5, r))

    # ── Achievements ──────────────────────────────────────────────────────────

    def _check_achievements(self):
        s  = self.game_stats
        ps = self.world.get_component(self.player_eid, Stats)
        a  = self.achievements
        a.check(Achievement.FIRST_BLOOD, s.kills >= 1)
        a.check(Achievement.FLOOR_3,     s.deepest_floor >= 3)
        a.check(Achievement.FLOOR_WIN,   s.deepest_floor >= FLOOR_WIN)
        a.check(Achievement.VOICE_10,    s.voice_commands >= 10)
        a.check(Achievement.ITEMS_10,    s.items_collected >= 10)
        a.check(Achievement.KILLS_25,    s.kills >= 25)
        a.check(Achievement.SPELL_KILL,  s.spell_kills >= 1)
        if ps:
            a.check(Achievement.LEVEL_5,  ps.level >= 5)
            a.check(Achievement.LEVEL_10, ps.level >= 10)
        for ach in a.pop_new():
            self.msg_log.add(f"★ Achievement unlocked: {ach.value}! ★", "magic", bold=True)

    # ── Save / Load ───────────────────────────────────────────────────────────

    def save(self):
        ps  = self.world.get_component(self.player_eid, Stats)
        pos = self.world.get_component(self.player_eid, Position)
        if not ps or not pos:
            return
        data = {
            "seed": self._seed,
            "floor": self.level_mgr.current_floor if self.level_mgr else 1,
            "px": pos.x, "py": pos.y,
            "hp": ps.hp, "mp": ps.mp, "level": ps.level, "xp": ps.xp,
            "game_stats": {
                "turns": self.game_stats.turns,
                "kills": self.game_stats.kills,
                "deepest_floor": self.game_stats.deepest_floor,
            }
        }
        try:
            with open(SAVE_FILE, "w") as f:
                json.dump(data, f, indent=2)
            self.msg_log.add("Game saved.", "system")
        except Exception as e:
            self.msg_log.add(f"Save failed: {e}", "warning")

    def load(self) -> bool:
        if not os.path.exists(SAVE_FILE):
            self.msg_log.add("No save file found.", "warning")
            return False
        try:
            with open(SAVE_FILE) as f:
                data = json.load(f)
            self._start_game(data["seed"])
            self.fsm.trigger("start")
            target = data.get("floor", 1)
            while self.level_mgr.current_floor < target:
                self._do_descend()
            pos = self.world.get_component(self.player_eid, Position)
            pos.x, pos.y = data["px"], data["py"]
            ps = self.world.get_component(self.player_eid, Stats)
            ps.hp = data["hp"]; ps.mp = data["mp"]
            ps.level = data["level"]; ps.xp = data["xp"]
            gs = data.get("game_stats", {})
            self.game_stats.turns         = gs.get("turns", 0)
            self.game_stats.kills         = gs.get("kills", 0)
            self.game_stats.deepest_floor = gs.get("deepest_floor", 1)
            self._compute_fov()
            self.msg_log.add("Game loaded.", "success")
            return True
        except Exception as e:
            self.msg_log.add(f"Load failed: {e}", "warning")
            return False

    # ── Event processing ─────────────────────────────────────────────────────

    def _process_voice_input_key(self, event: pygame.event.Event):
        """Handle keys while voice text bar is active."""
        if event.key == pygame.K_RETURN or event.key == pygame.K_KP_ENTER:
            text = self._voice_buf.strip()
            self._voice_buf    = ""
            self._voice_active = False
            self.renderer._voice_input_active = False
            if text:
                self._submit_voice(text)
        elif event.key == pygame.K_ESCAPE:
            self._voice_buf    = ""
            self._voice_active = False
            self.renderer._voice_input_active = False
        elif event.key == pygame.K_BACKSPACE:
            self._voice_buf = self._voice_buf[:-1]
            self.renderer._voice_input_text = self._voice_buf
        else:
            if event.unicode and event.unicode.isprintable():
                self._voice_buf += event.unicode
                self.renderer._voice_input_text = self._voice_buf

    def _submit_voice(self, text: str):
        cmd = self.voice.process_text(text)
        self.game_stats.voice_commands += 1
        conf_str = f"{cmd.confidence:.0%}"
        self.msg_log.add(f"[VOICE] '{text}' → {cmd.intent.name} ({conf_str})",
                         "system" if cmd.is_confident else "warning")
        self._check_achievements()

    def _handle_keydown(self, event: pygame.event.Event):
        state = self.fsm.current
        key   = event.key

        # Voice input mode
        if self._voice_active:
            self._process_voice_input_key(event)
            return

        # Activate voice input bar
        if key == pygame.K_COLON or key == pygame.K_SLASH:
            self._voice_active = True
            self.renderer._voice_input_active = True
            self.renderer._voice_input_text   = ""
            self._voice_buf = ""
            return

        # Universal
        if key == pygame.K_F1 or key == pygame.K_QUESTION:
            self._toggle_help(); return
        if key == pygame.K_F5:
            self.save(); return
        if key == pygame.K_F9:
            self.load(); return

        if state == StateID.MAIN_MENU:
            self._cmd_start(); return

        if state in (StateID.GAME_OVER, StateID.VICTORY):
            self.fsm.trigger("restart")
            self._cmd_start(); return

        if self._show_help:
            self._show_help = False; return

        if self._show_inv:
            inv = self.world.get_component(self.player_eid, Inventory)
            n   = len(inv.items) if inv else 0
            if key in (pygame.K_UP, pygame.K_k):
                self._inv_sel = (self._inv_sel - 1) % max(1, n)
            elif key in (pygame.K_DOWN, pygame.K_j):
                self._inv_sel = (self._inv_sel + 1) % max(1, n)
            elif key in (pygame.K_RETURN, pygame.K_u):
                self._use_item(self._inv_sel)
            elif key == pygame.K_e:
                self._equip_item(self._inv_sel)
            elif key == pygame.K_d:
                self._drop_item(self._inv_sel)
            elif key in (pygame.K_ESCAPE, pygame.K_i):
                self._close_menu()
            return

        # Movement
        if key in (pygame.K_UP,    pygame.K_k, pygame.K_w): self._move_player(0, -1)
        elif key in (pygame.K_DOWN,  pygame.K_j, pygame.K_s): self._move_player(0,  1)
        elif key in (pygame.K_RIGHT, pygame.K_l, pygame.K_d): self._move_player(1,  0)
        elif key in (pygame.K_LEFT,  pygame.K_h, pygame.K_a): self._move_player(-1, 0)
        elif key == pygame.K_y: self._move_player(-1,-1)
        elif key == pygame.K_u: self._move_player( 1,-1)
        elif key == pygame.K_b: self._move_player(-1, 1)
        elif key == pygame.K_n: self._move_player( 1, 1)
        elif key in (pygame.K_PERIOD, pygame.K_SPACE): self._wait()
        elif key == pygame.K_g: self._pick_up()
        elif key == pygame.K_i: self._toggle_inventory()
        elif key == pygame.K_a: self._attack_nearest()
        elif key == pygame.K_LESS:    self._ascend()
        elif key == pygame.K_GREATER: self._descend()
        elif key == pygame.K_z: self._submit_voice("cast fire")
        elif key == pygame.K_x: self._submit_voice("cast ice")
        elif key == pygame.K_c: self._submit_voice("cast lightning")
        elif key in (pygame.K_ESCAPE, pygame.K_q): self._quit()

    def _handle_mouse(self, event: pygame.event.Event):
        """Click on minimap to move; click inventory items."""
        pass  # extended in future versions

    # ── Voice fallback ────────────────────────────────────────────────────────

    def _voice_fallback(self, cmd: ParsedCommand):
        if cmd.candidates:
            best = cmd.candidates[0][0].name.replace("_"," ").lower()
            self.msg_log.add(f"Unknown: '{cmd.raw_text}'. Did you mean '{best}'?", "warning")
        else:
            self.msg_log.add(f"Unrecognised command: '{cmd.raw_text}'", "warning")

    def _fmt_ev(self, ev, attacker: str = "Enemy") -> str:
        if ev.result == CombatResult.MISS:
            return f"{'You miss' if attacker=='you' else ev.attacker_name+' misses'}!"
        if ev.result == CombatResult.BLOCKED:
            return f"{'Your attack' if attacker=='you' else ev.attacker_name} is blocked!"
        prefix = "CRITICAL! " if ev.critical else ""
        kill = f" — {ev.defender_name} dies!" if ev.result == CombatResult.KILL else ""
        if attacker == "you":
            return f"{prefix}You deal {ev.damage} to {ev.defender_name}!{kill}"
        return f"{prefix}{ev.attacker_name} hits you for {ev.damage}!{kill}"

    # ── Main loop ─────────────────────────────────────────────────────────────

    def run(self):
        while self._running:
            dt = self.renderer.get_dt()

            # ── Events ────────────────────────────────────────────────────────
            for event in pygame.event.get():
                if event.type == pygame.QUIT:
                    self._running = False
                elif event.type == pygame.KEYDOWN:
                    self._handle_keydown(event)
                elif event.type == pygame.MOUSEBUTTONDOWN:
                    self._handle_mouse(event)
                elif event.type == pygame.VIDEORESIZE:
                    pass  # RESIZABLE flag handles it

            # Poll mic
            if self._voice_mode == VoiceMode.MICROPHONE:
                mic_text = self.voice.poll_mic_input()
                if mic_text:
                    self._submit_voice(mic_text)

            # ── Render ────────────────────────────────────────────────────────
            state = self.fsm.current

            if state == StateID.MAIN_MENU:
                self.renderer.render_title()

            elif state in (StateID.EXPLORING, StateID.INVENTORY, StateID.PAUSED):
                dungeon = self.level_mgr.current_map if self.level_mgr else None
                if dungeon:
                    self.renderer.render(dungeon, self.player_eid, dt)
                    if self._show_inv:
                        self.renderer.render_inventory(self.player_eid, self._inv_sel)
                    if self._show_help:
                        self.renderer.render_help()

            elif state == StateID.GAME_OVER:
                dungeon = self.level_mgr.current_map if self.level_mgr else None
                if dungeon:
                    self.renderer.render(dungeon, self.player_eid, dt)
                ps = self.world.get_component(self.player_eid, Stats)
                score = self.game_stats.score(ps, self.achievements) if ps else 0
                self.renderer.render_game_over(self.player_eid, score)

            elif state == StateID.VICTORY:
                dungeon = self.level_mgr.current_map if self.level_mgr else None
                if dungeon:
                    self.renderer.render(dungeon, self.player_eid, dt)
                ps = self.world.get_component(self.player_eid, Stats)
                score = self.game_stats.score(ps, self.achievements) if ps else 0
                self.renderer.render_victory(score)

            pygame.display.flip()
            self.renderer.tick(60)

        pygame.quit()
