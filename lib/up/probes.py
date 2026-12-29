"""Read-only outdated-package probes for `up diff` and macOS Spotlight pre-flight checks."""

from __future__ import annotations

import json
import os
import re
import subprocess
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from up.registry import StepSpec

# Status constants mirroring `lib/dot/engine.py`
UP_TO_DATE = "up_to_date"
OUTDATED = "outdated"
UNCHECKED = "unchecked"
ERROR = "error"
SKIPPED = "skipped"


@dataclass(frozen=True)
class ProbeItem:
    step: str
    item: str
    status: str
    detail: str = ""


def _run_probe(cmd: Sequence[str], *, env: dict[str, str] | None = None, timeout: int = 30) -> subprocess.CompletedProcess[str]:
    run_env = os.environ.copy()
    if env:
        run_env.update(env)
    return subprocess.run(
        list(cmd),
        capture_output=True,
        text=True,
        env=run_env,
        timeout=timeout,
        check=False,
    )


def parse_brew_outdated_json(raw: str, *, kind: str) -> list[ProbeItem]:
    """Parse `brew outdated --formula|--cask --json=v2` output."""
    if not raw.strip():
        return []
    data = json.loads(raw)
    step = "brew" if kind == "formulae" else "cask"
    entries = data.get(kind, [])
    out: list[ProbeItem] = []
    for entry in entries:
        name = entry.get("name", "?")
        installed = entry.get("installed_versions", [])
        cur = ", ".join(installed) if isinstance(installed, list) else str(installed)
        latest = str(entry.get("current_version", "?"))
        out.append(ProbeItem(step, name, OUTDATED, detail=f"{cur or '?'} -> {latest}"))
    return out


_MAS_OUTDATED_RE = re.compile(r"^\s*(\d+)\s+(.+?)\s+\(([^()]+?)\s*->\s*([^()]+?)\)\s*$")


def parse_mas_outdated(raw: str) -> list[ProbeItem]:
    """Parse `mas outdated` lines (`ID  App Name  (old -> new)`)."""
    out: list[ProbeItem] = []
    for line in raw.splitlines():
        m = _MAS_OUTDATED_RE.match(line)
        if m:
            app_id, name, old_v, new_v = m.groups()
            out.append(ProbeItem("mas", f"{name.strip()} ({app_id})", OUTDATED, detail=f"{old_v.strip()} -> {new_v.strip()}"))
    return out


_APT_UPGRADABLE_RE = re.compile(r"^([^/\s]+)/\S+\s+(\S+)\s+\S+\s+\[upgradable from:\s*([^\]]+)\]")


def parse_apt_upgradable(raw: str) -> list[ProbeItem]:
    """Parse `apt list --upgradable` output."""
    out: list[ProbeItem] = []
    for line in raw.splitlines():
        m = _APT_UPGRADABLE_RE.match(line.strip())
        if m:
            pkg, new_v, old_v = m.groups()
            out.append(ProbeItem("apt", pkg, OUTDATED, detail=f"{old_v.strip()} -> {new_v.strip()}"))
    return out


def parse_flatpak_updates(raw: str) -> list[ProbeItem]:
    """Parse `flatpak remote-ls --updates --columns=application,version` tab-separated output."""
    out: list[ProbeItem] = []
    for line in raw.splitlines():
        s = line.strip()
        if not s:
            continue
        parts = s.split("\t")
        app = parts[0].strip()
        ver = parts[1].strip() if len(parts) > 1 and parts[1].strip() else "update available"
        out.append(ProbeItem("flatpak", app, OUTDATED, detail=f"-> {ver}"))
    return out


def parse_npm_outdated_json(raw: str) -> list[ProbeItem]:
    """Parse `npm outdated -g --json` output."""
    if not raw.strip():
        return []
    data = json.loads(raw)
    if not isinstance(data, dict):
        return []
    out: list[ProbeItem] = []
    for name, info in sorted(data.items()):
        if not isinstance(info, dict):
            continue
        cur = str(info.get("current", "?"))
        wanted = str(info.get("latest") or info.get("wanted") or "?")
        if cur != wanted:
            out.append(ProbeItem("npm", name, OUTDATED, detail=f"{cur} -> {wanted}"))
    return out


_SOFTWAREUPDATE_LABEL_RE = re.compile(r"^\s*\*\s+Label:\s+(.+)$")


def parse_softwareupdate_list(raw: str) -> list[ProbeItem]:
    """Parse `softwareupdate --list` output."""
    out: list[ProbeItem] = []
    for line in raw.splitlines():
        m = _SOFTWAREUPDATE_LABEL_RE.match(line)
        if m:
            out.append(ProbeItem("os", m.group(1).strip(), OUTDATED, detail="macOS update available"))
    return out


def check_mas_spotlight_health(applications_dir: Path = Path("/Applications")) -> str | None:
    """Return a warning message if App Store apps exist on disk but `mas list` returns empty."""
    has_receipts = False
    if applications_dir.is_dir():
        try:
            for app in applications_dir.iterdir():
                if app.suffix == ".app" and (app / "Contents" / "_MASReceipt").is_dir():
                    has_receipts = True
                    break
        except OSError:
            pass
    if not has_receipts:
        return None
    try:
        res = _run_probe(["mas", "list"], env={"MAS_NO_AUTO_INDEX": "1"}, timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        return None
    lines = [ln for ln in (res.stdout or "").splitlines() if re.match(r"^\s*\d+\s+", ln)]
    if not lines:
        return (
            "Spotlight is missing App Store app metadata (`mas list` returned 0 apps). "
            "Run `sudo mdutil -Eai on` to rebuild Spotlight indexing."
        )
    return None


def probe_step(step: StepSpec, *, include_slow: bool = False) -> list[ProbeItem]:
    """Probe a single step for outdated items (purely read-only)."""
    name = step.name
    if step.slow_probe and not include_slow:
        return [ProbeItem(name, name, UNCHECKED, detail="slow probe skipped (target explicitly to check)")]

    try:
        if name == "brew":
            res = _run_probe(["brew", "outdated", "--formula", "--json=v2"], env={"HOMEBREW_NO_AUTO_UPDATE": "1"})
            if res.returncode != 0:
                return [ProbeItem(name, name, ERROR, detail=(res.stderr or f"exit {res.returncode}").strip().splitlines()[0])]
            items = parse_brew_outdated_json(res.stdout, kind="formulae")
            return items or [ProbeItem(name, "all formulae up to date", UP_TO_DATE)]

        if name == "cask":
            res = _run_probe(["brew", "outdated", "--cask", "--json=v2"], env={"HOMEBREW_NO_AUTO_UPDATE": "1"})
            if res.returncode != 0:
                return [ProbeItem(name, name, ERROR, detail=(res.stderr or f"exit {res.returncode}").strip().splitlines()[0])]
            items = parse_brew_outdated_json(res.stdout, kind="casks")
            return items or [ProbeItem(name, "all casks up to date", UP_TO_DATE)]

        if name == "mas":
            warn = check_mas_spotlight_health()
            if warn:
                return [ProbeItem(name, "spotlight-index", ERROR, detail=warn)]
            res = _run_probe(["mas", "outdated"], env={"MAS_NO_AUTO_INDEX": "1"})
            if res.returncode != 0:
                return [ProbeItem(name, name, ERROR, detail=(res.stderr or f"exit {res.returncode}").strip().splitlines()[0])]
            items = parse_mas_outdated(res.stdout)
            return items or [ProbeItem(name, "all App Store apps up to date", UP_TO_DATE)]

        if name == "apt":
            res = _run_probe(["apt", "list", "--upgradable"])
            if res.returncode != 0:
                return [ProbeItem(name, name, ERROR, detail=(res.stderr or f"exit {res.returncode}").strip().splitlines()[0])]
            items = parse_apt_upgradable(res.stdout)
            return items or [ProbeItem(name, "all apt packages up to date", UP_TO_DATE)]

        if name == "flatpak":
            res = _run_probe(["flatpak", "remote-ls", "--updates", "--columns=application,version"])
            if res.returncode != 0:
                return [ProbeItem(name, name, ERROR, detail=(res.stderr or f"exit {res.returncode}").strip().splitlines()[0])]
            items = parse_flatpak_updates(res.stdout)
            return items or [ProbeItem(name, "all Flatpak apps up to date", UP_TO_DATE)]

        if name == "npm":
            # `npm outdated` exits 1 whenever outdated packages exist, so inspect JSON stdout regardless.
            res = _run_probe(["npm", "outdated", "-g", "--json"])
            if res.returncode not in (0, 1):
                return [ProbeItem(name, name, ERROR, detail=(res.stderr or f"exit {res.returncode}").strip().splitlines()[0])]
            items = parse_npm_outdated_json(res.stdout)
            return items or [ProbeItem(name, "all global npm packages up to date", UP_TO_DATE)]

        if name == "os":
            res = _run_probe(["softwareupdate", "--list"], timeout=45)
            combined = (res.stdout or "") + "\n" + (res.stderr or "")
            items = parse_softwareupdate_list(combined)
            return items or [ProbeItem(name, "macOS up to date", UP_TO_DATE)]

        return [ProbeItem(name, name, UNCHECKED, detail="no read-only outdated probe (checked on run)")]
    except (OSError, json.JSONDecodeError, subprocess.TimeoutExpired) as exc:
        return [ProbeItem(name, name, ERROR, detail=str(exc))]


def probe_steps_parallel(
    steps: Sequence[StepSpec],
    *,
    explicit_targets: set[str],
) -> dict[str, list[ProbeItem]]:
    """Run read-only probes concurrently, preserving canonical step order."""
    if not steps:
        return {}
    workers = min(6, len(steps))
    results: dict[str, list[ProbeItem]] = {}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futs = {
            step.name: pool.submit(probe_step, step, include_slow=(step.name in explicit_targets))
            for step in steps
        }
        for step in steps:
            results[step.name] = futs[step.name].result()
    return results
