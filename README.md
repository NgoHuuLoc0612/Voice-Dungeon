# Voice Dungeon

A voice-controlled, procedurally generated dungeon crawler built in Python with pygame.
Speak commands into your mic or type them — the NLU engine understands natural language.

---

## Installation

**Required (game won't run without this):**
```bat
pip install pygame
```

**Optional (enables real microphone voice input + text-to-speech):**
```bat
pip install SpeechRecognition pyaudio pyttsx3
```

> **pyaudio install failing on Windows?** Try:
> ```bat
> pip install pipwin
> pipwin install pyaudio
> ```

---

## Running the Game

```bat
python main.py                   # Start new game
python main.py --mic             # Enable microphone voice input
python main.py --load            # Load last saved game
python main.py --small           # 800x600 window (low-end PCs)
python main.py --size 1920x1080  # Custom resolution
python main.py --seed 42         # Fixed world seed (same dungeon every time)
python main.py --diag            # Print diagnostics and exit (use if crashing)
```

---

## Troubleshooting — Black Screen / Instant Exit

Run this first to see the actual error:
```bat
python main.py --diag
```

| Problem | Fix |
|---|---|
| Black screen then closes | `python main.py --small` |
| SDL video driver wrong | `set SDL_VIDEODRIVER=windows` then run again |
| pygame too old | `pip install pygame --upgrade` |
| Specific pygame version | `pip install pygame` |
| High-DPI / 4K display | Already fixed in code via `SetProcessDpiAwareness` |
| Still crashing | Run `python main.py --diag` and share the output |

---

## Controls

### Keyboard

| Key | Action |
|---|---|
| `Arrow keys` / `WASD` / `HJKL` | Move (also diagonal: `Y U B N`) |
| `:` or `/` | **Open voice command bar** (type any command) |
| `G` | Pick up item on ground |
| `I` | Open / close inventory |
| `A` | Attack nearest enemy |
| `Z` | Cast Fire spell |
| `X` | Cast Ice spell |
| `C` | Cast Lightning spell |
| `>` | Descend stairs |
| `<` | Ascend stairs |
| `.` or `Space` | Wait one turn |
| `F5` | Save game |
| `F9` | Load game |
| `F1` / `?` | Help screen |
| `Q` / `Esc` | Quit |

### Inventory screen

| Key | Action |
|---|---|
| `↑` / `↓` | Navigate items |
| `Enter` / `U` | Use / consume item |
| `E` | Equip item |
| `D` | Drop item |
| `Esc` / `I` | Close inventory |

---

## Voice Commands

Press `:` in-game to open the command bar, then type any of these.
With `--mic` flag, just speak — no typing needed.

### Movement
```
north / go north / move north / walk north
south / go south
east  / go east
west  / go west
```

### Combat
```
attack
fight
strike
hit
```

### Items
```
pick up
grab
take
use potion
drink health potion
use item 2          (use item by number)
equip sword
wear armor
drop item 3
```

### Magic
```
cast fire
cast ice / cast freeze
cast lightning / cast thunder / zap
```

### Exploration
```
descend / go down
ascend  / go up
look / examine
wait / rest
```

### System
```
inventory / bag
help
save
quit
```

**The NLU engine is fuzzy** — typos and partial words still work.
Examples: `"nort"` → north, `"attck"` → attack, `"fir bolt"` → cast fire,
`"forth"` → north (phoneme correction), `"feel"` → heal (homophone mapping).

---

## Gameplay

### Objective
Descend through **5 floors** of procedurally generated dungeons and reach the bottom to win.

### Combat
Turn-based. Move into an enemy to attack. Uses **D&D-style d20 formulas**:
- Roll d20 + DEX modifier + level vs enemy armour class
- Roll 1 = automatic miss, Roll 20 = critical hit (double damage)
- Strength modifier added to damage rolls
- Armour reduces damage taken

### Stats
| Stat | Effect |
|---|---|
| Strength | Melee damage bonus |
| Dexterity | Hit chance, dodge |
| Constitution | HP per level-up |
| Intelligence | Spell damage, MP |
| Wisdom | Field-of-view radius |

### Status Effects
| Effect | What it does |
|---|---|
| Poisoned | Lose HP each turn |
| Burning | Lose more HP, reduced armour |
| Frozen | Cannot move or attack |
| Stunned | Lose next turn |
| Blessed | Bonus to hit and damage |
| Cursed | Penalty to hit and damage |
| Regen | Recover HP each turn |
| Invisible | Enemies cannot target you |
| Haste | Move faster |

### Enemies (by floor)
| Enemy | Floor | Notes |
|---|---|---|
| Rat | 1 | Weak, fast |
| Goblin | 1–3 | Common, uses flee when low HP |
| Orc | 2–5 | Tough melee fighter |
| Troll | 4–5 | High HP, regenerates |
| Dragon | 5 | Boss-tier, high damage |

### Items
- **Health Potion** — restore HP
- **Mana Potion** — restore MP
- **Dagger** — 1d4 damage weapon
- **Short Sword** — 1d6 damage weapon
- **Broad Sword** — 2d6 damage weapon
- **Leather Armor** — +3 armour class
- **Chain Mail** — +6 armour class
- **Holy Shield** — +4 armour class (off-hand)
- **Ring of Regen** — permanent HP regeneration
- **Scroll of Fire** — apply burning to target

### Spells (costs 5 MP)
| Spell | Key | Range | Effect |
|---|---|---|---|
| Fireball | `Z` | 5 tiles | High damage + burning |
| Ice Bolt  | `X` | 6 tiles | Damage + frozen |
| Lightning | `C` | 8 tiles | Chains to 3 enemies |

### Achievements
| Achievement | Unlock condition |
|---|---|
| First Blood | Kill 1 enemy |
| Spelunker | Reach floor 3 |
| Dungeon Conqueror | Reach floor 5 (win) |
| Veteran | Reach level 5 |
| Champion | Reach level 10 |
| Voice Master | Use 10 voice commands |
| Hoarder | Collect 10 items |
| Slayer | Kill 25 enemies |
| Arcane Slayer | Kill an enemy with a spell |

### Score Formula
```
score = (level × 1000) + (kills × 50) + (spell_kills × 80)
      + (gold × 2) + (deepest_floor × 500)
      + (achievements × 250) - (turns / 10)
```

---

## File Structure

```
voice_dungeon/
├── main.py        —  Entry point, CLI args, crash reporter, Windows fixes
├── engine.py      —  ECS world, EventBus, FSM, pathfinding, game loop
├── world.py       —  Dungeon generation, FoV, fog of war, level manager
├── entities.py    —  Components, AI, combat, items, loot tables
├── voice.py       —  NLU parser, Trie, fuzzy match, mic session
├── renderer.py    —  Pygame rendering, camera, particles, HUD, modals
├── game.py        —  Game orchestrator, event loop, turn management
└── savegame.json  —  Auto-created on save (F5)
```

**Total: ~4,000 lines across 7 files**

---

## Architecture & Algorithms

### engine.py — 426 lines
| Pattern / Theory | Implementation |
|---|---|
| Entity-Component-System (ECS) | `World` class — entities are integer IDs, components stored in type-keyed dicts |
| Observer / Event Bus | `EventBus` singleton with min-heap priority queue and thread-safe dispatch |
| Finite State Machine | `GameFSM` with transition guards, callbacks, and history stack |
| Object Pool | Dead entities recycled into `deque` pool, reused on next `create_entity` |
| Command Pattern | `CommandManager` with undo/redo stack (max 50 history) |
| Fixed-Timestep Loop | `GameLoop` accumulator pattern — update at 20 TPS, render uncapped |
| Spatial Hash | `SpatialHash` — O(1) broadphase collision queries by grid cell |
| A\* Pathfinding | `astar()` — min-heap open set, Manhattan heuristic, 500-step limit |
| Dijkstra Flood Fill | `dijkstra_flood()` — used for AI threat maps and retreat pathing |

### world.py — 410 lines
| Pattern / Theory | Implementation |
|---|---|
| BSP Dungeon Generation | `BSPNode` tree splits space recursively, carves rooms in leaves |
| Cellular Automata | Post-BSP smoothing pass fills isolated wall cells surrounded by 6+ floors |
| Recursive Shadowcasting | `compute_fov()` — 8-octant permissive FoV, updates `tile.visible` per tile |
| Fog of War | `tile.explored` persists between FoV updates; dim rendering for explored-but-dark |
| Multi-floor Level Manager | `LevelManager` caches maps by floor, seed-based (`seed ^ floor * 0xDEADBEEF`) |

### entities.py — 695 lines
| Pattern / Theory | Implementation |
|---|---|
| Component Hierarchy | `Position`, `Renderable`, `Named`, `Stats`, `StatusEffects`, `Inventory`, `Equipment` |
| Behaviour Tree AI | `BTSelector`, `BTSequence`, `BTInverter`, `BTAction`, `BTCondition` nodes |
| D&D Combat Formula | d20 hit roll vs AC, strength/dex modifiers, critical on nat-20, resist on nat-1 |
| Status Effect System | Tick-based duration; `StatusEffects.tick()` applies DoT and removes expired |
| Walker's Alias Method | `AliasTable` — O(1) weighted random sampling for loot drops |
| Entity Factory | `EntityFactory` creates players, enemies (5 archetypes), items from blueprints |

### voice.py — 452 lines
| Pattern / Theory | Implementation |
|---|---|
| Trie Vocabulary | `CommandTrie` with DFS traversal for fuzzy candidate collection |
| Levenshtein Distance | `levenshtein()` — dynamic programming edit distance for fuzzy matching |
| Phoneme Normalisation | `normalize_phonemes()` — maps homophones ("forth"→"north", "feel"→"heal") |
| Token-Bag NLU | `GRAMMAR_RULES` — TF-IDF-style token scoring with required and bonus token groups |
| 3-Stage Ensemble Parser | Trie (60%) + Grammar (40%) combined, max confidence wins |
| Intent Extraction | 21 intents: movement, combat, items, spells, UI, system |
| Mic Session | `VoiceSession` — background thread, Google STT via `SpeechRecognition` |
| TTS Feedback | `pyttsx3` speaks confirmations when available |

### renderer.py — 970 lines
| Pattern / Theory | Implementation |
|---|---|
| Layered Pipeline | Tiles → entities → particles → HUD → sidebar → log → modals |
| Particle System | Object pool (`ParticleSystem`) — blood, sparks, level-up bursts with gravity |
| Sub-pixel Camera | Smooth damp lerp, clamped to map bounds, screen-shake via random offset |
| Animated Tiles | Water/lava colour sine-wave interpolation per frame |
| Glyph Cache | `_glyph_cache` dict — pre-rendered `pygame.Surface` per (char, color, bold) |
| Minimap | Pixel-per-N-tiles downscale with FoW distinction and enemy dots |
| Modal System | Inventory grid, help overlay, game-over/victory screens with backdrop |
| Gradient Bars | HP bar colour interpolates low→mid→high based on percentage |

### game.py — 909 lines
| Pattern / Theory | Implementation |
|---|---|
| FSM Orchestration | 8 states: MAIN\_MENU → EXPLORING ↔ INVENTORY, COMBAT → GAME\_OVER / VICTORY |
| Turn Management | Player action → AI tick → status tick → death check → FoV recompute |
| Difficulty Scaling | Enemy archetype pools per floor (rat/goblin → orc/troll → dragon) |
| Achievement Tracker | 9 achievements checked after every turn via `AchievementTracker.check()` |
| JSON Save/Load | Full game snapshot: seed, floor, position, HP/MP, level, XP, kill counts |
| Score Formula | Weighted: level, kills, spell kills, gold, floor depth, achievements, turns |

---

## Requirements Summary

| Package | Required | Purpose |
|---|---|---|
| `pygame` | **Yes** | Window, rendering, input |
| `SpeechRecognition` | No | Microphone STT (Google API) |
| `pyaudio` | No | Microphone audio capture |
| `pyttsx3` | No | Text-to-speech responses |

Python 3.8 or higher required.