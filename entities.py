"""
entities.py — Game Entities, Combat, AI, and Items
====================================================
Implements:
  • Rich component hierarchy (Position, Stats, AI, Inventory, Equipment…)
  • Behaviour Tree AI: Selector, Sequence, Decorator, Leaf nodes
  • Turn-based combat: hit probability, critical strikes, status effects,
    resistance calculation, XP/levelling (D&D-style formulas)
  • Item system: weapons, armor, consumables, scrolls, cursed items
  • Loot tables with weighted drop sampling (Walker's Alias Method)
  • Status effect manager with tick-based duration
  • EntityFactory with archetype blueprints
"""

from __future__ import annotations
import math
import random
from dataclasses import dataclass, field
from enum import Enum, auto
from typing import Any, Callable, Dict, List, Optional, Tuple

from engine import Component, World, bus

# ─────────────────────────────────────────────────────────────────────────────
# COMPONENTS
# ─────────────────────────────────────────────────────────────────────────────

@dataclass
class Position(Component):
    x: int = 0
    y: int = 0

    def as_tuple(self) -> Tuple[int,int]:
        return (self.x, self.y)

@dataclass
class Renderable(Component):
    glyph:      str = "?"
    color_pair: int = 1          # curses color pair index
    priority:   int = 0          # higher rendered on top

@dataclass
class Named(Component):
    name: str = "Unknown"
    description: str = ""

class StatType(Enum):
    HP = auto(); MAX_HP = auto()
    MP = auto(); MAX_MP = auto()
    STR = auto(); DEX = auto(); CON = auto()
    INT = auto(); WIS = auto(); CHA = auto()
    LEVEL = auto(); XP = auto(); XP_NEXT = auto()
    SPEED = auto(); ARMOR = auto(); DODGE = auto()

@dataclass
class Stats(Component):
    hp: int = 10;     max_hp: int = 10
    mp: int = 5;      max_mp: int = 5
    strength: int = 5; dexterity: int = 5; constitution: int = 5
    intelligence: int = 5; wisdom: int = 5; charisma: int = 5
    level: int = 1;   xp: int = 0;         xp_next: int = 100
    speed: int = 10;  base_armor: int = 0
    alive: bool = True

    def modifier(self, stat: int) -> int:
        return (stat - 10) // 2

    def str_mod(self):  return self.modifier(self.strength)
    def dex_mod(self):  return self.modifier(self.dexterity)
    def con_mod(self):  return self.modifier(self.constitution)
    def int_mod(self):  return self.modifier(self.intelligence)
    def wis_mod(self):  return self.modifier(self.wisdom)

    def xp_threshold(self, lvl: int) -> int:
        return int(100 * (lvl ** 1.5))

    def add_xp(self, amount: int) -> bool:
        """Returns True if levelled up."""
        self.xp += amount
        levelled = False
        while self.xp >= self.xp_next:
            self.xp -= self.xp_next
            self.level += 1
            self.xp_next = self.xp_threshold(self.level)
            self.max_hp  += 5 + self.con_mod()
            self.hp = min(self.hp + 5, self.max_hp)
            self.max_mp  += 2 + self.int_mod()
            self.strength    += 1
            self.dexterity   += 1 if self.level % 2 == 0 else 0
            self.intelligence+= 1 if self.level % 3 == 0 else 0
            levelled = True
            bus.publish("level_up", {"level": self.level})
        return levelled


# ── STATUS EFFECTS ────────────────────────────────────────────────────────────

class StatusType(Enum):
    POISONED  = auto()  # lose hp/turn
    BURNING   = auto()  # lose more hp/turn, -armor
    FROZEN    = auto()  # skip turns
    STUNNED   = auto()  # skip 1 turn
    BLESSED   = auto()  # +hit +dmg
    CURSED    = auto()  # -hit -dmg
    REGEN     = auto()  # gain hp/turn
    INVISIBLE = auto()  # enemies can't target
    HASTE     = auto()  # +speed

STATUS_COLORS = {
    StatusType.POISONED:  6,
    StatusType.BURNING:   3,
    StatusType.FROZEN:    4,
    StatusType.STUNNED:   5,
    StatusType.BLESSED:   7,
    StatusType.CURSED:    2,
    StatusType.REGEN:     2,
    StatusType.INVISIBLE: 4,
    StatusType.HASTE:     3,
}

@dataclass
class StatusEffect:
    stype:     StatusType
    duration:  int       # turns remaining
    power:     int = 1   # magnitude

@dataclass
class StatusEffects(Component):
    effects: Dict[StatusType, StatusEffect] = field(default_factory=dict)

    def apply(self, se: StatusEffect):
        if se.stype in self.effects:
            self.effects[se.stype].duration = max(
                self.effects[se.stype].duration, se.duration)
        else:
            self.effects[se.stype] = se

    def tick(self, stats: "Stats") -> List[str]:
        messages = []
        to_remove = []
        for st, se in self.effects.items():
            se.duration -= 1
            if st == StatusType.POISONED:
                dmg = se.power
                stats.hp = max(0, stats.hp - dmg)
                messages.append(f"Poison: -{dmg}HP")
            elif st == StatusType.BURNING:
                dmg = se.power * 2
                stats.hp = max(0, stats.hp - dmg)
                messages.append(f"Burning: -{dmg}HP")
            elif st == StatusType.REGEN:
                heal = se.power
                stats.hp = min(stats.max_hp, stats.hp + heal)
                messages.append(f"Regen: +{heal}HP")
            if se.duration <= 0:
                to_remove.append(st)
        for st in to_remove:
            del self.effects[st]
        if stats.hp <= 0:
            stats.alive = False
        return messages

    def has(self, st: StatusType) -> bool:
        return st in self.effects and self.effects[st].duration > 0


# ── INVENTORY & ITEMS ─────────────────────────────────────────────────────────

class ItemType(Enum):
    WEAPON     = auto()
    ARMOR      = auto()
    SHIELD     = auto()
    CONSUMABLE = auto()
    SCROLL     = auto()
    RING       = auto()
    KEY        = auto()

class EquipSlot(Enum):
    MAIN_HAND   = "weapon"
    OFF_HAND    = "offhand"
    BODY        = "body"
    HEAD        = "head"
    RING_L      = "ring_l"
    RING_R      = "ring_r"

@dataclass
class ItemEffect:
    stat_mods: Dict[str, int] = field(default_factory=dict)
    status_apply: Optional[StatusEffect] = None
    heal: int = 0
    mana_restore: int = 0
    on_use: Optional[Callable] = field(default=None, repr=False)

@dataclass
class Item(Component):
    itype:       ItemType = ItemType.CONSUMABLE
    equip_slot:  Optional[EquipSlot] = None
    effect:      ItemEffect = field(default_factory=ItemEffect)
    weight:      float = 1.0
    value:       int   = 10
    cursed:      bool  = False
    identified:  bool  = True
    stack_size:  int   = 1
    max_stack:   int   = 1
    damage_dice: Optional[Tuple[int,int]] = None  # (num, sides) e.g. (1,6)
    damage_bonus:int   = 0
    armor_value: int   = 0

@dataclass
class Inventory(Component):
    items:    List[Tuple[int, Item, "Named"]] = field(default_factory=list)  # (eid, item, named)
    capacity: int = 20
    gold:     int = 0

    def can_carry(self) -> bool:
        return len(self.items) < self.capacity

    def add(self, eid: int, item: Item, named: "Named") -> bool:
        if not self.can_carry():
            return False
        self.items.append((eid, item, named))
        return True

    def remove(self, eid: int) -> bool:
        for i, (e, it, n) in enumerate(self.items):
            if e == eid:
                self.items.pop(i)
                return True
        return False

@dataclass
class Equipment(Component):
    slots: Dict[EquipSlot, Optional[Tuple[int, Item]]] = field(default_factory=lambda: {
        slot: None for slot in EquipSlot
    })

    def effective_armor(self) -> int:
        total = 0
        for slot, equipped in self.slots.items():
            if equipped:
                _, item = equipped
                total += item.armor_value
        return total

    def weapon_damage(self, rng: random.Random) -> Tuple[int, int]:
        """Returns (min_dmg, rolled_dmg)."""
        weapon_slot = self.slots.get(EquipSlot.MAIN_HAND)
        if weapon_slot:
            _, item = weapon_slot
            if item.damage_dice:
                n, s = item.damage_dice
                return (n, sum(rng.randint(1,s) for _ in range(n)) + item.damage_bonus)
        return (1, rng.randint(1, 4))  # unarmed


# ── TAGS ──────────────────────────────────────────────────────────────────────

@dataclass
class PlayerTag(Component):
    pass

@dataclass
class EnemyTag(Component):
    archetype: str = "goblin"
    aggro_range: int = 8
    xp_reward:   int = 25
    aggro:       bool = False

@dataclass
class ItemTag(Component):
    pass


# ─────────────────────────────────────────────────────────────────────────────
# BEHAVIOUR TREE
# ─────────────────────────────────────────────────────────────────────────────

class BTStatus(Enum):
    SUCCESS = auto()
    FAILURE = auto()
    RUNNING = auto()

class BTNode:
    def tick(self, ctx: dict) -> BTStatus:
        raise NotImplementedError

class BTSequence(BTNode):
    """AND: runs children left-to-right, fails on first FAILURE."""
    def __init__(self, *children: BTNode):
        self.children = children
    def tick(self, ctx: dict) -> BTStatus:
        for c in self.children:
            s = c.tick(ctx)
            if s != BTStatus.SUCCESS:
                return s
        return BTStatus.SUCCESS

class BTSelector(BTNode):
    """OR: runs children left-to-right, succeeds on first SUCCESS."""
    def __init__(self, *children: BTNode):
        self.children = children
    def tick(self, ctx: dict) -> BTStatus:
        for c in self.children:
            s = c.tick(ctx)
            if s != BTStatus.FAILURE:
                return s
        return BTStatus.FAILURE

class BTInverter(BTNode):
    def __init__(self, child: BTNode):
        self.child = child
    def tick(self, ctx: dict) -> BTStatus:
        s = self.child.tick(ctx)
        if s == BTStatus.SUCCESS: return BTStatus.FAILURE
        if s == BTStatus.FAILURE: return BTStatus.SUCCESS
        return s

class BTAction(BTNode):
    def __init__(self, fn: Callable[[dict], BTStatus]):
        self.fn = fn
    def tick(self, ctx: dict) -> BTStatus:
        return self.fn(ctx)

class BTCondition(BTNode):
    def __init__(self, pred: Callable[[dict], bool]):
        self.pred = pred
    def tick(self, ctx: dict) -> BTStatus:
        return BTStatus.SUCCESS if self.pred(ctx) else BTStatus.FAILURE


def build_enemy_bt() -> BTNode:
    """Constructs the enemy AI behaviour tree."""

    def is_in_aggro_range(ctx: dict) -> bool:
        dist = ctx.get("player_dist", 999)
        aggro = ctx.get("aggro_range", 8)
        return dist <= aggro

    def is_adjacent_to_player(ctx: dict) -> bool:
        return ctx.get("player_dist", 999) <= 1.5

    def is_low_hp(ctx: dict) -> bool:
        stats: Stats = ctx.get("stats")
        return stats is not None and stats.hp < stats.max_hp * 0.25

    def flee_action(ctx: dict) -> BTStatus:
        ctx["action"] = "flee"
        return BTStatus.SUCCESS

    def attack_action(ctx: dict) -> BTStatus:
        ctx["action"] = "attack"
        return BTStatus.SUCCESS

    def chase_action(ctx: dict) -> BTStatus:
        ctx["action"] = "chase"
        return BTStatus.SUCCESS

    def idle_action(ctx: dict) -> BTStatus:
        ctx["action"] = "idle"
        return BTStatus.SUCCESS

    return BTSelector(
        # Flee if low HP
        BTSequence(
            BTCondition(is_low_hp),
            BTCondition(is_in_aggro_range),
            BTAction(flee_action),
        ),
        # Attack if adjacent
        BTSequence(
            BTCondition(is_in_aggro_range),
            BTCondition(is_adjacent_to_player),
            BTAction(attack_action),
        ),
        # Chase if in range
        BTSequence(
            BTCondition(is_in_aggro_range),
            BTAction(chase_action),
        ),
        # Idle wander
        BTAction(idle_action),
    )

ENEMY_BT = build_enemy_bt()


# ─────────────────────────────────────────────────────────────────────────────
# COMBAT ENGINE
# ─────────────────────────────────────────────────────────────────────────────

class CombatResult(Enum):
    HIT       = auto()
    MISS      = auto()
    CRITICAL  = auto()
    BLOCKED   = auto()
    KILL      = auto()

@dataclass
class CombatEvent:
    attacker_name: str
    defender_name: str
    result:        CombatResult
    damage:        int
    critical:      bool = False

class CombatSystem:
    def __init__(self, rng: random.Random):
        self.rng = rng
        self._log: List[CombatEvent] = []

    def resolve_attack(
        self,
        atk_stats: Stats, atk_equip: Optional[Equipment],
        def_stats: Stats, def_equip: Optional[Equipment],
        def_status: Optional[StatusEffects],
        atk_name: str, def_name: str
    ) -> CombatEvent:
        # Hit chance: d20 + DEX mod + level vs armor
        hit_roll = self.rng.randint(1, 20)
        hit_mod  = atk_stats.dex_mod() + atk_stats.level
        armor    = (def_equip.effective_armor() if def_equip else 0) + def_stats.base_armor
        effective_armor = max(0, armor - (def_status.effects[StatusType.BURNING].power
                                          if def_status and def_status.has(StatusType.BURNING) else 0))
        if hit_roll == 1:
            ev = CombatEvent(atk_name, def_name, CombatResult.MISS, 0)
            self._log.append(ev)
            bus.publish("combat", {"type": "miss", "attacker": atk_name, "defender": def_name})
            return ev

        is_crit = (hit_roll == 20)
        if not is_crit and hit_roll + hit_mod <= effective_armor:
            ev = CombatEvent(atk_name, def_name, CombatResult.BLOCKED, 0)
            self._log.append(ev)
            return ev

        # Damage
        min_d, base_dmg = (atk_equip.weapon_damage(self.rng) if atk_equip
                           else (1, self.rng.randint(1,4)))
        dmg = base_dmg + atk_stats.str_mod()
        if is_crit:
            dmg = dmg * 2 + atk_stats.str_mod()
        if def_status and def_status.has(StatusType.BLESSED):
            dmg = max(1, dmg - 2)
        dmg = max(1, dmg)
        def_stats.hp -= dmg
        result = CombatResult.CRITICAL if is_crit else CombatResult.HIT
        if def_stats.hp <= 0:
            def_stats.alive = False
            result = CombatResult.KILL

        ev = CombatEvent(atk_name, def_name, result, dmg, is_crit)
        self._log.append(ev)
        bus.publish("combat", {
            "type": result.name, "attacker": atk_name,
            "defender": def_name, "damage": dmg, "crit": is_crit
        })
        return ev

    def last_events(self, n: int = 10) -> List[CombatEvent]:
        return self._log[-n:]


# ─────────────────────────────────────────────────────────────────────────────
# WALKER'S ALIAS METHOD — O(1) weighted sampling
# ─────────────────────────────────────────────────────────────────────────────

class AliasTable:
    def __init__(self, weights: List[float], items: List[Any]):
        n = len(items)
        assert n == len(weights)
        total = sum(weights)
        probs = [w * n / total for w in weights]
        self._prob  = [0.0] * n
        self._alias = [0]   * n
        self._items = items
        small, large = [], []
        for i, p in enumerate(probs):
            (small if p < 1.0 else large).append(i)
        while small and large:
            s, l = small.pop(), large.pop()
            self._prob[s]  = probs[s]
            self._alias[s] = l
            probs[l] = probs[l] + probs[s] - 1.0
            (small if probs[l] < 1.0 else large).append(l)
        for i in large + small:
            self._prob[i] = 1.0

    def sample(self, rng: random.Random) -> Any:
        i = rng.randint(0, len(self._items)-1)
        return self._items[i] if rng.random() < self._prob[i] else self._items[self._alias[i]]


# ─────────────────────────────────────────────────────────────────────────────
# LOOT TABLES
# ─────────────────────────────────────────────────────────────────────────────

ITEM_BLUEPRINTS: List[Tuple[float, dict]] = [
    (20.0, {"name": "Health Potion",    "itype": ItemType.CONSUMABLE, "effect": ItemEffect(heal=20),   "value": 50,  "glyph": "!", "color": 2}),
    (15.0, {"name": "Mana Potion",      "itype": ItemType.CONSUMABLE, "effect": ItemEffect(mana_restore=15), "value": 40, "glyph": "!", "color": 4}),
    (10.0, {"name": "Short Sword",      "itype": ItemType.WEAPON,     "slot": EquipSlot.MAIN_HAND,    "dice": (1,6), "value": 100, "glyph": "/", "color": 7}),
    (8.0,  {"name": "Dagger",           "itype": ItemType.WEAPON,     "slot": EquipSlot.MAIN_HAND,    "dice": (1,4), "value": 50,  "glyph": "/", "color": 7}),
    (6.0,  {"name": "Leather Armor",    "itype": ItemType.ARMOR,      "slot": EquipSlot.BODY,         "armor": 3,   "value": 80,  "glyph": "[", "color": 3}),
    (4.0,  {"name": "Chain Mail",       "itype": ItemType.ARMOR,      "slot": EquipSlot.BODY,         "armor": 6,   "value": 200, "glyph": "[", "color": 3}),
    (5.0,  {"name": "Scroll of Fire",   "itype": ItemType.SCROLL,
             "effect": ItemEffect(status_apply=StatusEffect(StatusType.BURNING, 5, 3)), "value": 60, "glyph": "?", "color": 3}),
    (3.0,  {"name": "Ring of Regen",    "itype": ItemType.RING,       "slot": EquipSlot.RING_L,
             "effect": ItemEffect(status_apply=StatusEffect(StatusType.REGEN, 999, 2)), "value": 300, "glyph": "°", "color": 2}),
    (2.0,  {"name": "Broad Sword",      "itype": ItemType.WEAPON,     "slot": EquipSlot.MAIN_HAND,    "dice": (2,6), "value": 250, "glyph": "/", "color": 7}),
    (1.0,  {"name": "Holy Shield",      "itype": ItemType.SHIELD,     "slot": EquipSlot.OFF_HAND,     "armor": 4,   "value": 350, "glyph": ")", "color": 4}),
]

def _build_loot_table():
    weights = [w for w,_ in ITEM_BLUEPRINTS]
    blueprints = [bp for _,bp in ITEM_BLUEPRINTS]
    return AliasTable(weights, blueprints)

LOOT_TABLE = _build_loot_table()


# ─────────────────────────────────────────────────────────────────────────────
# ENTITY FACTORY
# ─────────────────────────────────────────────────────────────────────────────

ENEMY_ARCHETYPES = {
    "rat":     {"glyph": "r", "color": 3, "hp":  8, "str": 4, "xp": 10,  "level": 1, "aggro": 6,  "name": "Rat"},
    "goblin":  {"glyph": "g", "color": 2, "hp": 15, "str": 6, "xp": 25,  "level": 2, "aggro": 8,  "name": "Goblin"},
    "orc":     {"glyph": "o", "color": 3, "hp": 30, "str": 9, "xp": 60,  "level": 4, "aggro": 10, "name": "Orc Warrior"},
    "troll":   {"glyph": "T", "color": 2, "hp": 60, "str":13, "xp": 150, "level": 7, "aggro": 12, "name": "Cave Troll"},
    "dragon":  {"glyph": "D", "color": 3, "hp":150, "str":20, "xp": 500, "level":15, "aggro": 15, "name": "Elder Dragon"},
}

class EntityFactory:
    def __init__(self, world: World, rng: random.Random):
        self.world = world
        self.rng   = rng

    def create_player(self, x: int, y: int) -> int:
        stats = Stats(
            hp=30, max_hp=30, mp=15, max_mp=15,
            strength=12, dexterity=12, constitution=12,
            intelligence=10, wisdom=10, charisma=10,
            level=1, xp=0, xp_next=100,
            speed=10
        )
        eid = self.world.create_entity(
            Position(x, y),
            Renderable("@", color_pair=7, priority=10),
            Named("Hero", "A brave adventurer"),
            stats,
            StatusEffects(),
            Inventory(capacity=26),
            Equipment(),
            PlayerTag(),
        )
        # Start with a dagger
        dagger_eid = self._create_item_from_blueprint(ITEM_BLUEPRINTS[3][1], x, y)
        inv = self.world.get_component(eid, Inventory)
        dagger_item = self.world.get_component(dagger_eid, Item)
        dagger_named = self.world.get_component(dagger_eid, Named)
        inv.add(dagger_eid, dagger_item, dagger_named)
        equip = self.world.get_component(eid, Equipment)
        equip.slots[EquipSlot.MAIN_HAND] = (dagger_eid, dagger_item)
        return eid

    def create_enemy(self, x: int, y: int, archetype: str = "goblin") -> int:
        arch = ENEMY_ARCHETYPES.get(archetype, ENEMY_ARCHETYPES["goblin"])
        hp = arch["hp"] + self.rng.randint(-2, 4)
        stats = Stats(
            hp=hp, max_hp=hp, mp=0, max_mp=0,
            strength=arch["str"],
            dexterity=8 + self.rng.randint(0,4),
            constitution=10,
            level=arch["level"]
        )
        return self.world.create_entity(
            Position(x, y),
            Renderable(arch["glyph"], color_pair=arch["color"], priority=5),
            Named(arch["name"]),
            stats,
            StatusEffects(),
            Equipment(),
            EnemyTag(
                archetype=archetype,
                aggro_range=arch["aggro"],
                xp_reward=arch["xp"]
            ),
        )

    def create_item_at(self, x: int, y: int) -> int:
        bp = LOOT_TABLE.sample(self.rng)
        return self._create_item_from_blueprint(bp, x, y)

    def _create_item_from_blueprint(self, bp: dict, x: int, y: int) -> int:
        effect = bp.get("effect", ItemEffect())
        item = Item(
            itype=bp["itype"],
            equip_slot=bp.get("slot"),
            effect=effect,
            value=bp.get("value", 10),
            damage_dice=bp.get("dice"),
            armor_value=bp.get("armor", 0),
        )
        return self.world.create_entity(
            Position(x, y),
            Renderable(bp.get("glyph","?"), color_pair=bp.get("color",7), priority=1),
            Named(bp["name"]),
            item,
            ItemTag(),
        )


# ─────────────────────────────────────────────────────────────────────────────
# SYSTEMS
# ─────────────────────────────────────────────────────────────────────────────

class AISystem:
    """Drives all enemy entities via behaviour trees + pathfinding."""
    def __init__(self, world: World, combat: CombatSystem, rng: random.Random):
        self.world  = world
        self.combat = combat
        self.rng    = rng
        self._path_cache: dict = {}

    def update(self, dungeon_map, player_eid: int):
        from engine import astar
        p_pos = self.world.get_component(player_eid, Position)
        p_stats = self.world.get_component(player_eid, Stats)
        if not p_pos or not p_stats or not p_stats.alive:
            return []
        messages = []
        for eid, pos, stats, etag in self.world.query(Position, Stats, EnemyTag):
            if not stats.alive:
                continue
            dx = p_pos.x - pos.x
            dy = p_pos.y - pos.y
            dist = math.sqrt(dx*dx + dy*dy)
            if dist <= etag.aggro_range:
                etag.aggro = True

            ctx = {
                "player_dist": dist,
                "aggro_range": etag.aggro_range,
                "stats": stats,
                "eid": eid,
            }
            ENEMY_BT.tick(ctx)
            action = ctx.get("action", "idle")

            if action == "attack":
                p_equip  = self.world.get_component(player_eid, Equipment)
                p_status = self.world.get_component(player_eid, StatusEffects)
                e_equip  = self.world.get_component(eid, Equipment)
                en = self.world.get_component(eid, Named)
                pn = self.world.get_component(player_eid, Named)
                ev = self.combat.resolve_attack(
                    stats, e_equip, p_stats, p_equip, p_status,
                    en.name if en else "Enemy",
                    pn.name if pn else "Hero"
                )
                msg = self._format_combat(ev)
                messages.append(msg)

            elif action in ("chase", "flee"):
                target = (p_pos.x, p_pos.y) if action == "chase" else self._flee_target(pos, p_pos)
                path = astar(dungeon_map.is_passable, (pos.x, pos.y), target, max_steps=50)
                if len(path) > 1:
                    nx, ny = path[1]
                    # Check if target tile is passable and not occupied by player
                    if not (nx == p_pos.x and ny == p_pos.y):
                        pos.x, pos.y = nx, ny

            elif action == "idle":
                if self.rng.random() < 0.3:
                    dirs = [(0,1),(0,-1),(1,0),(-1,0)]
                    self.rng.shuffle(dirs)
                    for ddx,ddy in dirs:
                        nx,ny = pos.x+ddx, pos.y+ddy
                        if dungeon_map.is_passable((nx,ny)):
                            pos.x, pos.y = nx, ny
                            break
        return messages

    def _flee_target(self, pos: Position, p_pos: Position) -> Tuple[int,int]:
        dx = pos.x - p_pos.x
        dy = pos.y - p_pos.y
        return (pos.x + dx, pos.y + dy)

    def _format_combat(self, ev: CombatEvent) -> str:
        if ev.result == CombatResult.MISS:
            return f"{ev.attacker_name} misses!"
        if ev.result == CombatResult.BLOCKED:
            return f"{ev.defender_name} blocks the attack!"
        prefix = "CRITICAL! " if ev.critical else ""
        suffix = " KILLED!" if ev.result == CombatResult.KILL else ""
        return f"{prefix}{ev.attacker_name} hits {ev.defender_name} for {ev.damage} dmg!{suffix}"
