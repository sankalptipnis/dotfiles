"""Shared ANSI terminal formatting and target result rendering for CLI & picker."""

from __future__ import annotations

import os
import sys
from collections.abc import Sequence
from pathlib import Path

from theme.config import EffectiveSelection
from theme.palettes import Palette, PaletteCatalog, hex_to_rgb
from theme.targets import TargetResult

RST = "\x1b[0m"
BOLD = "\x1b[1m"
DIM = "\x1b[2m"
GREEN = "\x1b[32m"
YELLOW = "\x1b[33m"
RED = "\x1b[31m"
CYAN = "\x1b[36m"


def use_color(stream=None) -> bool:
    s = stream if stream is not None else sys.stdout
    if os.environ.get("NO_COLOR") is not None:
        return False
    if os.environ.get("TERM") == "dumb":
        return False
    return hasattr(s, "isatty") and s.isatty()


def style(text: str, *codes: str, stream=None) -> str:
    if not codes or not use_color(stream):
        return text
    return "".join(codes) + text + RST


def short_path(path: Path | str, home: Path) -> str:
    p_str = str(path)
    h_str = str(home)
    if p_str == h_str:
        return "~"
    if p_str.startswith(h_str + os.sep):
        return "~" + p_str[len(h_str) :]
    return p_str


def _swatch_dot(hex_color: str) -> str:
    r, g, b = hex_to_rgb(hex_color)
    return f"\x1b[38;2;{r};{g};{b}m●{RST}"


def format_palette_swatches(pal: Palette, *, compact: bool = False) -> str:
    colors = (
        (pal.ui["accent"], pal.syntax["keyword"], pal.syntax["function"], pal.syntax["string"], pal.syntax["type"])
        if compact
        else (
            pal.ui["accent"],
            pal.syntax["keyword"],
            pal.syntax["function"],
            pal.syntax["string"],
            pal.syntax["type"],
            pal.syntax["number"],
        )
    )
    if use_color():
        sep = "" if compact else " "
        return sep.join(_swatch_dot(c) for c in colors)
    return "" if compact else " ".join(colors)


def friendly_source(src: str) -> str:
    return {
        "main": "follows main",
        "exception": "own theme",
        "unmanaged": "app default",
        "fallback": "fallback",
    }.get(src, src)


def print_warnings(warnings: Sequence[str], *, indent: str = "", home: Path | None = None) -> None:
    use_err_color = use_color(sys.stderr)
    h_str = str(home if home is not None else Path.home())
    for w in warnings:
        clean = w.replace(h_str + os.sep, "~" + os.sep)
        bang = f"{YELLOW}{BOLD}!{RST}" if use_err_color else "!"
        sys.stderr.write(f"{indent}{bang} {clean}\n")


def _classify_result(
    r: TargetResult,
    *,
    effective: EffectiveSelection | None,
    multi_target: bool,
    home: Path,
) -> tuple[str, str]:
    """Return `(kind, reason_text)` where `kind` is one of:
    'inactive' | 'applied' | 'exception' | 'same' | 'skipped' | 'error'.
    """
    if r.status == "error":
        return ("error", short_path(r.detail, home))
    if r.status == "unmanaged":
        return ("skipped", r.detail or "app default (unmanaged)")
    if r.status in ("applied", "unchanged") and r.inactive_reason:
        return ("inactive", r.inactive_reason)
    if r.status == "applied":
        return ("applied", short_path(r.detail, home))
    if r.status == "skipped":
        return ("skipped", short_path(r.detail, home))
    if (
        effective is not None
        and multi_target
        and effective.per_app_source.get(r.app) == "exception"
    ):
        return ("exception", f"own theme: {r.palette_id}")
    return ("same", f"already on {r.palette_id}")


def print_results(
    results: Sequence[TargetResult],
    *,
    home: Path | None = None,
    catalog: PaletteCatalog | None = None,
    effective: EffectiveSelection | None = None,
    verbose: bool = False,
) -> int:
    had_error = False
    h = home if home is not None else Path.home()
    multi = len(results) > 1

    classified = [
        (r, *_classify_result(r, effective=effective, multi_target=multi, home=h))
        for r in results
    ]

    if verbose:
        counts = {"applied": 0, "unchanged": 0, "inactive": 0, "error": 0}
        for r, kind, why in classified:
            if kind == "inactive":
                counts["inactive"] += 1
                icon, tag = style("!", YELLOW, BOLD), style("inactive ", YELLOW, BOLD)
                detail_txt = f"{why}  ({short_path(r.detail, h)})"
            elif kind == "applied":
                counts["applied"] += 1
                icon, tag = style("✓", GREEN, BOLD), style("updated  ", GREEN)
                detail_txt = why
            elif kind == "error":
                had_error = True
                counts["error"] += 1
                icon, tag = style("✗", RED, BOLD), style("error    ", RED, BOLD)
                detail_txt = why
            elif r.status == "skipped":
                counts["unchanged"] += 1
                icon, tag = style("·", DIM), style("skipped  ", DIM)
                detail_txt = why
            elif r.status == "unmanaged":
                counts["unchanged"] += 1
                icon, tag = style("○", DIM), style("unmanaged", DIM)
                detail_txt = why
            else:
                counts["unchanged"] += 1
                icon, tag = style("●", YELLOW, BOLD), style("unchanged", YELLOW)
                detail_txt = f"{why}  ({short_path(r.detail, h)})" if r.status == "unchanged" else why

            swatch = ""
            if catalog is not None and r.palette_id in catalog.palettes and use_color():
                swatch = format_palette_swatches(catalog.palettes[r.palette_id], compact=True) + " "

            app_col = style(f"{r.app:<8}", BOLD) if kind in ("applied", "error") else style(f"{r.app:<8}", YELLOW)
            detail_col = style(detail_txt, RED) if kind == "error" else style(detail_txt, DIM)
            print(f"  {icon} {app_col} {swatch}{r.palette_id:<28} {tag}  {detail_col}")
            if r.warnings:
                print_warnings(r.warnings, indent="      ", home=h)
            for hint in r.hints:
                print(f"      {style('→', CYAN)} {style(hint, DIM)}")

        summary_parts: list[str] = []
        if counts["applied"]:
            summary_parts.append(style(f"{counts['applied']} updated", GREEN))
        if counts["unchanged"]:
            summary_parts.append(style(f"{counts['unchanged']} unchanged", YELLOW))
        if counts["inactive"]:
            summary_parts.append(style(f"{counts['inactive']} inactive", YELLOW, BOLD))
        if counts["error"]:
            summary_parts.append(style(f"{counts['error']} error", RED, BOLD))
        if summary_parts:
            print(f"\n  {', '.join(summary_parts)}")
        return 1 if had_error else 0

    applied_apps: list[str] = []
    inactive_rows: list[tuple[str, str]] = []
    exc_items: list[tuple[str, str]] = []
    same_groups: list[tuple[str, list[str]]] = []
    skip_groups: list[tuple[str, list[str]]] = []
    error_rows: list[tuple[str, str]] = []
    all_warnings: list[str] = []
    all_hints: list[str] = []

    def _add_group(groups: list[tuple[str, list[str]]], key: str, app_name: str) -> None:
        for k, apps_list in groups:
            if k == key:
                apps_list.append(app_name)
                return
        groups.append((key, [app_name]))

    for r, kind, why in classified:
        if kind == "inactive":
            inactive_rows.append((r.app, why))
        elif kind == "applied":
            applied_apps.append(r.app)
        elif kind == "exception":
            exc_items.append((r.app, why))
        elif kind == "same":
            _add_group(same_groups, why, r.app)
        elif kind == "skipped":
            _add_group(skip_groups, why, r.app)
        else:
            had_error = True
            error_rows.append((r.app, why))

        for w in r.warnings:
            if w not in all_warnings:
                all_warnings.append(w)
        for hint in r.hints:
            if hint not in all_hints:
                all_hints.append(hint)

    if applied_apps:
        print(f"  {style('✓', GREEN, BOLD)} {style('Updated', GREEN)}    {', '.join(applied_apps)}")

    unch_dot = style("●", YELLOW, BOLD)
    unch_lbl = style("Unchanged", YELLOW)
    if exc_items:
        exc_txt = ", ".join(f"{a} {style(f'({why})', DIM)}" for a, why in exc_items)
        print(f"  {unch_dot} {unch_lbl}  {exc_txt}")
    for why, apps_list in same_groups:
        print(f"  {unch_dot} {unch_lbl}  {', '.join(apps_list)} {style(f'({why})', DIM)}")
    for why, apps_list in skip_groups:
        print(f"  {unch_dot} {unch_lbl}  {', '.join(apps_list)} {style(f'({why})', DIM)}")

    if inactive_rows:
        inact_names = ", ".join(a for a, _ in inactive_rows)
        inact_note = style("(not on 'Global Theme')", DIM)
        print(
            f"  {style('!', YELLOW, BOLD)} {style('Inactive', YELLOW, BOLD)}   "
            f"{inact_names} {inact_note}"
        )
        for app_name, reason in inactive_rows:
            app_pad = f"{app_name:<8}"
            print(f"      {style(app_pad, YELLOW)} {style(reason, DIM)}")

    for app_name, err_detail in error_rows:
        print(f"  {style('✗', RED, BOLD)} {style(app_name, RED, BOLD)}  {style(err_detail, RED)}")

    if all_warnings:
        print_warnings(all_warnings, indent="  ", home=h)

    if all_hints:
        joined = " · ".join(all_hints)
        print(f"  {style('→', CYAN)} {style('Reload', DIM)}     {style(joined, DIM)}")

    return 1 if had_error else 0
