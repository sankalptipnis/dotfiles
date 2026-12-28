"""Bounded local undo history (`~/.local/state/dot/theme-history.json`)."""

from __future__ import annotations

import json
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from theme.config import RESERVED_T3_BASE_IDS, VALID_APP_SET, SelectionDoc
from theme.io_safety import safe_atomic_write
from theme.palettes import SLUG_RE, T3_ID_RE
from theme.roles import (
    DEFAULT_DIRCOLOR_ROLES,
    DEFAULT_PROMPT_ROLES,
    DEFAULT_SURFACE_ROLES,
    DIRCOLOR_SEGMENT_SET,
    PROMPT_SEGMENT_SET,
    SURFACE_SEGMENT_SET,
    ConfigError,
    normalize_prompt_style,
    normalize_surface_token,
    validate_terminal_bg_shift,
)

HISTORY_MAX_ENTRIES = 20


def history_path(xdg_state_home: Path) -> Path:
    return xdg_state_home / "dot" / "theme-history.json"


def _doc_to_snapshot(doc: SelectionDoc, *, local_existed: bool, label: str = "") -> dict[str, Any]:
    return {
        "ts": int(time.time()),
        "label": label,
        "local_existed": bool(local_existed),
        "default": doc.default,
        "t3_base": doc.t3_base,
        "terminal_look": doc.terminal_look,
        "terminal_bg_shift": doc.terminal_bg_shift,
        "apps": [[k, v] for k, v in doc.apps],
        "surface": [[k, v] for k, v in doc.surface],
        "prompt": [[k, v] for k, v in doc.prompt],
        "dircolors": [[k, v] for k, v in doc.dircolors],
    }


def snapshot_to_doc(entry: Mapping[str, Any]) -> tuple[SelectionDoc, bool]:
    apps_raw = entry.get("apps") or []
    apps: list[tuple[str, str]] = []
    if isinstance(apps_raw, list):
        for pair in apps_raw:
            if (
                isinstance(pair, (list, tuple))
                and len(pair) == 2
                and isinstance(pair[0], str)
                and isinstance(pair[1], str)
                and pair[0] in VALID_APP_SET
                and SLUG_RE.fullmatch(pair[1])
            ):
                apps.append((pair[0], pair[1]))

    surface_raw = entry.get("surface") or []
    surface_items: list[tuple[str, str]] = []
    if isinstance(surface_raw, list):
        for pair in surface_raw:
            if (
                isinstance(pair, (list, tuple))
                and len(pair) == 2
                and isinstance(pair[0], str)
                and isinstance(pair[1], str)
                and pair[0] in SURFACE_SEGMENT_SET
            ):
                try:
                    norm = normalize_surface_token(pair[1], label=f"history.surface.{pair[0]}")
                except ConfigError:
                    continue
                if norm != DEFAULT_SURFACE_ROLES[pair[0]]:
                    surface_items.append((pair[0], norm))

    prompt_raw = entry.get("prompt") or []
    prompt_items: list[tuple[str, str]] = []
    if isinstance(prompt_raw, list):
        for pair in prompt_raw:
            if (
                isinstance(pair, (list, tuple))
                and len(pair) == 2
                and isinstance(pair[0], str)
                and isinstance(pair[1], str)
                and pair[0] in PROMPT_SEGMENT_SET
            ):
                try:
                    norm = normalize_prompt_style(pair[1], label=f"history.prompt.{pair[0]}")
                except ConfigError:
                    continue
                if norm != DEFAULT_PROMPT_ROLES[pair[0]]:
                    prompt_items.append((pair[0], norm))

    dc_raw = entry.get("dircolors") or []
    dc_items: list[tuple[str, str]] = []
    if isinstance(dc_raw, list):
        for pair in dc_raw:
            if (
                isinstance(pair, (list, tuple))
                and len(pair) == 2
                and isinstance(pair[0], str)
                and isinstance(pair[1], str)
                and pair[0] in DIRCOLOR_SEGMENT_SET
            ):
                try:
                    norm = normalize_prompt_style(pair[1], label=f"history.dircolors.{pair[0]}")
                except ConfigError:
                    continue
                if norm != DEFAULT_DIRCOLOR_ROLES[pair[0]]:
                    dc_items.append((pair[0], norm))

    shift_val = 0
    if "terminal_bg_shift" in entry:
        try:
            shift_val = validate_terminal_bg_shift(entry["terminal_bg_shift"])
        except ConfigError:
            shift_val = 0

    look_val = entry.get("terminal_look")
    if not (isinstance(look_val, str) and SLUG_RE.fullmatch(look_val)):
        look_val = None
    default_val = entry.get("default")
    if not (isinstance(default_val, str) and SLUG_RE.fullmatch(default_val)):
        default_val = None
    t3_base_val = entry.get("t3_base")
    if not (
        isinstance(t3_base_val, str)
        and T3_ID_RE.fullmatch(t3_base_val)
        and t3_base_val not in RESERVED_T3_BASE_IDS
    ):
        t3_base_val = None

    doc = SelectionDoc(
        default=default_val,
        t3_base=t3_base_val,
        terminal_look=look_val,
        terminal_bg_shift=shift_val,
        apps=tuple(apps),
        surface=tuple(surface_items),
        prompt=tuple(prompt_items),
        dircolors=tuple(dc_items),
    )
    return doc, bool(entry.get("local_existed", not doc.is_empty()))


def peek_history(xdg_state_home: Path) -> list[dict[str, Any]]:
    path = history_path(xdg_state_home)
    if not path.is_file() or path.is_symlink():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, list):
            return [e for e in raw if isinstance(e, dict)]
    except (OSError, ValueError):
        return []
    return []


def push_history(
    xdg_state_home: Path,
    repo_root: Path,
    doc: SelectionDoc,
    *,
    local_existed: bool,
    label: str = "",
) -> None:
    if doc.malformed:
        return
    entries = peek_history(xdg_state_home)
    snap = _doc_to_snapshot(doc, local_existed=local_existed, label=label)
    if entries:
        top = entries[-1]
        if (
            top.get("local_existed") == snap["local_existed"]
            and top.get("default") == snap["default"]
            and top.get("t3_base") == snap["t3_base"]
            and top.get("terminal_look") == snap["terminal_look"]
            and (top.get("terminal_bg_shift") or 0) == snap["terminal_bg_shift"]
            and top.get("apps") == snap["apps"]
            and (top.get("surface") or []) == snap["surface"]
            and (top.get("prompt") or []) == snap["prompt"]
            and (top.get("dircolors") or []) == snap["dircolors"]
        ):
            return
    entries.append(snap)
    entries = entries[-HISTORY_MAX_ENTRIES:]
    safe_atomic_write(
        history_path(xdg_state_home),
        (json.dumps(entries, indent=2) + "\n").encode("utf-8"),
        repo_root=repo_root,
        mode=0o600,
    )


def pop_history(xdg_state_home: Path, repo_root: Path) -> dict[str, Any] | None:
    entries = peek_history(xdg_state_home)
    if not entries:
        return None
    entry = entries.pop()
    safe_atomic_write(
        history_path(xdg_state_home),
        (json.dumps(entries, indent=2) + "\n").encode("utf-8"),
        repo_root=repo_root,
        mode=0o600,
    )
    return entry
