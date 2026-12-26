"""macOS & cross-OS package managers: Homebrew, Mac App Store, and VS Code extensions."""

from __future__ import annotations

import json
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Set, Tuple

from dot.config import ConfigError, Context, ModuleSpec, default_homebrew_prefix
from dot.engine import (
    DEFERRED,
    MISSING,
    SKIPPED,
    SYNCED,
    UNTRACKED,
    Change,
    ModuleHandler,
    ModuleResult,
    apply_each,
    run_cmd,
    stdout_lines,
    sudo_cmd,
)
from dot.releases import http_get_bytes

BREW_ENV: Dict[str, str] = {"HOMEBREW_NO_AUTO_UPDATE": "1", "NONINTERACTIVE": "1"}

_BREW_LINE_RE = re.compile(r"""^(tap|brew|cask)\s+(['"])([^'"]+)\2(?:\s*,\s*.*)?$""")
_MAS_LINE_RE = re.compile(r"""^mas\s+(['"])([^'"]+)\1\s*,\s*id:\s*(\d+)\s*$""")


@dataclass(frozen=True)
class _MasInstallAction:
    app_id: str
    name: str


@dataclass(frozen=True)
class _VscodeExtAction:
    ext: str


def _strip_comment(line: str) -> str:
    """Strip unquoted '#' comments from a config line."""
    in_quote: Optional[str] = None
    for idx, ch in enumerate(line):
        if in_quote:
            if ch == in_quote:
                in_quote = None
        elif ch in ("'", '"'):
            in_quote = ch
        elif ch == "#":
            return line[:idx].strip()
    return line.strip()


def config_lines(path: Path) -> Iterator[Tuple[int, str]]:
    """Yield (1-based lineno, stripped content) for non-empty, uncommented lines."""
    for lineno, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        line = _strip_comment(raw)
        if line:
            yield lineno, line


def parse_brewfile(path: Path) -> Dict[str, List[str]]:
    """Parse taps, formulae, and casks from a Brewfile; reject unsupported directives."""
    parsed: Dict[str, List[str]] = {"tap": [], "brew": [], "cask": []}
    for lineno, line in config_lines(path):
        m = _BREW_LINE_RE.match(line)
        if not m:
            raise ConfigError(f"{path}:{lineno}: unsupported Brewfile directive: {line!r}")
        kind, _, token = m.groups()
        parsed[kind].append(token)
    return parsed


def short_brew_name(token: str) -> str:
    """Normalize tap-qualified token (`nikitabobko/tap/aerospace`) -> `aerospace`."""
    return token.split("/")[-1].lower()


def parse_masfile(path: Path) -> List[Tuple[str, str]]:
    """Parse (name, numeric_id) pairs from Masfile."""
    entries: List[Tuple[str, str]] = []
    for lineno, line in config_lines(path):
        m = _MAS_LINE_RE.match(line)
        if not m:
            raise ConfigError(f"{path}:{lineno}: unsupported Masfile directive: {line!r}")
        entries.append((m.group(2), m.group(3)))
    return entries


def parse_codefile(path: Path) -> List[str]:
    """Parse VS Code extension IDs from Codefile."""
    return [line for _, line in config_lines(path)]


def parse_brew_cleanup_preview(stdout: str) -> List[str]:
    """Extract removable item lines from `brew bundle cleanup` dry-run output."""
    return [
        line.strip()
        for line in stdout.splitlines()
        if line.strip() and not line.startswith("Run `") and not line.startswith("Would ")
    ]


class BrewHandler(ModuleHandler):
    def probe(self, ctx: Context, spec: ModuleSpec) -> List[Change]:
        bf_path = ctx.repo_file(spec)
        declared = parse_brewfile(bf_path)
        brew_bin = ctx.which_brew_tool("brew")

        if not brew_bin:
            total = sum(len(v) for v in declared.values())
            return [
                Change(
                    spec.name,
                    "homebrew",
                    MISSING,
                    detail=f"install Homebrew + {total} Brewfile items",
                    requires_sudo=True,
                )
            ]

        r_form = run_cmd([brew_bin, "list", "--formula", "-1"], ctx, env=BREW_ENV, check=True)
        r_cask = run_cmd([brew_bin, "list", "--cask", "-1"], ctx, env=BREW_ENV, check=True)
        r_taps = run_cmd([brew_bin, "tap"], ctx, env=BREW_ENV, check=True)
        r_leaves = run_cmd([brew_bin, "leaves", "--installed-on-request"], ctx, env=BREW_ENV)

        inst_formulae = {short_brew_name(x) for x in stdout_lines(r_form)}
        inst_casks = {short_brew_name(x) for x in stdout_lines(r_cask)}
        inst_taps = {x.lower() for x in stdout_lines(r_taps)}
        leaves = {short_brew_name(x) for x in stdout_lines(r_leaves)} if r_leaves.returncode == 0 else set()

        changes: List[Change] = []
        for tap in declared["tap"]:
            st = SYNCED if tap.lower() in inst_taps else MISSING
            changes.append(Change(spec.name, f"tap:{tap}", st, requires_sudo=(st == MISSING)))
        for formula in declared["brew"]:
            st = SYNCED if short_brew_name(formula) in inst_formulae else MISSING
            changes.append(Change(spec.name, f"brew:{formula}", st, requires_sudo=(st == MISSING)))
        for cask in declared["cask"]:
            st = SYNCED if short_brew_name(cask) in inst_casks else MISSING
            changes.append(Change(spec.name, f"cask:{cask}", st, requires_sudo=(st == MISSING)))

        decl_taps = {t.lower() for t in declared["tap"]}
        decl_formulae = {short_brew_name(f) for f in declared["brew"]}
        decl_casks = {short_brew_name(c) for c in declared["cask"]}

        for extra in sorted(leaves - decl_formulae):
            changes.append(Change(spec.name, f"brew:{extra}", UNTRACKED))
        for extra in sorted(inst_casks - decl_casks):
            changes.append(Change(spec.name, f"cask:{extra}", UNTRACKED))
        for extra in sorted(inst_taps - decl_taps):
            if not extra.startswith("homebrew/"):
                changes.append(Change(spec.name, f"tap:{extra}", UNTRACKED))
        return changes

    def apply(self, ctx: Context, spec: ModuleSpec, changes: List[Change]) -> ModuleResult:
        bf_path = ctx.repo_file(spec)
        brew_bin = ctx.which_brew_tool("brew")

        if not brew_bin:
            try:
                script_bytes = http_get_bytes(
                    "https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh",
                    timeout=30,
                )
            except Exception as exc:
                return ModuleResult(module=spec.name, ok=False, errors=[f"Failed downloading Homebrew installer: {exc}"])

            with tempfile.TemporaryDirectory(prefix="dot-brew-") as td:
                script_path = Path(td) / "install.sh"
                script_path.write_bytes(script_bytes)
                res = run_cmd(["/bin/bash", str(script_path)], ctx, capture=False, env={"NONINTERACTIVE": "1"})
            if res.returncode != 0:
                return ModuleResult(module=spec.name, ok=False, errors=[f"Homebrew installer failed (rc={res.returncode})"])

            prefix = default_homebrew_prefix(ctx.arch)
            os.environ["PATH"] = f"{prefix / 'bin'}:{prefix / 'sbin'}:{os.environ.get('PATH', '')}"
            brew_bin = ctx.which_brew_tool("brew")
            if not brew_bin:
                return ModuleResult(module=spec.name, ok=False, errors=["brew still not found after install"])

        warnings: List[str] = []
        declared = parse_brewfile(bf_path)
        third_party_taps = [t for t in declared["tap"] if not t.lower().startswith("homebrew/")]
        if third_party_taps:
            trust_res = run_cmd([brew_bin, "trust", "--tap", *third_party_taps], ctx, env=BREW_ENV)
            if trust_res.returncode != 0 and "unknown command" not in (trust_res.stderr or "").lower():
                detail = (trust_res.stderr or trust_res.stdout or "").strip()
                warnings.append(f"brew trust --tap failed (rc={trust_res.returncode}): {detail}")

        res = run_cmd([brew_bin, "bundle", "install", f"--file={bf_path}", "--no-upgrade"], ctx, capture=False, env=BREW_ENV)
        errors = [] if res.returncode == 0 else [f"brew bundle install failed (rc={res.returncode})"]
        return ModuleResult(
            module=spec.name,
            ok=not errors,
            applied=(0 if errors else len(changes)),
            warnings=warnings,
            errors=errors,
            reprobe_downstream=True,
        )


class MasHandler(ModuleHandler):
    best_effort = True

    def probe(self, ctx: Context, spec: ModuleSpec) -> List[Change]:
        declared = parse_masfile(ctx.repo_file(spec))
        mas_bin = ctx.which_brew_tool("mas")
        if not mas_bin:
            if ctx.test_mode:
                return [Change(spec.name, "mas", SKIPPED, detail="skipped under --test (mas omitted from Brewfile.test)")]
            return [
                Change(
                    spec.name,
                    "mas",
                    DEFERRED,
                    detail=f"deferred until mas is installed ({len(declared)} apps); run './dot apply brew' first",
                    requires_sudo=True,
                )
            ]

        res = run_cmd([mas_bin, "list"], ctx)
        if res.returncode != 0:
            return [Change(spec.name, "mas", SKIPPED, detail=f"mas list failed (rc={res.returncode}); skipping best-effort MAS check")]

        installed: Dict[str, str] = {}
        for line in stdout_lines(res):
            parts = line.split(None, 1)
            if parts and parts[0].isdigit():
                installed[parts[0]] = parts[1].strip() if len(parts) > 1 else parts[0]

        changes: List[Change] = []
        decl_ids = {app_id for _, app_id in declared}
        for name, app_id in declared:
            st = SYNCED if app_id in installed else MISSING
            changes.append(
                Change(spec.name, f"{name} ({app_id})", st, requires_sudo=(st == MISSING), payload=_MasInstallAction(app_id, name))
            )
        for app_id, label in sorted(installed.items()):
            if app_id not in decl_ids:
                changes.append(Change(spec.name, f"{label} ({app_id})", UNTRACKED))
        return changes

    def apply(self, ctx: Context, spec: ModuleSpec, changes: List[Change]) -> ModuleResult:
        mas_bin = ctx.which_brew_tool("mas")
        if not mas_bin:
            return ModuleResult(module=spec.name, ok=True, skipped=True, warnings=["mas not installed"])

        def _install_one(ch: Change) -> None:
            act = ch.require_payload(_MasInstallAction)
            run_cmd(sudo_cmd(mas_bin, "install", act.app_id), ctx, check=True)

        return apply_each(spec, changes, _install_one, reprobe_on_apply=True)


MANAGED_LOCAL_EXTENSIONS = frozenset({"dot.dot-theme"})


def _vscode_required_dependencies(extensions_dir: Path, declared_lower: Set[str]) -> Set[str]:
    """Return lowercased IDs of installed extensions transitively required by declared extensions."""
    if not declared_lower or not extensions_dir.is_dir():
        return set()

    pkg_paths: List[Path] = []
    index_path = extensions_dir / "extensions.json"
    if index_path.is_file():
        try:
            entries = json.loads(index_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            entries = None
        if isinstance(entries, list):
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                rel = entry.get("relativeLocation")
                if isinstance(rel, str) and rel:
                    p = extensions_dir / rel / "package.json"
                    if p.is_file():
                        pkg_paths.append(p)
    if not pkg_paths:
        try:
            for child in extensions_dir.iterdir():
                if child.is_dir():
                    p = child / "package.json"
                    if p.is_file():
                        pkg_paths.append(p)
        except OSError:
            return set()

    graph: Dict[str, Set[str]] = {}
    for p in pkg_paths:
        try:
            meta = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(meta, dict):
            continue
        pub = meta.get("publisher")
        name = meta.get("name")
        if not isinstance(pub, str) or not isinstance(name, str) or not pub or not name:
            continue
        eid = f"{pub}.{name}".lower()
        deps = graph.setdefault(eid, set())
        for field in ("extensionDependencies", "extensionPack"):
            raw = meta.get(field)
            if isinstance(raw, list):
                for dep in raw:
                    if isinstance(dep, str) and dep.strip():
                        deps.add(dep.strip().lower())

    visited: Set[str] = set(declared_lower)
    queue: List[str] = list(declared_lower)
    while queue:
        cur = queue.pop()
        for dep in graph.get(cur, ()):
            if dep not in visited:
                visited.add(dep)
                queue.append(dep)
    return visited - declared_lower


def find_vscode_bin(ctx: Context) -> Optional[str]:
    extra: Tuple[Path, ...] = (
        Path("/Applications/Visual Studio Code.app/Contents/Resources/app/bin"),
        ctx.home / "Applications/Visual Studio Code.app/Contents/Resources/app/bin",
        Path("/usr/bin"),
        Path("/usr/local/bin"),
    )
    return ctx.which("code", extra_dirs=extra)


class VscodeExtHandler(ModuleHandler):
    def probe(self, ctx: Context, spec: ModuleSpec) -> List[Change]:
        declared = parse_codefile(ctx.repo_file(spec))
        code_bin = find_vscode_bin(ctx)
        if not code_bin:
            if ctx.test_mode:
                return [Change(spec.name, "code", SKIPPED, detail="skipped under --test (VS Code omitted from Brewfile.test)")]
            hint = "run './dot apply brew' first" if ctx.current_os == "macos" else "run './dot apply linux-repos linux-apt' first"
            return [
                Change(
                    spec.name,
                    "code",
                    DEFERRED,
                    detail=f"deferred until VS Code ('code') is installed ({len(declared)} extensions); {hint}",
                )
            ]

        res = run_cmd([code_bin, "--list-extensions"], ctx, check=True)
        installed_lower = {x.lower(): x for x in stdout_lines(res)}
        decl_lower = {x.lower() for x in declared}
        required_deps = _vscode_required_dependencies(ctx.home / ".vscode" / "extensions", decl_lower)

        changes: List[Change] = []
        for ext in declared:
            st = SYNCED if ext.lower() in installed_lower else MISSING
            changes.append(Change(spec.name, ext, st, payload=_VscodeExtAction(ext)))
        for lower_id, orig_id in sorted(installed_lower.items()):
            if (
                lower_id not in decl_lower
                and lower_id not in MANAGED_LOCAL_EXTENSIONS
                and lower_id not in required_deps
            ):
                changes.append(Change(spec.name, orig_id, UNTRACKED))
        return changes

    def apply(self, ctx: Context, spec: ModuleSpec, changes: List[Change]) -> ModuleResult:
        code_bin = find_vscode_bin(ctx)
        if not code_bin:
            return ModuleResult(module=spec.name, ok=False, errors=["VS Code CLI ('code') not found"])

        def _install_one(ch: Change) -> None:
            act = ch.require_payload(_VscodeExtAction)
            run_cmd([code_bin, "--install-extension", act.ext], ctx, check=True)

        return apply_each(spec, changes, _install_one)
