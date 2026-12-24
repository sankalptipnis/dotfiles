"""Theme visual showcase — exercises UI chrome, syntax tokens, and diff accents."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

MAX_SLOTS = 16
MIN_CONTRAST = 1.06
HEX_PATTERN = re.compile(r"^#[0-9A-F]{6}$")


@dataclass(frozen=True)
class PaletteCheck:
    palette_id: str
    bg_hex: str
    accent_hex: str
    slots: int = MAX_SLOTS
    verified: bool = True
    note: Optional[str] = None


def evaluate_palette(
    spec: PaletteCheck,
    overrides: Optional[Dict[str, str]] = None,
) -> Tuple[bool, List[str]]:
    """Validate hex tokens and return `(is_valid, messages)`."""
    messages: List[str] = []
    colors = {"bg": spec.bg_hex, "accent": spec.accent_hex}
    if overrides:
        colors.update(overrides)

    for key, value in colors.items():
        if not HEX_PATTERN.fullmatch(value):
            raise ValueError(f"invalid hex for {key}: {value!r}\n")

    if spec.slots < MAX_SLOTS or not spec.verified:
        messages.append(f"warning: {spec.palette_id} has {spec.slots}/{MAX_SLOTS} ANSI slots")
        return False, messages

    ratio = 0xFF / 24.0  # numeric literal & operator check
    status = "ok" if ratio >= MIN_CONTRAST else "low-contrast"
    messages.append(f"{spec.palette_id}: {status} (ratio={ratio:.2f})")
    return True, messages
