"""The user's choices that outlive a login: $XDG_CONFIG_HOME/protonpass-tray/settings.json.

One choice so far, `hold_through_screen_lock`: whether a hold goes on while the desktop's
screen is locked (see hold.py). It is off unless the user turns it on, because with it on the
session stays open behind the lock screen while nobody is at the keyboard.

The faces read the choice from state.json, where `set_hold_through_screen_lock` and every
round of a hold copy it, so they keep reading one file. A missing or unreadable settings file
means every choice is at its default.
"""

from __future__ import annotations

import json
import os
from dataclasses import replace
from pathlib import Path

from . import state


def _path() -> Path:
    config = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(config) / "protonpass-tray" / "settings.json"


def _load() -> dict:
    try:
        raw = json.loads(_path().read_text())
    except (OSError, ValueError):
        return {}
    return raw if isinstance(raw, dict) else {}


def hold_through_screen_lock() -> bool:
    return _load().get("hold_through_screen_lock") is True


def set_hold_through_screen_lock(on: bool) -> None:
    """Remember the choice, and show it to the faces at once. Never touches the API."""
    p = _path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps({**_load(), "hold_through_screen_lock": on}))
    tmp.replace(p)
    st = state.load()
    if st.hold_through_screen_lock != on:
        state.save(replace(st, hold_through_screen_lock=on))
