"""Pure-stdlib interactive checkbox TUI for `up pick` / `up -i`."""

from __future__ import annotations

import os
import select
import sys
from collections.abc import Sequence

from up.registry import StepSpec, groups_for_os


def _read_key(fd: int) -> str:
    b = os.read(fd, 1)
    if not b:
        return "esc"
    if b == b"\x1b":
        # Wait briefly for CSI arrow-key bytes; plain Esc returns immediately after 50ms
        ready, _, _ = select.select([fd], [], [], 0.05)
        if not ready:
            return "esc"
        seq = os.read(fd, 2)
        if seq == b"[A":
            return "up"
        if seq == b"[B":
            return "down"
        return "esc"
    if b in (b"\r", b"\n"):
        return "enter"
    if b == b"\x03":
        return "ctrl-c"
    return b.decode("utf-8", errors="ignore")


def pick_steps_tui(
    steps: Sequence[StepSpec],
    *,
    current_os: str,
    initial_selected: Sequence[str] | None = None,
    initial_interactive: bool = False,
) -> tuple[list[StepSpec], bool] | None:
    """Interactive checkbox picker returning (selected_steps, interactive_topgrade) or None on cancel."""
    if not steps:
        return None
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise RuntimeError("Interactive picker requires a TTY terminal.")

    import termios
    import tty

    quick_set = set(groups_for_os(current_os).get("quick", ()))
    all_names = {s.name for s in steps}
    selected = set(initial_selected) & all_names if initial_selected is not None else (quick_set & all_names)
    interactive_mode = initial_interactive
    cursor = 0
    fd = sys.stdin.fileno()
    old_settings = termios.tcgetattr(fd)

    def _render(first: bool) -> int:
        lines: list[str] = []
        mode_tag = "interactive prompts" if interactive_mode else "non-interactive (-y)"
        lines.append(f"\033[1mSelect upgrade steps\033[0m  \033[90m({current_os} · mode: {mode_tag})\033[0m")
        lines.append("\033[90m  ↑/↓ move  Space toggle  q quick  a all  n none  i mode  Enter run  Esc cancel\033[0m")
        lines.append("")
        for idx, step in enumerate(steps):
            ptr = "\033[36m❯\033[0m" if idx == cursor else " "
            box = "\033[32m[✓]\033[0m" if step.name in selected else "\033[90m[ ]\033[0m"
            sudo_tag = " \033[33m(sudo)\033[0m" if step.requires_sudo else ""
            name_s = f"\033[1m{step.name:<10}\033[0m" if idx == cursor else f"{step.name:<10}"
            lines.append(f" {ptr} {box} {name_s} \033[90m{step.description}\033[0m{sudo_tag}")
        lines.append("")
        lines.append(f" \033[90mSelected: {len(selected)}/{len(steps)}\033[0m")
        if not first:
            sys.stdout.write(f"\033[{len(lines)}A")
        for ln in lines:
            sys.stdout.write(f"\r\033[2K{ln}\n")
        sys.stdout.flush()
        return len(lines)

    rendered = 0
    try:
        tty.setcbreak(fd)
        sys.stdout.write("\033[?25l")  # hide cursor
        rendered = _render(first=True)
        while True:
            key = _read_key(fd)
            if key in ("esc", "ctrl-c"):
                return None
            if key == "up" or key == "k":
                cursor = (cursor - 1) % len(steps)
            elif key == "down" or key == "j":
                cursor = (cursor + 1) % len(steps)
            elif key == " ":
                name = steps[cursor].name
                if name in selected:
                    selected.remove(name)
                else:
                    selected.add(name)
            elif key == "a":
                selected = set(all_names)
            elif key == "q":
                selected = quick_set & all_names
            elif key == "n":
                selected.clear()
            elif key == "i":
                interactive_mode = not interactive_mode
            elif key == "enter":
                chosen = [s for s in steps if s.name in selected]
                return (chosen, interactive_mode) if chosen else None
            rendered = _render(first=False)
    finally:
        sys.stdout.write("\033[?25h")  # restore cursor
        if rendered:
            sys.stdout.write("\n")
        sys.stdout.flush()
        termios.tcsetattr(fd, termios.TCSADRAIN, old_settings)
