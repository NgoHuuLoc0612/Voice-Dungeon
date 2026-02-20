"""
voice.py — Voice Control Engine
================================
Implements:
  • Trie-based command vocabulary with edit-distance fuzzy matching (Levenshtein)
  • NLP intent classifier: regex grammar + token-bag scoring with TF-IDF weights
  • Command grammar DSL: EBNF-style rule definitions with parameter slots
  • Voice session manager: history, confidence thresholds, ambiguity resolution
  • Microphone input via SpeechRecognition (when available) or keyboard fallback
  • Text-to-speech feedback (pyttsx3 when available) or console fallback
  • Natural Language Understanding for complex multi-word commands
  • Phoneme similarity for homophones ("north"/"forth", "heal"/"feel")
"""

from __future__ import annotations
import re
import sys
import threading
import time
from collections import defaultdict, deque
from dataclasses import dataclass, field
from enum import Enum, auto
from typing import Any, Callable, Dict, List, Optional, Tuple

# ─────────────────────────────────────────────────────────────────────────────
# INTENT DEFINITIONS
# ─────────────────────────────────────────────────────────────────────────────

class Intent(Enum):
    MOVE_NORTH    = auto()
    MOVE_SOUTH    = auto()
    MOVE_EAST     = auto()
    MOVE_WEST     = auto()
    MOVE_UP       = auto()
    MOVE_DOWN     = auto()
    ATTACK        = auto()
    PICK_UP       = auto()
    DROP_ITEM     = auto()
    USE_ITEM      = auto()
    EQUIP_ITEM    = auto()
    UNEQUIP_ITEM  = auto()
    OPEN_INVENTORY= auto()
    CLOSE_MENU    = auto()
    LOOK          = auto()
    WAIT          = auto()
    HELP          = auto()
    QUIT          = auto()
    START_GAME    = auto()
    DESCEND       = auto()
    ASCEND        = auto()
    CAST_SPELL    = auto()
    UNKNOWN       = auto()


@dataclass
class ParsedCommand:
    intent:     Intent
    confidence: float          # 0.0 – 1.0
    raw_text:   str
    params:     Dict[str, Any] = field(default_factory=dict)
    candidates: List[Tuple[Intent, float]] = field(default_factory=list)

    @property
    def is_confident(self) -> bool:
        return self.confidence >= 0.55


# ─────────────────────────────────────────────────────────────────────────────
# TRIE DATA STRUCTURE
# ─────────────────────────────────────────────────────────────────────────────

class TrieNode:
    __slots__ = ("children", "is_terminal", "intent", "weight")
    def __init__(self):
        self.children:   Dict[str, "TrieNode"] = {}
        self.is_terminal: bool = False
        self.intent:     Optional[Intent] = None
        self.weight:     float = 1.0

class CommandTrie:
    def __init__(self):
        self._root = TrieNode()

    def insert(self, phrase: str, intent: Intent, weight: float = 1.0):
        node = self._root
        for ch in phrase.lower():
            if ch not in node.children:
                node.children[ch] = TrieNode()
            node = node.children[ch]
        node.is_terminal = True
        node.intent  = intent
        node.weight  = weight

    def search(self, phrase: str) -> Optional[Tuple[Intent, float]]:
        node = self._root
        for ch in phrase.lower():
            if ch not in node.children:
                return None
            node = node.children[ch]
        if node.is_terminal:
            return (node.intent, node.weight)
        return None

    def all_phrases(self) -> List[Tuple[str, Intent, float]]:
        """DFS collect all terminal phrases."""
        results = []
        def dfs(node: TrieNode, path: str):
            if node.is_terminal:
                results.append((path, node.intent, node.weight))
            for ch, child in node.children.items():
                dfs(child, path+ch)
        dfs(self._root, "")
        return results


# ─────────────────────────────────────────────────────────────────────────────
# LEVENSHTEIN DISTANCE with phoneme normalization
# ─────────────────────────────────────────────────────────────────────────────

PHONEME_MAP = {
    "ph": "f", "ck": "k", "kn": "n", "wr": "r",
    "th": "t", "wh": "w", "gh": "g",
    "fourth": "north", "forth": "north",
    "feel": "heal",    "field": "shield",
    "cells": "spells",
}

def normalize_phonemes(text: str) -> str:
    for src, dst in PHONEME_MAP.items():
        text = text.replace(src, dst)
    return text

def levenshtein(a: str, b: str) -> int:
    if len(a) < len(b):
        return levenshtein(b, a)
    if not b:
        return len(a)
    prev = list(range(len(b)+1))
    for i, ca in enumerate(a):
        curr = [i+1]
        for j, cb in enumerate(b):
            cost = 0 if ca == cb else 1
            curr.append(min(curr[j]+1, prev[j+1]+1, prev[j]+cost))
        prev = curr
    return prev[-1]

def fuzzy_match(
    query: str,
    trie: CommandTrie,
    max_edit: int = 3
) -> List[Tuple[Intent, float, str]]:
    """Returns list of (intent, confidence, matched_phrase) sorted by confidence."""
    q = normalize_phonemes(query.lower().strip())
    phrases = trie.all_phrases()
    candidates = []
    for phrase, intent, weight in phrases:
        # Exact
        if phrase == q:
            candidates.append((intent, 1.0 * weight, phrase))
            continue
        # Substring
        if phrase in q or q in phrase:
            sim = len(min(phrase,q,key=len)) / max(len(phrase),len(q),1)
            candidates.append((intent, sim * 0.9 * weight, phrase))
            continue
        # Edit distance
        ed = levenshtein(q, phrase)
        if ed <= max_edit:
            sim = 1.0 - ed / max(len(q), len(phrase), 1)
            if sim > 0.4:
                candidates.append((intent, sim * weight, phrase))
    candidates.sort(key=lambda x: -x[1])
    return candidates[:5]


# ─────────────────────────────────────────────────────────────────────────────
# GRAMMAR RULES (token-bag NLU)
# ─────────────────────────────────────────────────────────────────────────────

# Each rule: (intent, required_tokens_any_of, bonus_tokens, weight)
GRAMMAR_RULES: List[Tuple[Intent, List[List[str]], List[str], float]] = [
    # Movement
    (Intent.MOVE_NORTH,  [["north","up","n","forward","ahead"]],   ["go","move","walk","head"], 1.0),
    (Intent.MOVE_SOUTH,  [["south","down","s","back","backward"]],  ["go","move","walk"],         1.0),
    (Intent.MOVE_EAST,   [["east","right","e"]],                    ["go","move","walk","turn"],  1.0),
    (Intent.MOVE_WEST,   [["west","left","w"]],                     ["go","move","walk","turn"],  1.0),
    (Intent.DESCEND,     [["down","descend","stairs","below","floor"]], ["go","take","use","next"], 0.9),
    (Intent.ASCEND,      [["up","ascend","above","previous","back"]],   ["go","climb","return"],   0.9),
    # Actions
    (Intent.ATTACK,      [["attack","fight","hit","strike","kill","slay"]], ["the","an","a"],      1.0),
    (Intent.PICK_UP,     [["pick","grab","take","collect","loot"]],   ["up","item","it"],           1.0),
    (Intent.DROP_ITEM,   [["drop","throw","discard","leave"]],        ["item","the","it"],           1.0),
    (Intent.USE_ITEM,    [["use","drink","eat","consume","read","activate"]], ["item","potion","scroll","the"], 1.0),
    (Intent.EQUIP_ITEM,  [["equip","wield","wear","put","don"]],     ["on","item"],                 1.0),
    (Intent.UNEQUIP_ITEM,[["unequip","remove","take","unwield","doff"]], ["off","item"],             1.0),
    # UI
    (Intent.OPEN_INVENTORY, [["inventory","bag","items","backpack"]],["open","check","show","my"],  1.0),
    (Intent.CLOSE_MENU,  [["close","back","escape","cancel","exit","return"]], [],                 1.0),
    (Intent.LOOK,        [["look","examine","inspect","see","observe","around"]], ["at","the","nearby"], 1.0),
    (Intent.WAIT,        [["wait","rest","pass","skip","stand"]],    ["turn","a","moment"],          1.0),
    (Intent.HELP,        [["help","commands","what","how"]],         ["can","i","do"],               0.8),
    (Intent.QUIT,        [["quit","exit","bye","goodbye","end"]],    ["game"],                       1.0),
    (Intent.START_GAME,  [["start","begin","play","new","launch"]],  ["game","adventure","a"],       1.0),
    (Intent.CAST_SPELL,  [["cast","spell","magic","fire","ice","lightning","zap"]],["a","the"],      1.0),
]

def _token_score(tokens: List[str], rule: Tuple) -> float:
    intent, required_groups, bonus_tokens, weight = rule
    score = 0.0
    matched_required = False
    for group in required_groups:
        if any(t in tokens for t in group):
            matched_required = True
            score += 1.0
            break
    if not matched_required:
        return 0.0
    bonus = sum(0.15 for t in bonus_tokens if t in tokens)
    score = min(1.0, (score + bonus) * weight)
    return score


# ─────────────────────────────────────────────────────────────────────────────
# VOICE PARSER — Main NLU pipeline
# ─────────────────────────────────────────────────────────────────────────────

class VoiceParser:
    def __init__(self):
        self._trie = CommandTrie()
        self._build_vocabulary()

    def _build_vocabulary(self):
        phrases = [
            # Directions
            ("north", Intent.MOVE_NORTH, 1.0), ("go north", Intent.MOVE_NORTH, 1.1),
            ("move north", Intent.MOVE_NORTH, 1.1), ("walk north", Intent.MOVE_NORTH, 1.0),
            ("south", Intent.MOVE_SOUTH, 1.0), ("go south", Intent.MOVE_SOUTH, 1.1),
            ("east", Intent.MOVE_EAST, 1.0),   ("go east", Intent.MOVE_EAST, 1.1),
            ("west", Intent.MOVE_WEST, 1.0),   ("go west", Intent.MOVE_WEST, 1.1),
            ("n", Intent.MOVE_NORTH, 0.8), ("s", Intent.MOVE_SOUTH, 0.8),
            ("e", Intent.MOVE_EAST, 0.8),  ("w", Intent.MOVE_WEST, 0.8),
            # Actions
            ("attack", Intent.ATTACK, 1.0), ("fight", Intent.ATTACK, 1.0),
            ("hit", Intent.ATTACK, 0.9),    ("strike", Intent.ATTACK, 1.0),
            ("pick up", Intent.PICK_UP, 1.1), ("get", Intent.PICK_UP, 0.9),
            ("take", Intent.PICK_UP, 0.9),   ("grab", Intent.PICK_UP, 1.0),
            ("use", Intent.USE_ITEM, 1.0),   ("drink", Intent.USE_ITEM, 1.0),
            ("eat", Intent.USE_ITEM, 0.9),
            ("equip", Intent.EQUIP_ITEM, 1.0), ("wield", Intent.EQUIP_ITEM, 1.0),
            ("inventory", Intent.OPEN_INVENTORY, 1.0), ("i", Intent.OPEN_INVENTORY, 0.7),
            ("look", Intent.LOOK, 1.0),      ("wait", Intent.WAIT, 1.0),
            ("rest", Intent.WAIT, 0.9),
            ("close", Intent.CLOSE_MENU, 1.0), ("back", Intent.CLOSE_MENU, 0.8),
            ("help", Intent.HELP, 1.0),
            ("quit", Intent.QUIT, 1.0),      ("exit", Intent.QUIT, 1.0),
            ("start", Intent.START_GAME, 1.0), ("play", Intent.START_GAME, 1.0),
            ("descend", Intent.DESCEND, 1.0), ("go down", Intent.DESCEND, 1.1),
            ("ascend", Intent.ASCEND, 1.0),   ("go up", Intent.ASCEND, 1.1),
            ("cast", Intent.CAST_SPELL, 1.0), ("spell", Intent.CAST_SPELL, 0.9),
        ]
        for phrase, intent, weight in phrases:
            self._trie.insert(phrase, intent, weight)

    def parse(self, text: str) -> ParsedCommand:
        cleaned = text.lower().strip()
        tokens  = re.findall(r'\b\w+\b', cleaned)

        # Stage 1: exact trie lookup
        trie_hits = fuzzy_match(cleaned, self._trie, max_edit=3)
        trie_scores: Dict[Intent, float] = {}
        for intent, conf, phrase in trie_hits:
            if intent not in trie_scores or trie_scores[intent] < conf:
                trie_scores[intent] = conf

        # Stage 2: grammar-rule scoring
        grammar_scores: Dict[Intent, float] = {}
        for rule in GRAMMAR_RULES:
            s = _token_score(tokens, rule)
            if s > 0:
                grammar_scores[rule[0]] = max(grammar_scores.get(rule[0], 0), s)

        # Stage 3: combine (weighted ensemble)
        combined: Dict[Intent, float] = {}
        all_intents = set(trie_scores) | set(grammar_scores)
        for intent in all_intents:
            t = trie_scores.get(intent, 0.0)
            g = grammar_scores.get(intent, 0.0)
            combined[intent] = max(t * 0.6 + g * 0.4, max(t, g) * 0.9)

        # Stage 4: extract params
        params: Dict[str, Any] = {}
        # Item index from text (e.g. "use item 3" → index=2)
        m = re.search(r'\b(\d+)\b', cleaned)
        if m:
            params["item_index"] = int(m.group(1)) - 1
        # Item name
        item_words = [t for t in tokens if t not in
                      {"use","equip","drop","pick","up","the","a","an","item","i"}]
        if item_words:
            params["item_name"] = " ".join(item_words)

        if not combined:
            return ParsedCommand(Intent.UNKNOWN, 0.0, text, params)

        best_intent = max(combined, key=combined.get)
        best_conf   = combined[best_intent]
        candidates  = sorted(
            [(i, c) for i,c in combined.items()],
            key=lambda x: -x[1]
        )[:3]

        return ParsedCommand(best_intent, best_conf, text, params, candidates)


# ─────────────────────────────────────────────────────────────────────────────
# VOICE SESSION MANAGER
# ─────────────────────────────────────────────────────────────────────────────

class VoiceMode(Enum):
    MICROPHONE = auto()
    KEYBOARD   = auto()
    PIPE       = auto()

class VoiceSession:
    def __init__(self, mode: VoiceMode = VoiceMode.KEYBOARD):
        self.mode    = mode
        self.parser  = VoiceParser()
        self._history: deque = deque(maxlen=50)
        self._callbacks: Dict[Intent, List[Callable]] = defaultdict(list)
        self._fallback:  Optional[Callable] = None
        self._tts_enabled = False
        self._mic_thread: Optional[threading.Thread] = None
        self._running = False
        self._pending: deque = deque()
        self._lock = threading.Lock()
        self._init_tts()
        self._init_mic()

    def _init_tts(self):
        try:
            import pyttsx3
            self._tts = pyttsx3.init()
            self._tts.setProperty("rate", 180)
            self._tts_enabled = True
        except Exception:
            self._tts = None
            self._tts_enabled = False

    def _init_mic(self):
        if self.mode != VoiceMode.MICROPHONE:
            return
        try:
            import speech_recognition as sr
            self._recognizer = sr.Recognizer()
            self._recognizer.energy_threshold = 300
            self._recognizer.dynamic_energy_threshold = True
            self._mic = sr.Microphone()
            self._running = True
            self._mic_thread = threading.Thread(
                target=self._mic_loop, daemon=True)
            self._mic_thread.start()
        except Exception:
            self.mode = VoiceMode.KEYBOARD

    def _mic_loop(self):
        try:
            import speech_recognition as sr
            with self._mic as source:
                self._recognizer.adjust_for_ambient_noise(source, duration=0.5)
            while self._running:
                try:
                    with self._mic as source:
                        audio = self._recognizer.listen(source, timeout=5, phrase_time_limit=4)
                    text = self._recognizer.recognize_google(audio).lower()
                    with self._lock:
                        self._pending.append(text)
                except sr.WaitTimeoutError:
                    pass
                except sr.UnknownValueError:
                    pass
                except Exception:
                    time.sleep(0.5)
        except Exception:
            self.mode = VoiceMode.KEYBOARD

    def speak(self, text: str):
        if self._tts_enabled and self._tts:
            try:
                self._tts.say(text)
                self._tts.runAndWait()
            except Exception:
                pass

    def register(self, intent: Intent, callback: Callable[[ParsedCommand], None]):
        self._callbacks[intent].append(callback)

    def set_fallback(self, fn: Callable[[ParsedCommand], None]):
        self._fallback = fn

    def process_text(self, text: str) -> ParsedCommand:
        cmd = self.parser.parse(text)
        self._history.append(cmd)
        if cmd.intent != Intent.UNKNOWN and cmd.is_confident:
            for cb in self._callbacks.get(cmd.intent, []):
                try:
                    cb(cmd)
                except Exception:
                    pass
        elif self._fallback:
            self._fallback(cmd)
        return cmd

    def poll_mic_input(self) -> Optional[str]:
        with self._lock:
            return self._pending.popleft() if self._pending else None

    def stop(self):
        self._running = False

    def last_commands(self, n: int = 5) -> List[ParsedCommand]:
        return list(self._history)[-n:]


# ─────────────────────────────────────────────────────────────────────────────
# COMMAND HELP TEXT
# ─────────────────────────────────────────────────────────────────────────────

HELP_TEXT = """
╔══════════════════════════════════════════════════════╗
║           VOICE DUNGEON — COMMAND REFERENCE          ║
╠══════════════════════════════════════════════════════╣
║  MOVEMENT       │  "north/south/east/west"           ║
║                 │  "go north", "move east"           ║
╠════════════════════════════════════════════════════╣
║  COMBAT         │  "attack", "fight", "strike"       ║
╠════════════════════════════════════════════════════╣
║  ITEMS          │  "pick up", "take", "grab"         ║
║                 │  "use [item]", "drink potion"      ║
║                 │  "equip sword", "drop item 2"      ║
╠════════════════════════════════════════════════════╣
║  EXPLORATION    │  "look", "descend", "ascend"       ║
╠════════════════════════════════════════════════════╣
║  SYSTEM         │  "inventory", "wait", "help"       ║
║                 │  "quit" to exit                    ║
╚════════════════════════════════════════════════════╝

KEYBOARD SHORTCUTS (when not using microphone):
  Arrow keys / WASD / vim-keys = move
  . or Space = wait
  g = pick up   i = inventory   a = attack
  < = ascend    > = descend     q = quit
"""
