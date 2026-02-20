#!/usr/bin/env python3
"""
main.py — Voice Dungeon Entry Point (Windows / Mac / Linux)
============================================================
Requirements:
  pip install pygame

Optional (real microphone voice + TTS):
  pip install SpeechRecognition pyaudio pyttsx3

Usage:
  python main.py              — New game
  python main.py --load       — Load last save
  python main.py --seed 42    — Fixed world seed
  python main.py --mic        — Force microphone mode
  python main.py --size 800x600 — Smaller window
  python main.py --small      — 800x600 (low-end PC)
  python main.py --diag       — Print diagnostics and exit
"""

import sys
import os
import argparse
import traceback

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def check_deps():
    errors = []
    if sys.version_info < (3, 8):
        errors.append(f"Python 3.8+ required. You have {sys.version}")
    try:
        import pygame
        print(f"[OK] pygame {pygame.version.ver}")
    except ImportError:
        errors.append(
            "pygame is NOT installed.\n"
            "  Fix: pip install pygame"
        )
    if errors:
        print("\n" + "="*60)
        print("MISSING REQUIREMENTS:")
        for e in errors:
            print(f"  X {e}")
        print("="*60)
        input("Press Enter to exit...")
        sys.exit(1)

    for mod, pkg, desc in [
        ("speech_recognition", "SpeechRecognition", "microphone voice input"),
        ("pyaudio",            "pyaudio",           "microphone audio"),
        ("pyttsx3",            "pyttsx3",           "text-to-speech"),
    ]:
        try:
            __import__(mod)
            print(f"[OK] {pkg} ({desc})")
        except ImportError:
            print(f"[--] {pkg} not installed — {desc} disabled")


def run_diagnostics():
    print("\n" + "="*60)
    print("VOICE DUNGEON — DIAGNOSTIC REPORT")
    print("="*60)
    print(f"Python : {sys.version}")
    print(f"OS     : {sys.platform}")
    print(f"Folder : {os.path.dirname(os.path.abspath(__file__))}")
    try:
        import pygame
        pygame.init()
        info = pygame.display.Info()
        print(f"Screen : {info.current_w}x{info.current_h}")
        print(f"pygame : {pygame.version.ver}")
        pygame.quit()
    except Exception as e:
        print(f"pygame : ERROR — {e}")
    print()
    for mod in ["engine", "world", "entities", "voice", "renderer", "game"]:
        try:
            __import__(mod)
            print(f"[OK]   {mod}.py")
        except Exception as e:
            print(f"[FAIL] {mod}.py — {e}")
    print("="*60)
    input("\nPress Enter to exit...")


def fix_windows_display():
    if sys.platform == "win32":
        # Force correct SDL video driver — fixes black window on some Windows setups
        os.environ.setdefault("SDL_VIDEODRIVER", "windows")
        # Fix high-DPI blurry window
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass


def parse_args():
    p = argparse.ArgumentParser(description="Voice Dungeon")
    p.add_argument("--load",  action="store_true")
    p.add_argument("--mic",   action="store_true")
    p.add_argument("--seed",  type=int, default=None)
    p.add_argument("--size",  type=str, default=None, help="WxH e.g. 1280x800")
    p.add_argument("--small", action="store_true",    help="800x600 window")
    p.add_argument("--diag",  action="store_true",    help="Diagnostics")
    return p.parse_args()


def main():
    args = parse_args()

    if args.diag:
        run_diagnostics()
        return

    print("Starting Voice Dungeon...")
    check_deps()
    fix_windows_display()

    # Apply window size before Game() creates the window
    sw, sh = 1280, 800
    if args.small:
        sw, sh = 800, 600
    elif args.size:
        try:
            sw, sh = map(int, args.size.lower().split("x"))
        except Exception:
            print(f"[WARN] Invalid --size '{args.size}', using 1280x800")

    try:
        import renderer as rmod
        import game as gmod
        rmod.SCREEN_W = gmod.SCREEN_W = sw
        rmod.SCREEN_H = gmod.SCREEN_H = sh

        from game import Game
        from voice import VoiceMode, VoiceSession

        g = Game()

        if args.seed is not None:
            g._seed = args.seed

        if args.mic:
            g._voice_mode = VoiceMode.MICROPHONE
            g.voice = VoiceSession(VoiceMode.MICROPHONE)
            g._register_voice_handlers()
            print("[MIC] Microphone mode enabled")

        if args.load:
            g.load()

        print("Opening game window...")
        g.run()

    except Exception:
        print("\n" + "="*60)
        print("CRASH — Full error details:")
        print("="*60)
        traceback.print_exc()
        print("="*60)
        print("\nTroubleshooting steps:")
        print("  1. python main.py --diag      (see what is broken)")
        print("  2. python main.py --small     (try smaller window)")
        print("  3. pip install pygame --upgrade")
        print("  4. pip install pygame  (try stable version)")
        input("\nPress Enter to exit...")
        sys.exit(1)


if __name__ == "__main__":
    main()
