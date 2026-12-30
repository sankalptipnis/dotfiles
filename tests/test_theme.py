"""Unit and integration tests for standalone `bin/theme` and `lib/theme/`."""

from __future__ import annotations

import io
import json
import os
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile
from collections.abc import Sequence
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

# Keep working tree clean even if invoked without `-B`
sys.dont_write_bytecode = True

REPO_ROOT = Path(__file__).resolve().parent.parent
LIB_DIR = REPO_ROOT / "lib"
if str(LIB_DIR) not in sys.path:
    sys.path.insert(0, str(LIB_DIR))

from theme.cli import _print_results
from theme.cli import main as theme_main
from theme.config import (
    VALID_APPS,
    ConfigError,
    SelectionDoc,
    load_local_config,
    load_shared_config,
    local_config_path,
    reset_local_config,
    resolve_effective,
    save_local_config,
    shared_config_path,
    validate_palette_for_save,
    validate_t3_base_id,
    with_updated_selection,
)
from theme.io_safety import (
    FileLock,
    ThemeIOError,
    ThemeLockError,
    safe_atomic_write,
    strip_jsonc,
)
from theme.palettes import (
    PaletteError,
    contrast_ratio,
    load_catalog,
    parse_palette_file,
    relative_luminance,
)
from theme.picker import (
    PreviewTransaction,
    _clip_ansi,
    _vis_len,
    build_osc_palette_seq,
    detect_osc_mode,
    parse_key_bytes,
    read_key,
    render_picker_frame,
    run_picker,
)
from theme.renderers import (
    SHIKI_DIFF_RULES,
    SHIKI_GENERAL_RULES,
    T3_BETA_WARN_BYTES,
    T3_CSS_END,
    T3_CSS_START,
    RenderError,
    build_vscode_vsix,
    render_ghostty,
    render_shell,
    render_sublime_prefs,
    render_sublime_scheme,
    render_t3,
    render_tmtheme,
    render_vscode_package_json,
    render_vscode_theme,
    render_zed,
    synthetic_t3_default_base,
)
from theme.targets import (
    BAT_MANAGED_HEADER,
    TargetContext,
    apply_effective,
    collect_status_diagnostics,
    detect_inactive_apps,
    resolve_t3_base,
)


def _write_fake_palette(
    directory: Path,
    pid: str,
    *,
    bg: str = "#17191B",
    accent: str = "#EE9440",
    appearance: str = "dark",
) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{pid}.toml"
    text = f"""[meta]
id = "{pid}"
name = "{pid.title()}"
appearance = "{appearance}"
description = "Test palette {pid}"

[ui]
bg = "{bg}"
bg_chrome = "#111214"
bg_surface = "#232528"
bg_hover = "#2D3036"
border = "#3A3E47"
selection = "#353942"
fg = "#F8F8F2"
fg_muted = "#B6B8C2"
fg_subtle = "#6E7280"
accent = "{accent}"
accent_hover = "#D67A2C"
accent_fg = "#111214"
cursor = "{accent}"

[syntax]
comment = "#6E7280"
string = "#F1FA8C"
number = "#BD93F9"
constant = "#BD93F9"
keyword = "#FF79C6"
function = "#50FA7B"
type = "#8BE9FD"
variable = "#F8F8F2"
parameter = "#FFB86C"
property = "#F8F8F2"
operator = "#FF79C6"
punctuation = "#A0A4B0"
error = "#FF5555"
warning = "#FFB86C"
added = "#50FA7B"
deleted = "#FF5555"
modified = "#8BE9FD"

[ansi]
c0 = "#17191B"
c1 = "#FF5555"
c2 = "#50FA7B"
c3 = "#F1FA8C"
c4 = "#BD93F9"
c5 = "#FF79C6"
c6 = "#8BE9FD"
c7 = "#F8F8F2"
c8 = "#6E7280"
c9 = "#FF6E6E"
c10 = "#69FF94"
c11 = "#FFFFA5"
c12 = "#D6ACFF"
c13 = "#FF92DF"
c14 = "#A4FFFF"
c15 = "#FFFFFF"
"""
    path.write_text(text, encoding="utf-8")
    return path


def _make_isolated_env(td: str, *, installed_apps: bool = True) -> tuple:
    root = Path(td)
    repo = root / "repo"
    shutil.copytree(REPO_ROOT / "themes", repo / "themes")
    shutil.copytree(REPO_ROOT / "t3" / "themes", repo / "t3" / "themes")
    (repo / "manifest.toml").write_text("# test stub\n", encoding="utf-8")
    home = root / "home"
    home.mkdir()
    xdg_cfg = home / ".config"
    xdg_state = home / ".local" / "state"
    t3_home = home / ".t3"
    apps_dir = root / "Applications"
    apps_dir.mkdir()
    if installed_apps:
        for bundle in ("Ghostty.app", "Zed.app", "Sublime Text.app"):
            (apps_dir / bundle).mkdir()
    ctx = TargetContext(
        repo_root=repo,
        home=home,
        xdg_config_home=xdg_cfg,
        xdg_state_home=xdg_state,
        t3code_home=t3_home,
        os_name="macos",
        which=lambda _n, _e=(): None,
        app_dirs=(apps_dir,),
    )
    return repo, ctx


class PaletteCatalogTests(unittest.TestCase):
    def test_repo_palettes_validate_and_overlay_shadowing_warns(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo, ctx = _make_isolated_env(td)
            cat = load_catalog(repo, ctx.xdg_config_home)
            self.assertEqual(
                set(cat.repo_ids),
                {
                    "velvet-dream",
                    "dark-modern",
                    "dark-plus-syntax",
                    "monokai-pop",
                    "monokai-pro",
                    "monokai-pro-spectrum",
                    "catppuccin-mocha-transparent",
                    "blume",
                    "ember-dread",
                    "panda-syntax",
                },
            )
            self.assertEqual(cat.warnings, ())

            # Guardrails across all tracked repo palettes: elevation order + readable contrast
            for pid in sorted(cat.repo_ids):
                pal = cat.palettes[pid]
                u, s = pal.ui, pal.syntax
                self.assertLess(
                    relative_luminance(u["bg"]),
                    relative_luminance(u["bg_surface"]),
                    f"{pid}: bg_surface must be lighter than bg",
                )
                self.assertLess(
                    relative_luminance(u["bg_surface"]),
                    relative_luminance(u["bg_hover"]),
                    f"{pid}: bg_hover must be lighter than bg_surface",
                )
                self.assertGreaterEqual(contrast_ratio(u["fg"], u["bg"]), 4.5, f"{pid}: fg/bg contrast")
                self.assertGreaterEqual(
                    contrast_ratio(u["accent_fg"], u["accent"]), 3.0, f"{pid}: accent_fg/accent contrast"
                )
                for tok, hx in s.items():
                    if tok in ("comment", "punctuation"):
                        continue
                    self.assertGreaterEqual(
                        contrast_ratio(hx, u["bg"]),
                        3.0,
                        f"{pid}: syntax.{tok} ({hx}) contrast on bg ({u['bg']})",
                    )

            priv_dir = ctx.xdg_config_home / "dot" / "palettes"
            _write_fake_palette(priv_dir, "nosferatu", bg="#17191B")
            _write_fake_palette(priv_dir, "panda-syntax", bg="#282A36")

            cat2 = load_catalog(repo, ctx.xdg_config_home)
            self.assertIn("nosferatu", cat2.private_ids)
            self.assertFalse(cat2.is_repo_shared_eligible("nosferatu"))
            self.assertTrue(cat2.is_repo_shared_eligible("panda-syntax"))
            self.assertIn("panda-syntax", cat2.shadowed_ids)
            self.assertTrue(any("shadows repo" in w for w in cat2.warnings))

    def test_invalid_palettes_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            p_light = _write_fake_palette(d, "daylight", appearance="light")
            with self.assertRaises(PaletteError):
                parse_palette_file(p_light, source="repo")

            p_low = _write_fake_palette(d, "lowhex", bg="#17191b")
            with self.assertRaises(PaletteError):
                parse_palette_file(p_low, source="repo")

            p_mis = _write_fake_palette(d, "good-id")
            renamed = d / "wrong-stem.toml"
            p_mis.rename(renamed)
            with self.assertRaises(PaletteError):
                parse_palette_file(renamed, source="repo")


class TwoRuleSelectionTests(unittest.TestCase):
    def test_two_rule_resolution_and_seed_private_and_shadow_guards(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo, ctx = _make_isolated_env(td)
            priv_dir = ctx.xdg_config_home / "dot" / "palettes"
            _write_fake_palette(priv_dir, "nosferatu")
            _write_fake_palette(priv_dir, "panda-syntax")  # shadows repo dracula
            cat = load_catalog(repo, ctx.xdg_config_home)

            seed = load_shared_config(shared_config_path(repo))
            self.assertEqual(seed.default, "monokai-pro-spectrum")
            self.assertEqual(seed.terminal_look, "ember-dread")
            self.assertEqual(seed.t3_base, "t3-clawd-custom")

            # Seed rejects BOTH private-only AND private-shadowed IDs
            with self.assertRaises(ConfigError):
                validate_palette_for_save("nosferatu", cat, shared=True)
            with self.assertRaises(ConfigError):
                validate_palette_for_save("panda-syntax", cat, shared=True)
            validate_palette_for_save("blume", cat, shared=True)
            # Local allows both
            validate_palette_for_save("nosferatu", cat, shared=False)
            validate_palette_for_save("panda-syntax", cat, shared=False)

            # Rule 1 & Rule 2: main = local.default, apps follow main except local [apps]
            local = SelectionDoc(default="nosferatu", apps=(("shell", "velvet-dream"),))
            eff = resolve_effective(seed, local, cat, local_exists=True)
            self.assertEqual(eff.main_palette, "nosferatu")
            self.assertEqual(eff.main_source, "local")
            self.assertEqual(eff.per_app["shell"], "velvet-dream")
            self.assertEqual(eff.per_app_source["shell"], "exception")
            self.assertEqual(eff.per_app["ghostty"], "nosferatu")
            self.assertEqual(eff.per_app_source["ghostty"], "main")
            self.assertEqual(len(eff.following_apps()), 6)
            self.assertNotIn("shell", eff.following_apps())

    def test_malformed_local_recovery_and_empty_unlink(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo, ctx = _make_isolated_env(td)
            lpath = local_config_path(ctx.xdg_config_home)
            lpath.parent.mkdir(parents=True)
            lpath.write_text("this is = [not valid toml\n", encoding="utf-8")

            local, warns = load_local_config(lpath)
            self.assertTrue(local.is_empty())
            self.assertTrue(any("malformed" in w for w in warns))

            self.assertTrue(reset_local_config(ctx.xdg_config_home, repo))
            self.assertFalse(lpath.exists())

            save_local_config(ctx.xdg_config_home, repo, SelectionDoc(default="panda-syntax"))
            self.assertTrue(lpath.is_file())
            cleared = with_updated_selection(SelectionDoc(default="panda-syntax"), unset=True)
            save_local_config(ctx.xdg_config_home, repo, cleared)
            self.assertFalse(lpath.exists())

    def test_missing_palette_falls_back_softly(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo, ctx = _make_isolated_env(td)
            cat = load_catalog(repo, ctx.xdg_config_home)
            seed = SelectionDoc(default="monokai-pro")
            local = SelectionDoc(default="nonexistent-palette", apps=(("t3", "also-missing"),))
            eff = resolve_effective(seed, local, cat, local_exists=True)
            self.assertEqual(eff.main_palette, "monokai-pro")
            self.assertEqual(eff.per_app["t3"], "monokai-pro")
            self.assertTrue(any("falling back" in w for w in eff.warnings))


class T3TwoLayerCompositionTests(unittest.TestCase):
    def test_all_palettes_compose_under_32kb_and_preserve_clawd_ui(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo, ctx = _make_isolated_env(td)
            _write_fake_palette(ctx.xdg_config_home / "dot" / "palettes", "nosferatu", bg="#17191B")
            cat = load_catalog(repo, ctx.xdg_config_home)
            base_path = repo / "t3" / "themes" / "t3-clawd-custom.json"
            base_data = json.loads(base_path.read_text(encoding="utf-8"))

            for pid, pal in cat.palettes.items():
                rendered, warns = render_t3(pal, base_data, "t3-clawd-custom")
                self.assertEqual(warns, [], f"unexpected size warning for {pid}: {warns}")
                self.assertLessEqual(len(rendered.encode("utf-8")), T3_BETA_WARN_BYTES)

                parsed = json.loads(rendered)
                self.assertEqual(parsed["name"], "Global Theme")
                self.assertEqual(parsed["colors"]["canvas"], "#191919")
                self.assertEqual(parsed["colors"]["sidebar"], "#1F1F1F")
                self.assertEqual(parsed["colors"]["accent"], "#D97757")
                self.assertEqual(parsed.get("variants"), base_data.get("variants"))
                self.assertIn("calc(100vw - 24px)", parsed["css"])
                self.assertIn("calc(env(safe-area-inset-bottom) + 1.25rem)", parsed["css"])
                # Descendant combinators before pseudo-classes (:has / :is) must survive minification
                self.assertIn('[data-slot=sidebar] :has(>div>div.shrink-0>[aria-label="New thread"])', parsed["css"])
                self.assertIn('[data-slot=sidebar] :is([aria-label="Go back"],[aria-label="Go forward"])', parsed["css"])
                self.assertIn("& :is(.tabular-nums,time)", parsed["css"])
                self.assertIn("[data-chat-composer-form] :is(button[type=submit],button.isolate.rounded-full)", parsed["css"])
                self.assertEqual(parsed["colors"]["codeBackground"], pal.ui["bg"])
                self.assertEqual(parsed["colors"]["codeForeground"], pal.ui["fg"])
                self.assertEqual(parsed["colors"]["terminalBackground"], pal.ui["bg"])
                self.assertEqual(parsed["colors"]["terminalForeground"], pal.ui["fg"])
                self.assertEqual(parsed["colors"]["terminalCursor"], pal.ui["cursor"])
                self.assertEqual(parsed["colors"]["terminalSelection"], pal.ui["selection"])
                self.assertEqual(parsed["syntax"]["dark"]["keyword"]["color"], pal.syntax["keyword"])
                self.assertEqual(parsed["syntax"]["dark"]["string"]["color"], pal.syntax["string"])

                css = parsed["css"]
                self.assertIn(T3_CSS_START, css)
                self.assertIn(T3_CSS_END, css)
                self.assertIn(f"--diffs-addition-color-override:{pal.syntax['added']}", css)
                self.assertIn(".dark :is(.chat-markdown-codeblock,.shiki)", css)
                self.assertIn("[data-language=diff i],[data-language=patch i]", css)
                self.assertIn(f"color:{pal.ui['fg_muted']}!important", css)

                border_snippet = f"border-color:{pal.ui['border']}!important"
                if contrast_ratio(pal.ui["bg"], "#191919") < 1.06:
                    self.assertIn(border_snippet, css, f"expected low-contrast border for {pid}")
                else:
                    self.assertNotIn(border_snippet, css, f"unexpected border for {pid}")

                rendered2, _ = render_t3(pal, parsed, "t3-clawd-custom")
                self.assertEqual(rendered, rendered2)

    def test_shiki_rules_map_to_valid_palette_keys(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo, ctx = _make_isolated_env(td)
            cat = load_catalog(repo, ctx.xdg_config_home)
            pal = cat.palettes["monokai-pro"]
            self.assertEqual(len(SHIKI_GENERAL_RULES), 10)
            self.assertEqual(len(SHIKI_DIFF_RULES), 5)
            for _pairs, (tbl, key), _style in SHIKI_GENERAL_RULES:
                self.assertIn(key, getattr(pal, tbl))
            for _pairs, (tbl, key) in SHIKI_DIFF_RULES:
                self.assertIn(key, getattr(pal, tbl))

    def test_t3_base_validation_and_default_synthetic_base(self) -> None:
        for bad in ("global-theme", "system", "light", "dark", "../evil", "a" * 49, "BadCase"):
            with self.assertRaises(ConfigError):
                validate_t3_base_id(bad)

        with tempfile.TemporaryDirectory() as td:
            repo, ctx = _make_isolated_env(td)
            cat = load_catalog(repo, ctx.xdg_config_home)
            pal = cat.palettes["panda-syntax"]

            bid, bdata, origin, warns = resolve_t3_base(ctx, "default", pal)
            self.assertEqual(bid, "default")
            self.assertEqual(origin, "synthetic")
            self.assertEqual(warns, [])
            self.assertEqual(bdata["canvas"], pal.ui["bg"])
            self.assertEqual(bdata["accent"], pal.ui["accent"])

            rendered, _ = render_t3(pal, bdata, "default")
            parsed = json.loads(rendered)
            self.assertEqual(parsed["canvas"], pal.ui["bg"])
            self.assertEqual(parsed["accent"], pal.ui["accent"])

            bad_base = dict(synthetic_t3_default_base(pal), css='@import url("https://evil.example/x.css");')
            with self.assertRaises(RenderError):
                render_t3(pal, bad_base, "default")

            fb_id, _fb_data, fb_origin, fb_warns = resolve_t3_base(ctx, "missing-base", pal)
            self.assertEqual(fb_id, "t3-clawd-custom")
            self.assertEqual(fb_origin, "repo")
            self.assertTrue(any("not found" in w for w in fb_warns))

    def test_clawd_layout_css_matches_base_json(self) -> None:
        json_css = json.loads((REPO_ROOT / "t3" / "themes" / "t3-clawd-custom.json").read_text(encoding="utf-8"))["css"]
        raw_css = (REPO_ROOT / "t3" / "themes" / "clawd-layout.css").read_text(encoding="utf-8")
        body = raw_css.split("*/", 1)[1]
        norm_file = "\n".join(line.strip() for line in body.splitlines() if line.strip() and not line.strip().startswith("/*"))
        json_body = json_css[json_css.index("body {"):]
        norm_json = "\n".join(line.strip() for line in json_body.splitlines() if line.strip())
        self.assertEqual(norm_file, norm_json)


class TargetsAndCLITests(unittest.TestCase):
    def test_all_renderers_and_zed_players_placement(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo, ctx = _make_isolated_env(td)
            cat = load_catalog(repo, ctx.xdg_config_home)
            pal = cat.palettes["monokai-pro"]

            g = render_ghostty(pal)
            self.assertIn(f"background = {pal.ui['bg']}", g)
            self.assertIn(f"palette = 15={pal.ansi['c15']}", g)

            sh = render_shell(pal)
            self.assertIn("PALETTE=(", sh)

            tm = plistlib.loads(render_tmtheme(pal))
            self.assertEqual(tm["name"], "Global Theme")

            zed = json.loads(render_zed(pal))
            self.assertNotIn("players", zed)
            self.assertIn("players", zed["themes"][0]["style"])

            from theme.renderers import VSCODE_CHROME_DARK_MODERN

            vsc = json.loads(render_vscode_theme(pal))
            self.assertTrue(vsc["semanticHighlighting"])
            self.assertEqual(vsc["semanticTokenColors"]["function"], pal.syntax["function"])
            self.assertEqual(vsc["semanticTokenColors"]["variable"], pal.syntax["variable"])
            # Workbench chrome + accent stay locked to Dark Modern; editor + active tab follow palette
            self.assertEqual(vsc["colors"]["editor.background"], pal.ui["bg"])
            self.assertEqual(vsc["colors"]["tab.activeBackground"], pal.ui["bg"])
            self.assertEqual(vsc["colors"]["sideBar.background"], VSCODE_CHROME_DARK_MODERN["bg_chrome"])
            self.assertEqual(vsc["colors"]["statusBar.noFolderBackground"], VSCODE_CHROME_DARK_MODERN["bg_chrome"])
            self.assertEqual(vsc["colors"]["statusBar.debuggingBackground"], VSCODE_CHROME_DARK_MODERN["accent"])
            self.assertEqual(vsc["colors"]["focusBorder"], VSCODE_CHROME_DARK_MODERN["accent"])
            self.assertEqual(vsc["colors"]["button.background"], VSCODE_CHROME_DARK_MODERN["accent"])
            self.assertEqual(vsc["colors"]["titleBar.inactiveBackground"], VSCODE_CHROME_DARK_MODERN["bg_chrome"])
            self.assertEqual(zed["themes"][0]["name"], "Global Theme")

            sub_scheme = json.loads(render_sublime_scheme(pal))
            self.assertEqual(sub_scheme["name"], "Global Theme")
            sub_prefs = json.loads(render_sublime_prefs())
            self.assertEqual(sub_prefs["color_scheme"], "Packages/Dot/global-theme.sublime-color-scheme")

            vsix = build_vscode_vsix(pal)
            with zipfile.ZipFile(io.BytesIO(vsix), "r") as zf:
                names = set(zf.namelist())
                self.assertEqual(
                    names,
                    {"[Content_Types].xml", "extension.vsixmanifest", "extension/package.json", "extension/themes/global-theme.json"},
                )
                pkg = json.loads(zf.read("extension/package.json"))
                self.assertTrue(pkg["contributes"]["themes"][0]["_watch"])
            self.assertEqual(vsix, build_vscode_vsix(pal))

    def test_bat_and_delta_decoupled_and_unmanaged_config_protected(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo, ctx = _make_isolated_env(td)
            bat_cfg_dir = ctx.xdg_config_home / "bat"
            bat_cfg_file = bat_cfg_dir / "config"
            bat_cache_dir = ctx.home / ".cache" / "bat"
            bat_cfg_dir.mkdir(parents=True)
            bat_cache_dir.mkdir(parents=True)

            bat_cfg_file.write_text("--style=plain\n", encoding="utf-8")
            ctx.delta_gitconfig_path.parent.mkdir(parents=True)
            ctx.delta_gitconfig_path.write_text(f"{BAT_MANAGED_HEADER}\n[delta]\n\tsyntax-theme = global-theme\n", encoding="utf-8")

            def fake_run(argv):
                cmd = argv[0]
                if cmd == "/fake/bat":
                    if argv[1:] == ["--config-dir"]:
                        return subprocess.CompletedProcess(argv, 0, str(bat_cfg_dir) + "\n", "")
                    if argv[1:] == ["--config-file"]:
                        return subprocess.CompletedProcess(argv, 0, str(bat_cfg_file) + "\n", "")
                    if argv[1:] == ["--cache-dir"]:
                        return subprocess.CompletedProcess(argv, 0, str(bat_cache_dir) + "\n", "")
                    if argv[1:] == ["--list-themes"]:
                        return subprocess.CompletedProcess(argv, 0, "Monokai Extended\nglobal-theme\n", "")
                    if argv[1:] == ["cache", "--build"]:
                        (bat_cache_dir / "themes.bin").write_bytes(b"cache")
                        return subprocess.CompletedProcess(argv, 0, "", "")
                if cmd == "/fake/delta" and argv[1:] == ["--list-syntax-themes"]:
                    return subprocess.CompletedProcess(argv, 0, "dark\tDracula\n", "")
                return subprocess.CompletedProcess(argv, 1, "", "unexpected")

            ctx.which = lambda n, _e=(): f"/fake/{n}" if n in ("bat", "delta") else None
            ctx.run_cmd = fake_run

            cat = load_catalog(repo, ctx.xdg_config_home)
            eff = resolve_effective(load_shared_config(shared_config_path(repo)), SelectionDoc(), cat)
            res = apply_effective(ctx, eff, cat, apps=["bat"])[0]
            self.assertEqual(res.status, "applied")
            self.assertEqual(bat_cfg_file.read_text(encoding="utf-8"), "--style=plain\n")
            self.assertTrue(any("unmanaged" in w for w in res.warnings))
            self.assertFalse(ctx.delta_gitconfig_path.exists())
            self.assertTrue(any("removed stale" in w for w in res.warnings))

            def fake_run_ok(argv):
                if argv[0] == "/fake/delta":
                    return subprocess.CompletedProcess(argv, 0, "dark\tDracula\ndark\tglobal-theme\n", "")
                return fake_run(argv)

            ctx.run_cmd = fake_run_ok
            res2 = apply_effective(ctx, eff, cat, apps=["bat"])[0]
            self.assertEqual(res2.status, "applied")
            self.assertTrue(ctx.delta_gitconfig_path.is_file())
            self.assertIn("syntax-theme = global-theme", ctx.delta_gitconfig_path.read_text(encoding="utf-8"))

    def test_vscode_install_and_inplace_update(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo, ctx = _make_isolated_env(td)
            ext_dir = ctx.home / ".vscode" / "extensions" / "dot.dot-theme-1.0.0"
            installed = {"done": False}
            install_calls = {"count": 0}

            def fake_run(argv):
                if argv[1:] == ["--locate-extension", "dot.dot-theme"]:
                    if installed["done"]:
                        return subprocess.CompletedProcess(argv, 0, str(ext_dir) + "\n", "")
                    return subprocess.CompletedProcess(argv, 1, "", "")
                if len(argv) >= 4 and argv[1] == "--install-extension":
                    install_calls["count"] += 1
                    vsix_path = Path(argv[2])
                    self.assertEqual(vsix_path.suffix, ".vsix")
                    with zipfile.ZipFile(vsix_path, "r") as zf:
                        ext_dir.mkdir(parents=True, exist_ok=True)
                        (ext_dir / "themes").mkdir(exist_ok=True)
                        (ext_dir / "package.json").write_bytes(zf.read("extension/package.json"))
                        (ext_dir / "themes" / "global-theme.json").write_bytes(zf.read("extension/themes/global-theme.json"))
                    installed["done"] = True
                    return subprocess.CompletedProcess(argv, 0, "installed\n", "")
                return subprocess.CompletedProcess(argv, 1, "", "unexpected")

            ctx.which = lambda n, _e=(): "/fake/code" if n == "code" else None
            ctx.run_cmd = fake_run

            cat = load_catalog(repo, ctx.xdg_config_home)
            eff1 = resolve_effective(SelectionDoc(default="monokai-pro"), SelectionDoc(), cat)
            r1 = apply_effective(ctx, eff1, cat, apps=["vscode"])[0]
            self.assertEqual(r1.status, "applied")
            self.assertEqual(install_calls["count"], 1)

            eff2 = resolve_effective(SelectionDoc(default="panda-syntax"), SelectionDoc(), cat)
            r2 = apply_effective(ctx, eff2, cat, apps=["vscode"])[0]
            self.assertEqual(r2.status, "applied")
            self.assertEqual(install_calls["count"], 1)
            theme_data = json.loads((ext_dir / "themes" / "global-theme.json").read_text(encoding="utf-8"))
            self.assertEqual(theme_data["colors"]["editor.background"], cat.palettes["panda-syntax"].ui["bg"])

    def test_ghostty_sigusr2_linux_only_and_gated_on_version_1_2(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo, ctx = _make_isolated_env(td)
            pkill_calls: list = []

            def make_runner(ver: str):
                def _run(argv):
                    if argv[0] == "/fake/ghostty" and argv[1:] == ["+version"]:
                        return subprocess.CompletedProcess(argv, 0, f"Ghostty {ver}\n", "")
                    if argv[0] == "/fake/pkill":
                        pkill_calls.append(list(argv))
                        return subprocess.CompletedProcess(argv, 0, "", "")
                    return subprocess.CompletedProcess(argv, 1, "", "")
                return _run

            ctx.which = lambda n, _e=(): f"/fake/{n}" if n in ("ghostty", "pkill") else None
            cat = load_catalog(repo, ctx.xdg_config_home)

            # macOS Ghostty 1.4.0 never uses SIGUSR2 and always shows Cmd+Shift+, hint
            ctx.os_name = "macos"
            ctx.run_cmd = make_runner("1.4.0")
            eff_mac = resolve_effective(SelectionDoc(default="monokai-pro"), SelectionDoc(), cat)
            r_mac = apply_effective(ctx, eff_mac, cat, apps=["ghostty"])[0]
            self.assertEqual(r_mac.status, "applied")
            self.assertEqual(pkill_calls, [])
            self.assertTrue(any("Cmd+Shift+," in h for h in r_mac.hints))

            # Linux Ghostty < 1.2 shows Ctrl+Shift+, hint without SIGUSR2
            ctx.os_name = "linux"
            ctx.run_cmd = make_runner("1.1.3")
            eff1 = resolve_effective(SelectionDoc(default="panda-syntax"), SelectionDoc(), cat)
            r1 = apply_effective(ctx, eff1, cat, apps=["ghostty"])[0]
            self.assertEqual(r1.status, "applied")
            self.assertEqual(pkill_calls, [])
            self.assertTrue(any("Ctrl+Shift+," in h for h in r1.hints))

            # Linux Ghostty >= 1.2 auto-reloads via SIGUSR2
            ctx.run_cmd = make_runner("1.2.0")
            eff2 = resolve_effective(SelectionDoc(default="blume"), SelectionDoc(), cat)
            r2 = apply_effective(ctx, eff2, cat, apps=["ghostty"])[0]
            self.assertEqual(r2.status, "applied")
            self.assertEqual(r2.hints, ())
            self.assertEqual(pkill_calls, [["/fake/pkill", "-USR2", "-x", "-U", str(os.getuid()), "ghostty"]])

    def test_sublime_jsonc_status_and_safety_guards(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo, ctx = _make_isolated_env(td)
            ctx.which = lambda n, _e=(): "/fake/subl" if n == "subl" else None
            user_prefs = ctx.sublime_packages_dir / "User" / "Preferences.sublime-settings"
            user_prefs.parent.mkdir(parents=True)
            user_prefs.write_text(
                '{\n\t// comment\n\t"ignored_packages": ["Vintage",],\n\t"color_scheme": "Mariana.sublime-color-scheme",\n}\n',
                encoding="utf-8",
            )
            parsed = json.loads(strip_jsonc(user_prefs.read_text(encoding="utf-8")))
            self.assertEqual(parsed["color_scheme"], "Mariana.sublime-color-scheme")

            cat = load_catalog(repo, ctx.xdg_config_home)
            eff = resolve_effective(load_shared_config(shared_config_path(repo)), SelectionDoc(), cat)
            _rows, warns = collect_status_diagnostics(ctx, eff, cat)
            self.assertTrue(any("overrides color_scheme" in w for w in warns))

            sym = ctx.xdg_config_home / "dot" / "palette.sh"
            sym.parent.mkdir(parents=True, exist_ok=True)
            sym.symlink_to("/tmp/elsewhere")
            with self.assertRaises(ThemeIOError):
                safe_atomic_write(sym, b"data", repo_root=repo)

            sneaky_dir = ctx.home / "sneaky"
            sneaky_dir.symlink_to(repo / "themes")
            with self.assertRaises(ThemeIOError):
                safe_atomic_write(sneaky_dir / "evil.txt", b"x", repo_root=repo)

            bad_lock = ctx.xdg_state_home / "dot" / "bad.lock"
            bad_lock.parent.mkdir(parents=True, exist_ok=True)
            bad_lock.symlink_to("/tmp/other")
            with self.assertRaises(ThemeIOError), FileLock(bad_lock, repo_root=repo):
                pass

            with FileLock(ctx.lock_path, repo_root=repo), self.assertRaises(ThemeLockError), FileLock(
                ctx.lock_path, repo_root=repo
            ):
                pass

    def test_active_theme_drift_warnings_on_apply_and_status(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo, ctx = _make_isolated_env(td)
            cat = load_catalog(repo, ctx.xdg_config_home)
            eff = resolve_effective(SelectionDoc(default="panda-syntax"), SelectionDoc(), cat)

            # Pretend Zed, Sublime, VS Code, and T3 are installed
            ext_dir = ctx.home / ".vscode" / "extensions" / "dot.dot-theme-1.0.0"
            (ext_dir / "themes").mkdir(parents=True)
            (ext_dir / "package.json").write_text(render_vscode_package_json(), encoding="utf-8")
            ctx.which = lambda n, _e=(): f"/fake/{n}" if n in ("zed", "subl", "code") else None
            ctx.run_cmd = lambda argv: (
                subprocess.CompletedProcess(argv, 0, str(ext_dir) + "\n", "")
                if argv[:2] == ["/fake/code", "--locate-extension"]
                else subprocess.CompletedProcess(argv, 1, "", "")
            )
            ctx.t3_userdata_dir.mkdir(parents=True)

            # 1) Wrong active theme in every app -> warns on apply AND status
            ctx.zed_settings_path.parent.mkdir(parents=True, exist_ok=True)
            ctx.zed_settings_path.write_text('{"theme": {"mode": "system", "dark": "One Dark"}}\n', encoding="utf-8")
            user_prefs = ctx.sublime_packages_dir / "User" / "Preferences.sublime-settings"
            user_prefs.parent.mkdir(parents=True, exist_ok=True)
            user_prefs.write_text('{"color_scheme": "Mariana.sublime-color-scheme"}\n', encoding="utf-8")
            ctx.vscode_settings_path.parent.mkdir(parents=True, exist_ok=True)
            ctx.vscode_settings_path.write_text('{"workbench.colorTheme": "Default Dark Modern"}\n', encoding="utf-8")
            ctx.t3_settings_path.write_text('{"defaultTheme": "monokai"}\n', encoding="utf-8")

            results_list = apply_effective(ctx, eff, cat, apps=["zed", "sublime", "vscode", "t3"])
            results = {r.app: r for r in results_list}
            self.assertIn("One Dark", results["zed"].inactive_reason)
            self.assertIn("Mariana", results["sublime"].inactive_reason)
            self.assertIn("Default Dark Modern", results["vscode"].inactive_reason)
            self.assertIn("monokai", results["t3"].inactive_reason)
            # Suppress misleading VS Code reload hint when VS Code isn't on Global Theme
            self.assertEqual(results["vscode"].hints, ())

            # Compact CLI summary groups inactive apps cleanly (no false green Updated)
            buf = io.StringIO()
            with mock.patch("sys.stdout", buf):
                self.assertEqual(_print_results(results_list, home=ctx.home, catalog=cat, effective=eff), 0)
            out_txt = buf.getvalue()
            self.assertNotIn("Updated", out_txt)
            self.assertIn("Inactive", out_txt)
            self.assertIn("zed, sublime, vscode, t3", out_txt)
            self.assertIn("using 'One Dark'", out_txt)
            self.assertIn("overrides color_scheme ('Mariana')", out_txt)

            # Picker renders `!` tab badge + impact-bar warning cleanly with exact frame width
            inact_map = detect_inactive_apps(ctx)
            self.assertEqual(set(inact_map.keys()), {"zed", "sublime", "vscode", "t3"})
            f_main = render_picker_frame(
                ordered_ids=cat.ordered_ids(),
                catalog=cat,
                tab_idx=0,
                cursor=0,
                main_palette_id="panda-syntax",
                exceptions={},
                inactive_apps=inact_map,
                size=(120, 32),
            )
            self.assertIn("sublime!", f_main)
            self.assertIn("inactive: zed, sublime, vscode, t3", f_main)
            f_sub = render_picker_frame(
                ordered_ids=cat.ordered_ids(),
                catalog=cat,
                tab_idx=4,  # sublime
                cursor=0,
                main_palette_id="panda-syntax",
                exceptions={},
                inactive_apps=inact_map,
                size=(120, 32),
            )
            self.assertIn("Not on 'Global Theme'", f_sub)
            for idx, ln in enumerate(f_sub[len("\x1b[H") :].split("\n")):
                self.assertEqual(_vis_len(ln), 120, f"width mismatch row {idx}")

            # Second apply (file already exists) still flags T3 when defaultTheme != global-theme
            r_t3_again = apply_effective(ctx, eff, cat, apps=["t3"])[0]
            self.assertIn("monokai", r_t3_again.inactive_reason)

            status_rows, status_warns = collect_status_diagnostics(ctx, eff, cat)
            row_states = {app_name: st for app_name, _pid, _src, st in status_rows}
            for app_name in ("zed", "sublime", "vscode", "t3"):
                self.assertEqual(row_states[app_name], "inactive")
            self.assertTrue(any("Zed:" in w for w in status_warns))
            self.assertTrue(any("Sublime:" in w for w in status_warns))
            self.assertTrue(any("VS Code:" in w for w in status_warns))
            self.assertTrue(any("T3 Code:" in w for w in status_warns))
            # Sublime note does not duplicate User/Preferences.sublime-settings
            sub_warns = [w for w in status_warns if w.startswith("Sublime:")]
            self.assertEqual(sub_warns[0].count("User/Preferences.sublime-settings"), 1)

            # Unset Zed theme.dark and T3 defaultTheme never leak Python 'None'
            ctx.zed_settings_path.write_text('{"theme": {"mode": "system"}}\n', encoding="utf-8")
            ctx.t3_settings_path.write_text('{}\n', encoding="utf-8")
            unset_inact = detect_inactive_apps(ctx)
            self.assertIn("theme.dark not set", unset_inact["zed"])
            self.assertNotIn("None", unset_inact["zed"])
            self.assertIn("unset", unset_inact["t3"])
            self.assertNotIn("None", unset_inact["t3"])

            # 2) Properly pointed at Global Theme -> zero warnings & empty inactive_reason
            ctx.zed_settings_path.write_text('{"theme": {"mode": "system", "dark": "Global Theme"}}\n', encoding="utf-8")
            user_prefs.write_text('{"font_size": 16}\n', encoding="utf-8")
            ctx.vscode_settings_path.write_text('{"workbench.colorTheme": "Global Theme"}\n', encoding="utf-8")
            ctx.t3_settings_path.write_text('{"defaultTheme": "global-theme"}\n', encoding="utf-8")

            results_ok = {r.app: r for r in apply_effective(ctx, eff, cat, apps=["zed", "sublime", "vscode", "t3"])}
            for app_name in ("zed", "sublime", "vscode", "t3"):
                self.assertEqual(results_ok[app_name].warnings, (), f"unexpected warning for {app_name}")
                self.assertEqual(results_ok[app_name].inactive_reason, "", f"unexpected inactive_reason for {app_name}")

            self.assertEqual(detect_inactive_apps(ctx), {})
            _rows2, status_warns2 = collect_status_diagnostics(ctx, eff, cat)
            self.assertEqual(status_warns2, [])

            # 3) delta.syntax-theme drift detection on `bat` target
            ctx.delta_gitconfig_path.parent.mkdir(parents=True, exist_ok=True)
            ctx.delta_gitconfig_path.write_text("# Managed by bin/theme\n[delta]\n\tsyntax-theme = global-theme\n", encoding="utf-8")
            ctx.which = lambda name, _dirs=(): f"/usr/bin/{name}" if name in ("bat", "delta", "git") else None
            git_calls: list[list[str]] = []

            def _fake_git(argv: Sequence[str], rc: int, out: str) -> subprocess.CompletedProcess:
                git_calls.append(list(argv))
                return subprocess.CompletedProcess(list(argv), rc, out, "")

            ctx.run_cmd = lambda argv: _fake_git(argv, 1, "")
            delta_inact = detect_inactive_apps(ctx)
            self.assertIn("bat", delta_inact)
            self.assertIn("delta.gitconfig", delta_inact["bat"])
            self.assertIn("--includes", git_calls[-1])

            ctx.run_cmd = lambda argv: _fake_git(argv, 0, "global-theme\n")
            self.assertNotIn("bat", detect_inactive_apps(ctx))

    def test_shell_palette_script_passes_bash_n(self) -> None:
        bash = shutil.which("bash")
        if not bash:
            self.skipTest("bash unavailable")
        res = subprocess.run(
            [bash, "-n", str(REPO_ROOT / "shell" / ".palette.sh")],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(res.returncode, 0, res.stderr)

    def test_cli_workflows_set_follow_reset_seed_and_typos(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo, ctx = _make_isolated_env(td)
            ctx.t3_userdata_dir.mkdir(parents=True)
            ctx.app_dirs = (ctx.home / "Applications",)
            (ctx.home / "Applications" / "Zed.app").mkdir(parents=True)
            _write_fake_palette(ctx.xdg_config_home / "dot" / "palettes", "nosferatu")
            env = {
                **os.environ,
                "HOME": str(ctx.home),
                "XDG_CONFIG_HOME": str(ctx.xdg_config_home),
                "XDG_STATE_HOME": str(ctx.xdg_state_home),
                "T3CODE_HOME": str(ctx.t3code_home),
                "NO_COLOR": "1",
            }
            with mock.patch.dict(os.environ, env, clear=True):
                # Typo suggestion
                err = io.StringIO()
                with mock.patch("sys.stderr", err):
                    self.assertEqual(theme_main(["set", "bluem"], ctx=ctx), 1)
                self.assertIn("did you mean: blume", err.getvalue())

                # Set main + comma-separated app exception (100% hermetic — zero host binaries invoked)
                with mock.patch("sys.stdout", io.StringIO()):
                    self.assertEqual(theme_main(["set", "dark-modern"], ctx=ctx), 0)
                    self.assertEqual(theme_main(["set", "velvet-dream", "--app", "ghostty,shell"], ctx=ctx), 0)
                doc, _ = load_local_config(local_config_path(ctx.xdg_config_home))
                self.assertEqual(doc.default, "dark-modern")
                self.assertEqual(doc.apps_dict(), {"ghostty": "velvet-dream", "shell": "velvet-dream"})

                # `theme follow shell` removes ONLY shell's exception
                with mock.patch("sys.stdout", io.StringIO()):
                    self.assertEqual(theme_main(["follow", "shell"], ctx=ctx), 0)
                doc2, _ = load_local_config(local_config_path(ctx.xdg_config_home))
                self.assertEqual(doc2.apps_dict(), {"ghostty": "velvet-dream"})

                # `theme set blume --all` sets main AND clears remaining exceptions
                with mock.patch("sys.stdout", io.StringIO()):
                    self.assertEqual(theme_main(["set", "blume", "--all"], ctx=ctx), 0)
                doc3, _ = load_local_config(local_config_path(ctx.xdg_config_home))
                self.assertEqual(doc3.default, "blume")
                self.assertEqual(doc3.apps_dict(), {})

                # `theme seed` rejects private palette, accepts repo palette
                err_seed = io.StringIO()
                with mock.patch("sys.stderr", err_seed):
                    self.assertEqual(theme_main(["seed", "nosferatu"], ctx=ctx), 1)
                self.assertIn("private-only", err_seed.getvalue())

                with mock.patch("sys.stdout", io.StringIO()):
                    self.assertEqual(theme_main(["seed", "panda-syntax"], ctx=ctx), 0)
                self.assertEqual(load_shared_config(shared_config_path(repo)).default, "panda-syntax")

                # `theme reset` removes theme.toml and follows seed (panda-syntax)
                with mock.patch("sys.stdout", io.StringIO()):
                    self.assertEqual(theme_main(["reset"], ctx=ctx), 0)
                self.assertFalse(local_config_path(ctx.xdg_config_home).exists())
                zed_doc = json.loads(ctx.zed_theme_path.read_text(encoding="utf-8"))
                self.assertEqual(zed_doc["themes"][0]["style"]["editor.background"], "#292A2B")

                # Invalid local t3-base is rejected BEFORE writing theme.toml
                bad_t3 = ctx.t3_themes_dir / "broken-base.json"
                bad_t3.parent.mkdir(parents=True, exist_ok=True)
                bad_t3.write_text('{"name":"Bad","appearance":"light"}\n', encoding="utf-8")
                err_t3 = io.StringIO()
                with mock.patch("sys.stderr", err_t3):
                    self.assertEqual(theme_main(["t3-base", "broken-base"], ctx=ctx), 1)
                self.assertFalse(local_config_path(ctx.xdg_config_home).exists())

                # `t3-base default` works cleanly
                with mock.patch("sys.stdout", io.StringIO()):
                    self.assertEqual(theme_main(["t3-base", "default"], ctx=ctx), 0)
                self.assertTrue(ctx.t3_active_path.is_file())

                # Malformed theme.toml is protected from silent overwrite until explicit `theme reset`
                lpath = local_config_path(ctx.xdg_config_home)
                lpath.write_text("default = [broken\n", encoding="utf-8")
                err_mal = io.StringIO()
                with mock.patch("sys.stderr", err_mal):
                    self.assertEqual(theme_main(["set", "panda-syntax"], ctx=ctx), 1)
                self.assertIn("malformed", err_mal.getvalue())
                self.assertEqual(lpath.read_text(encoding="utf-8"), "default = [broken\n")
                with mock.patch("sys.stdout", io.StringIO()):
                    self.assertEqual(theme_main(["reset"], ctx=ctx), 0)
                self.assertFalse(lpath.exists())

    def test_io_safety_case_alias_and_jsonc_edge_cases(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo, _ctx = _make_isolated_env(td)
            # On case-insensitive filesystems (macOS APFS), uppercase alias of repo must still be refused
            upper_repo = Path(str(repo).upper())
            if upper_repo.exists() and os.path.samefile(str(upper_repo), str(repo)):
                with self.assertRaises(ThemeIOError):
                    safe_atomic_write(upper_repo / "themes" / "active.toml", b"oops", repo_root=repo)

            # JSONC edge cases: URLs, comment tokens in strings, escaped quotes, comments before trailing commas
            raw = (
                '{\n'
                '  "url": "https://example.com/a/*b*/c",\n'
                '  "quoted": "hello \\"//not a comment\\",}",\n'
                '  // line comment\n'
                '  "arr": [1, 2, /* inline */ ],\n'
                '}\n'
            )
            parsed = json.loads(strip_jsonc(raw))
            self.assertEqual(parsed["url"], "https://example.com/a/*b*/c")
            self.assertEqual(parsed["quoted"], 'hello "//not a comment",}')
            self.assertEqual(parsed["arr"], [1, 2])

    def test_linux_paths_generator_apps_pkill_fail_and_delta_guard(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo, ctx = _make_isolated_env(td)
            ctx.os_name = "linux"
            ctx.app_dirs = ()
            self.assertEqual(ctx.sublime_packages_dir, ctx.xdg_config_home / "sublime-text" / "Packages")
            self.assertEqual(ctx.vscode_settings_path, ctx.xdg_config_home / "Code" / "User" / "settings.json")

            # Generator passed as apps= must not exhaust inside comprehension
            ctx.t3_userdata_dir.mkdir(parents=True)
            ctx.which = lambda n, _e=(): f"/usr/bin/{n}" if n in ("ghostty", "pkill", "zed") else None

            def linux_run(argv):
                if argv[0] == "/usr/bin/ghostty":
                    return subprocess.CompletedProcess(argv, 0, "Ghostty 1.2.0\n", "")
                if argv[0] == "/usr/bin/pkill":
                    return subprocess.CompletedProcess(argv, 1, "", "no process")
                return subprocess.CompletedProcess(argv, 1, "", "")

            ctx.run_cmd = linux_run
            cat = load_catalog(repo, ctx.xdg_config_home)
            eff = resolve_effective(SelectionDoc(default="panda-syntax"), SelectionDoc(), cat)
            res = {r.app: r for r in apply_effective(ctx, eff, cat, apps=iter(["ghostty", "shell", "t3"]))}
            self.assertEqual(set(res.keys()), {"ghostty", "shell", "t3"})
            # Failed pkill falls back to Linux reload shortcut hint
            self.assertTrue(any("Ctrl+Shift+," in h for h in res["ghostty"].hints))
            # Updating shell alongside t3 emits Shell (apply_palette) hint
            self.assertTrue(any("apply_palette" in h for h in res["shell"].hints))

            # Unmanaged delta.gitconfig is protected from overwrite
            ctx.delta_gitconfig_path.parent.mkdir(parents=True, exist_ok=True)
            ctx.delta_gitconfig_path.write_text("[delta]\n\tsyntax-theme = CustomUser\n", encoding="utf-8")
            bat_cfg = ctx.xdg_config_home / "bat"
            bat_cache = ctx.home / ".cache" / "bat"
            bat_cfg.mkdir(parents=True)
            bat_cache.mkdir(parents=True)
            ctx.which = lambda n, _e=(): f"/usr/bin/{n}" if n in ("bat", "delta") else None

            def bat_delta_run(argv):
                if argv[0] == "/usr/bin/bat":
                    if argv[1:] == ["--config-dir"]:
                        return subprocess.CompletedProcess(argv, 0, str(bat_cfg) + "\n", "")
                    if argv[1:] == ["--config-file"]:
                        return subprocess.CompletedProcess(argv, 0, str(bat_cfg / "config") + "\n", "")
                    if argv[1:] == ["--cache-dir"]:
                        return subprocess.CompletedProcess(argv, 0, str(bat_cache) + "\n", "")
                    if argv[1:] == ["cache", "--build"]:
                        (bat_cache / "themes.bin").write_bytes(b"ok")
                        return subprocess.CompletedProcess(argv, 0, "", "")
                    if argv[1:] == ["--list-themes"]:
                        return subprocess.CompletedProcess(argv, 0, "global-theme\n", "")
                if argv[0] == "/usr/bin/delta":
                    return subprocess.CompletedProcess(argv, 0, "dark\tglobal-theme\n", "")
                return subprocess.CompletedProcess(argv, 1, "", "")

            ctx.run_cmd = bat_delta_run
            r_bat = apply_effective(ctx, eff, cat, apps=["bat"])[0]
            self.assertTrue(any("unmanaged" in w and "delta.gitconfig" in w for w in r_bat.warnings))
            self.assertIn("CustomUser", ctx.delta_gitconfig_path.read_text(encoding="utf-8"))

            # VS Code fast path reads extensions.json without invoking `code --locate-extension`
            ext_dir = ctx.home / ".vscode" / "extensions" / "dot.dot-theme-1.0.0"
            (ext_dir / "themes").mkdir(parents=True)
            (ext_dir / "package.json").write_text(render_vscode_package_json(), encoding="utf-8")
            (ctx.home / ".vscode" / "extensions" / "extensions.json").write_text(
                json.dumps([{"identifier": {"id": "dot.dot-theme"}, "location": {"path": str(ext_dir)}}]),
                encoding="utf-8",
            )
            locate_calls = []
            ctx.which = lambda n, _e=(): "/usr/bin/code" if n == "code" else None
            ctx.run_cmd = lambda argv: (locate_calls.append(argv), subprocess.CompletedProcess(argv, 1, "", ""))[1]
            r_vs = apply_effective(ctx, eff, cat, apps=["vscode"])[0]
            self.assertEqual(r_vs.status, "applied")
            self.assertEqual(locate_calls, [])

            # Broken T3 base in status returns error state instead of raising RenderError
            bad_t3 = ctx.t3_themes_dir / "evil-css.json"
            bad_t3.parent.mkdir(parents=True, exist_ok=True)
            bad_t3.write_text('{"name":"Evil","appearance":"dark","css":"@import url(https://x.test/a.css);"}\n', encoding="utf-8")
            eff_bad = resolve_effective(SelectionDoc(default="panda-syntax"), SelectionDoc(t3_base="evil-css"), cat, local_exists=True)
            rows, _warns = collect_status_diagnostics(ctx, eff_bad, cat)
            t3_row = next(r for r in rows if r[0] == "t3")
            self.assertTrue(t3_row[3].startswith("error ("))


class TabbedPickerTests(unittest.TestCase):
    def test_key_parser_navigation_tabs_and_help(self) -> None:
        self.assertEqual(parse_key_bytes(b"\x1b"), "cancel")
        self.assertEqual(parse_key_bytes(b"\x1b[A"), "up")
        self.assertEqual(parse_key_bytes(b"\x1bOA"), "up")
        self.assertEqual(parse_key_bytes(b"k"), "up")
        self.assertEqual(parse_key_bytes(b"\x1b[B"), "down")
        self.assertEqual(parse_key_bytes(b"\x1bOB"), "down")
        self.assertEqual(parse_key_bytes(b"j"), "down")
        self.assertEqual(parse_key_bytes(b"\x1b[C"), "tab_next")
        self.assertEqual(parse_key_bytes(b"\t"), "tab_next")
        self.assertEqual(parse_key_bytes(b"l"), "tab_next")
        self.assertEqual(parse_key_bytes(b"\x1b[D"), "tab_prev")
        self.assertEqual(parse_key_bytes(b"\x1b[Z"), "tab_prev")
        self.assertEqual(parse_key_bytes(b"h"), "tab_prev")
        self.assertEqual(parse_key_bytes(b"0"), "tab:0")
        self.assertEqual(parse_key_bytes(b"6"), "tab:6")
        self.assertEqual(parse_key_bytes(b"?"), "help")
        self.assertEqual(parse_key_bytes(b"\r"), "enter")
        self.assertEqual(parse_key_bytes(b" "), "select")
        self.assertEqual(parse_key_bytes(b"\x03"), "cancel")

    def test_osc_mode_gating_across_terminals(self) -> None:
        self.assertEqual(detect_osc_mode({"TERM": "xterm-ghostty", "TERM_PROGRAM": "ghostty"}, ["ghostty"]), "ghostty")
        self.assertEqual(detect_osc_mode({"TERM": "xterm-ghostty", "TERM_PROGRAM": "ghostty"}, ["shell"]), "none")
        self.assertEqual(detect_osc_mode({"TERM": "xterm-256color"}, ["shell"]), "shell")
        self.assertEqual(detect_osc_mode({"TERM": "xterm-256color"}, ["ghostty"]), "none")
        self.assertEqual(detect_osc_mode({"TERM": "xterm-256color"}, ["zed", "t3"]), "none")
        self.assertEqual(detect_osc_mode({"TERM": "xterm-256color", "SSH_CONNECTION": "1 2 3 4"}, ["shell"]), "none")
        self.assertEqual(detect_osc_mode({"TERM": "xterm-256color", "TMUX": "/tmp/tmux"}, ["shell"]), "none")

    def test_picker_requires_tty_fails_fast(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            _repo, ctx = _make_isolated_env(td)
            err = io.StringIO()
            with mock.patch("sys.stderr", err):
                rc = run_picker(ctx, stdin=io.StringIO(""), stdout=io.StringIO())
            self.assertEqual(rc, 1)
            self.assertIn("requires a TTY", err.getvalue())

    def test_preview_transaction_rollback_unlinks_new_and_protects_external_edits(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo, ctx = _make_isolated_env(td)
            ctx.t3_userdata_dir.mkdir(parents=True)
            cat = load_catalog(repo, ctx.xdg_config_home)
            seed = load_shared_config(shared_config_path(repo))
            eff = resolve_effective(seed, SelectionDoc(default="panda-syntax"), cat, local_exists=True)

            ctx.zed_theme_path.parent.mkdir(parents=True)
            ctx.zed_theme_path.write_bytes(b"original-zed\n")

            tx = PreviewTransaction(ctx=ctx, live_apps=("zed", "sublime", "t3"))
            tx.capture_initial()
            tx.preview_effective(eff, catalog=cat, target_apps=("zed", "sublime", "t3"))

            self.assertTrue(ctx.sublime_scheme_path.is_file())
            self.assertTrue(ctx.t3_active_path.is_file())
            self.assertNotEqual(ctx.zed_theme_path.read_bytes(), b"original-zed\n")

            ctx.t3_active_path.write_bytes(b'{"external":"edit"}\n')
            warns = tx.rollback()
            self.assertEqual(ctx.zed_theme_path.read_bytes(), b"original-zed\n")
            self.assertFalse(ctx.sublime_scheme_path.exists())
            self.assertEqual(ctx.t3_active_path.read_bytes(), b'{"external":"edit"}\n')
            self.assertTrue(any("external edit" in w for w in warns))

    def test_four_everyday_journeys_and_tab_switch_rollback(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo, ctx = _make_isolated_env(td)
            ctx.t3_userdata_dir.mkdir(parents=True)

            # Journey 1: Main switch -> home (blume) -> Enter
            with mock.patch("sys.stdout", io.StringIO()):
                keys1 = iter(["home", "enter"])
                self.assertEqual(
                    run_picker(ctx, stdout=io.StringIO(), env={"TERM": "xterm-256color"}, read_key_fn=lambda _fd, _to: next(keys1, "cancel")),
                    0,
                )
            d1, _ = load_local_config(local_config_path(ctx.xdg_config_home))
            self.assertEqual(d1.default, "blume")
            self.assertEqual(d1.apps_dict(), {"ghostty": "ember-dread", "shell": "ember-dread"})

            # Journey 2: Keep bat on dark-modern (press '2' for bat tab, home, move to dark-modern, Enter)
            # Items on bat tab: [0]=FOLLOW_MAIN, [1]=blume, [2]=catppuccin, [3]=dark-modern
            with mock.patch("sys.stdout", io.StringIO()):
                keys2 = iter(["tab:2", "home", "down", "down", "down", "enter"])
                self.assertEqual(
                    run_picker(ctx, stdout=io.StringIO(), env={"TERM": "xterm-256color"}, read_key_fn=lambda _fd, _to: next(keys2, "cancel")),
                    0,
                )
            d2, _ = load_local_config(local_config_path(ctx.xdg_config_home))
            self.assertEqual(d2.default, "blume")
            self.assertEqual(d2.apps_dict(), {"bat": "dark-modern", "ghostty": "ember-dread", "shell": "ember-dread"})

            cat = load_catalog(repo, ctx.xdg_config_home)
            last_pid = cat.ordered_ids()[-1]

            # Journey 3: Switch Main to end (last_pid) -> bat stays on dark-modern!
            with mock.patch("sys.stdout", io.StringIO()):
                keys3 = iter(["end", "enter"])
                self.assertEqual(
                    run_picker(ctx, stdout=io.StringIO(), env={"TERM": "xterm-256color"}, read_key_fn=lambda _fd, _to: next(keys3, "cancel")),
                    0,
                )
            d3, _ = load_local_config(local_config_path(ctx.xdg_config_home))
            self.assertEqual(d3.default, last_pid)
            self.assertEqual(d3.apps_dict(), {"bat": "dark-modern", "ghostty": "ember-dread", "shell": "ember-dread"})

            # Equal-value exception preserved: pick last_pid explicitly on t3 tab (tab:6)
            with mock.patch("sys.stdout", io.StringIO()):
                keys_eq = iter(["tab:6", "end", "enter"])
                self.assertEqual(
                    run_picker(ctx, stdout=io.StringIO(), env={"TERM": "xterm-256color"}, read_key_fn=lambda _fd, _to: next(keys_eq, "cancel")),
                    0,
                )
            d_eq, _ = load_local_config(local_config_path(ctx.xdg_config_home))
            self.assertEqual(d_eq.apps_dict()["t3"], last_pid)

            # Tab switching discards uncommitted live preview from previous tab
            orig_zed_bytes = ctx.zed_theme_path.read_bytes()
            keys_sw = iter(["home", None, "tab:6", "cancel"])
            with mock.patch("theme.picker.time.monotonic", side_effect=[0.0, 0.0, 1.0, 1.0, 2.0]):
                self.assertEqual(
                    run_picker(ctx, stdout=io.StringIO(), env={"TERM": "xterm-256color"}, read_key_fn=lambda _fd, _to: next(keys_sw, "cancel")),
                    0,
                )
            self.assertEqual(ctx.zed_theme_path.read_bytes(), orig_zed_bytes)

            # Journey 4: Undo bat exception -> jump to bat tab (tab:2), press home (Row 0 = Follow main), Enter!
            with mock.patch("sys.stdout", io.StringIO()):
                keys4 = iter(["tab:2", "home", "enter"])
                self.assertEqual(
                    run_picker(ctx, stdout=io.StringIO(), env={"TERM": "xterm-256color"}, read_key_fn=lambda _fd, _to: next(keys4, "cancel")),
                    0,
                )
            d4, _ = load_local_config(local_config_path(ctx.xdg_config_home))
            self.assertNotIn("bat", d4.apps_dict())
            self.assertIn("t3", d4.apps_dict())

    def test_esc_restores_shell_and_ghostty_osc(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo, ctx = _make_isolated_env(td)
            cat = load_catalog(repo, ctx.xdg_config_home)

            # Non-Ghostty terminal restores pre-pick seed terminal Look (ember-dread) shell OSC (NOT OSC 104)
            keys = iter(["down", None, "cancel"])
            out = io.StringIO()
            with mock.patch("theme.picker.time.monotonic", side_effect=[0.0, 0.0, 1.0, 1.0, 2.0]):
                self.assertEqual(
                    run_picker(ctx, app="shell", stdout=out, env={"TERM": "xterm-256color"}, read_key_fn=lambda _fd, _to: next(keys, "cancel")),
                    0,
                )
            self.assertNotIn("\x1b]104\x07", out.getvalue())
            self.assertIn(build_osc_palette_seq(cat.palettes["ember-dread"], "shell"), out.getvalue())

            # Ghostty terminal sends 104/110/111/112 reset on Esc
            keys_g = iter(["down", None, "cancel"])
            out_g = io.StringIO()
            with mock.patch("theme.picker.time.monotonic", side_effect=[0.0, 0.0, 1.0, 1.0, 2.0]):
                self.assertEqual(
                    run_picker(
                        ctx,
                        app="ghostty",
                        stdout=out_g,
                        env={"TERM": "xterm-ghostty", "TERM_PROGRAM": "ghostty"},
                        read_key_fn=lambda _fd, _to: next(keys_g, "cancel"),
                    ),
                    0,
                )
            self.assertIn("\x1b]104\x07\x1b]110\x07\x1b]111\x07\x1b]112\x07", out_g.getvalue())

    def test_space_stages_multiple_tabs_and_esc_rolls_back_all(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo, ctx = _make_isolated_env(td)
            ctx.t3_userdata_dir.mkdir(parents=True)
            # Start with shell=classic saved and rendered so we can verify partial rollback
            save_local_config(
                ctx.xdg_config_home,
                repo,
                SelectionDoc(default="monokai-pro", apps=(("shell", "velvet-dream"),)),
            )
            cat = load_catalog(repo, ctx.xdg_config_home)
            seed = load_shared_config(shared_config_path(repo))
            local_doc, _ = load_local_config(local_config_path(ctx.xdg_config_home))
            init_eff = resolve_effective(seed, local_doc, cat, local_exists=True)
            apply_effective(ctx, init_eff, cat, apps=("zed", "t3"))
            orig_zed = ctx.zed_theme_path.read_bytes()
            orig_t3 = ctx.t3_active_path.read_bytes()

            # 1) Stage zed=blume with Space, hover t3=monokai-pro-spectrum, then press Esc -> full rollback!
            keys_cancel = iter(["tab:3", "down", "select", "tab:6", "end", None, "cancel"])
            tick1 = iter([0.0, 0.0, 0.5, 0.5, 1.0, 1.0, 2.0, 2.0, 3.0, 3.0])
            with mock.patch("theme.picker.time.monotonic", side_effect=lambda: next(tick1, 10.0)):
                self.assertEqual(
                    run_picker(
                        ctx,
                        stdout=io.StringIO(),
                        env={"TERM": "xterm-256color"},
                        read_key_fn=lambda _fd, _to: next(keys_cancel, "cancel"),
                    ),
                    0,
                )
            d_after_cancel, _ = load_local_config(local_config_path(ctx.xdg_config_home))
            self.assertEqual(d_after_cancel.default, "monokai-pro")
            self.assertEqual(d_after_cancel.apps_dict(), {"shell": "velvet-dream"})
            self.assertEqual(ctx.zed_theme_path.read_bytes(), orig_zed)
            self.assertEqual(ctx.t3_active_path.read_bytes(), orig_t3)

            # 2) Stage zed=blume with Space, switch to t3, hover monokai-pro-spectrum (unstaged),
            #    switch to sublime -> t3 rolls back to original while zed stays previewed as blume!
            #    Then switch to t3, pick end (monokai-pro-spectrum), press Enter -> BOTH zed & t3 saved!
            observed_mid: dict[str, bytes] = {}
            seq_multi = [
                "tab:3", "down", "select",        # zed -> blume (staged)
                "tab:6", "end", None,             # hover t3 -> monokai-pro-spectrum (live preview)
                "tab:4",                          # switch away without Space -> t3 restored, zed stays blume
                "tab:6", "end", "enter",          # commit zed=blume + t3=monokai-pro-spectrum
            ]
            idx_box = {"i": 0}

            def _read_multi(_fd: int, _to: float | None) -> str | None:
                i = idx_box["i"]
                if i == 7:
                    # Right after switching to tab:5: t3 must be rolled back, zed must stay blume!
                    observed_mid["zed"] = ctx.zed_theme_path.read_bytes()
                    observed_mid["t3"] = ctx.t3_active_path.read_bytes()
                idx_box["i"] = i + 1
                return seq_multi[i] if i < len(seq_multi) else "cancel"

            tick2 = iter([0.0, 0.0, 0.5, 0.5, 1.0, 1.0, 2.0, 2.0, 3.0, 3.0, 4.0, 4.0])
            with (
                mock.patch("sys.stdout", io.StringIO()),
                mock.patch("theme.picker.time.monotonic", side_effect=lambda: next(tick2, 10.0)),
            ):
                self.assertEqual(
                    run_picker(
                        ctx,
                        stdout=io.StringIO(),
                        env={"TERM": "xterm-256color"},
                        read_key_fn=_read_multi,
                    ),
                    0,
                )
            self.assertNotEqual(observed_mid["zed"], orig_zed)
            self.assertEqual(observed_mid["t3"], orig_t3)
            d_multi, _ = load_local_config(local_config_path(ctx.xdg_config_home))
            last_pid = cat.ordered_ids()[-1]
            self.assertEqual(d_multi.default, "monokai-pro")
            self.assertEqual(
                d_multi.apps_dict(),
                {"shell": "velvet-dream", "t3": last_pid, "zed": "blume"},
            )
            self.assertNotEqual(ctx.zed_theme_path.read_bytes(), orig_zed)
            self.assertNotEqual(ctx.t3_active_path.read_bytes(), orig_t3)

            # Live-previewed zed & t3 must report as Updated (not unchanged) on Enter
            cap_out = io.StringIO()
            keys_live_commit = iter(["tab:6", "down", None, "enter"])
            tick3 = iter([0.0, 0.0, 0.5, 0.5, 1.0, 1.0, 2.0])
            with (
                mock.patch("sys.stdout", cap_out),
                mock.patch("theme.picker.time.monotonic", side_effect=lambda: next(tick3, 10.0)),
            ):
                self.assertEqual(
                    run_picker(
                        ctx,
                        stdout=io.StringIO(),
                        env={"TERM": "xterm-256color"},
                        read_key_fn=lambda _fd, _to: next(keys_live_commit, "cancel"),
                    ),
                    0,
                )
            self.assertIn("Updated", cap_out.getvalue())
            self.assertIn("t3", cap_out.getvalue())
            self.assertNotIn("unchanged", cap_out.getvalue())

            # T3 status: leftover t3-clawd-custom.json is quiet when defaultTheme == global-theme,
            # but warns when defaultTheme == t3-clawd-custom
            ctx.t3_themes_dir.mkdir(parents=True, exist_ok=True)
            (ctx.t3_themes_dir / "t3-clawd-custom.json").write_text('{"name":"old"}\n', encoding="utf-8")
            ctx.t3_settings_path.write_text('{"defaultTheme":"global-theme"}\n', encoding="utf-8")
            eff_now = resolve_effective(seed, d_multi, cat, local_exists=True)
            _, warns_dot = collect_status_diagnostics(ctx, eff_now, cat)
            self.assertFalse(any("t3-clawd-custom.json" in w for w in warns_dot))
            ctx.t3_settings_path.write_text('{"defaultTheme":"t3-clawd-custom"}\n', encoding="utf-8")
            _, warns_clawd = collect_status_diagnostics(ctx, eff_now, cat)
            self.assertTrue(any("t3-clawd-custom.json" in w for w in warns_clawd))

    def test_uninstalled_apps_skipped_and_unchanged_reasons_displayed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo, ctx = _make_isolated_env(td, installed_apps=False)
            cat = load_catalog(repo, ctx.xdg_config_home)
            seed = load_shared_config(shared_config_path(repo))
            local = SelectionDoc(default="panda-syntax", apps=(("shell", "velvet-dream"),))
            eff = resolve_effective(seed, local, cat, local_exists=True)

            # First apply: shell is applied, every other app is not installed
            res1 = apply_effective(ctx, eff, cat)
            by_app = {r.app: r for r in res1}
            self.assertEqual(by_app["shell"].status, "applied")
            for missing_app in ("ghostty", "bat", "zed", "sublime", "vscode", "t3"):
                self.assertEqual(by_app[missing_app].status, "skipped")
                self.assertEqual(by_app[missing_app].detail, "not installed")
                self.assertEqual(by_app[missing_app].hints, ())
            self.assertFalse(ctx.ghostty_theme_path.exists())
            self.assertFalse(ctx.zed_theme_path.exists())
            self.assertFalse(ctx.sublime_scheme_path.exists())

            # Second apply: shell stays unchanged with reason (own theme: velvet-dream)
            res2 = apply_effective(ctx, eff, cat)
            buf = io.StringIO()
            with mock.patch("sys.stdout", buf):
                self.assertEqual(_print_results(res2, home=ctx.home, catalog=cat, effective=eff), 0)
            out = buf.getvalue()
            self.assertIn("Unchanged", out)
            self.assertIn("shell (own theme: velvet-dream)", out)
            self.assertIn("(not installed)", out)

            # 3) Stage Main=blume with Space, then switch to Looks and pick Row 0 (Follow Main) + Enter
            out_main = io.StringIO()
            keys_main_and_follow = iter(["home", "select", "tab:1", "home", "enter"])
            with mock.patch("sys.stdout", io.StringIO()):
                self.assertEqual(
                    run_picker(
                        ctx,
                        stdout=out_main,
                        env={"TERM": "xterm-256color"},
                        read_key_fn=lambda _fd, _to: next(keys_main_and_follow, "cancel"),
                    ),
                    0,
                )
            d_mf, _ = load_local_config(local_config_path(ctx.xdg_config_home))
            self.assertEqual(d_mf.default, "blume")
            self.assertNotIn("shell", d_mf.apps_dict())
            # Follow Main row on Looks tab reflected the staged Main (blume)
            self.assertIn("Follow Main (blume)", out_main.getvalue())

    def test_picker_frames_fit_exact_dimensions_on_main_app_and_help(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo, ctx = _make_isolated_env(td)
            cat = load_catalog(repo, ctx.xdg_config_home)
            ordered = cat.ordered_ids()
            exceptions = {"shell": "velvet-dream", "zed": "blume"}
            staged = {None: "panda-syntax", "zed": "blume"}

            for cols, rows in ((140, 40), (100, 30), (70, 20)):
                for tab_idx, show_help in ((0, False), (1, False), (2, False), (3, False), (0, True)):
                    frame = render_picker_frame(
                        ordered_ids=ordered,
                        catalog=cat,
                        tab_idx=tab_idx,
                        cursor=0,
                        main_palette_id="panda-syntax",
                        exceptions=exceptions,
                        staged_tabs=staged,
                        notice_msg="Selected zed → blume · keep browsing or press Enter to apply" if tab_idx == 3 else None,
                        show_help=show_help,
                        size=(cols, rows),
                    )
                    self.assertTrue(frame.startswith("\x1b[H"))
                    lines = frame[len("\x1b[H") :].split("\n")
                    self.assertEqual(len(lines), rows, f"row count mismatch at {cols}x{rows} tab={tab_idx} help={show_help}")
                    for idx, line in enumerate(lines):
                        self.assertEqual(
                            _vis_len(line),
                            cols,
                            f"width mismatch row {idx} at {cols}x{rows} tab={tab_idx} help={show_help}",
                        )
                    if tab_idx == 2 and not show_help:
                        self.assertIn("Follow main (panda-syntax)", frame)
                    if show_help:
                        self.assertIn("Quick Guide", frame)
                        self.assertIn("Space", frame)
                        self.assertIn("Backspace", frame)

            # Tiny terminal (40x10) fits exact bounds without inflating to 56x16
            tiny = render_picker_frame(
                ordered_ids=ordered,
                catalog=cat,
                tab_idx=0,
                cursor=0,
                main_palette_id="panda-syntax",
                exceptions={},
                size=(40, 10),
            )
            tiny_lines = tiny[len("\x1b[H") :].split("\n")
            self.assertEqual(len(tiny_lines), 10)
            for idx, ln in enumerate(tiny_lines):
                self.assertEqual(_vis_len(ln), 40, f"tiny width mismatch row {idx}")
            self.assertIn("resize", tiny.lower())

            # _clip_ansi resets SGR before ellipsis so styles never bleed into padding
            clipped = _clip_ansi("\x1b[48;2;255;0;0mabcdefghij", 6)
            self.assertEqual(_vis_len(clipped), 6)
            self.assertIn("\x1b[0m…", clipped)

            # Active tab stays visible even with 7 long exceptions at 96 cols
            many_exc = {a: "catppuccin-mocha-transparent" for a in VALID_APPS}
            f_t3 = render_picker_frame(
                ordered_ids=ordered,
                catalog=cat,
                tab_idx=6,  # t3
                cursor=0,
                main_palette_id="panda-syntax",
                exceptions=many_exc,
                size=(96, 26),
            )
            self.assertIn("‹ t3", f_t3)

    def test_wakeup_pipe_backspace_unstage_failed_save_and_summary_accuracy(self) -> None:
        # 1) Wakeup pipe unblocks read_key immediately on signal (PEP 475 fix)
        in_r, in_w = os.pipe()
        wk_r, wk_w = os.pipe()
        try:
            os.set_blocking(wk_r, False)
            os.set_blocking(wk_w, False)
            os.write(wk_w, b"\x02")
            t0 = time.monotonic()
            res_k = read_key(in_r, 5.0, wakeup_fd=wk_r)
            elapsed = time.monotonic() - t0
            self.assertIsNone(res_k)
            self.assertLess(elapsed, 0.5)
        finally:
            for fd_x in (in_r, in_w, wk_r, wk_w):
                os.close(fd_x)

        self.assertEqual(parse_key_bytes(b"\x7f"), "unstage")
        self.assertEqual(parse_key_bytes(b"\x08"), "unstage")

        with tempfile.TemporaryDirectory() as td:
            repo, ctx = _make_isolated_env(td)
            ctx.t3_userdata_dir.mkdir(parents=True)
            cat = load_catalog(repo, ctx.xdg_config_home)
            seed = load_shared_config(shared_config_path(repo))
            eff0 = resolve_effective(seed, SelectionDoc(), cat, local_exists=False)
            apply_effective(ctx, eff0, cat, apps=["zed", "t3"])
            orig_zed = ctx.zed_theme_path.read_bytes()

            # 2) No-op Enter on fresh machine following seed does NOT create theme.toml
            with mock.patch("sys.stdout", io.StringIO()):
                self.assertEqual(
                    run_picker(
                        ctx,
                        stdout=io.StringIO(),
                        env={"TERM": "xterm-256color"},
                        read_key_fn=lambda _fd, _to: "enter",
                    ),
                    0,
                )
            self.assertFalse(local_config_path(ctx.xdg_config_home).exists())

            # 3) Backspace unstages current tab while preserving other staged tabs,
            #    and completion summary reports the actual changed tab (`zed`), not unchanged `t3`
            seq = iter([
                "tab:3", "down", "select",     # stage zed -> blume
                "tab:6", "end", "select",      # stage t3 -> last
                "unstage",                     # Backspace: unstage t3 back to follow main
                "enter",                       # Enter while focused on unchanged t3 -> commits zed=blume
            ])
            cap = io.StringIO()
            with mock.patch("sys.stdout", cap):
                self.assertEqual(
                    run_picker(
                        ctx,
                        stdout=io.StringIO(),
                        env={"TERM": "xterm-256color"},
                        read_key_fn=lambda _fd, _to: next(seq, "cancel"),
                    ),
                    0,
                )
            d_after, _ = load_local_config(local_config_path(ctx.xdg_config_home))
            self.assertEqual(d_after.apps_dict(), {"ghostty": "ember-dread", "shell": "ember-dread", "zed": "blume"})
            self.assertIn("zed", cap.getvalue())
            self.assertNotIn("t3 → follows main", cap.getvalue())

            # 4) Failed save_local_config rolls back live preview files AND terminal OSC
            apply_effective(ctx, eff0, cat, apps=["zed"])
            orig_zed2 = ctx.zed_theme_path.read_bytes()
            keys_fail = iter(["tab:3", "down", None, "enter"])
            ticks_fail = iter([0.0, 0.0, 0.5, 0.5, 1.0])
            tty_out = io.StringIO()
            err_buf = io.StringIO()
            with (
                mock.patch("theme.picker.save_local_config", side_effect=ThemeIOError("disk full")),
                mock.patch("theme.picker.time.monotonic", side_effect=lambda: next(ticks_fail, 5.0)),
                mock.patch("sys.stderr", err_buf),
            ):
                rc = run_picker(
                    ctx,
                    stdout=tty_out,
                    env={"TERM": "xterm-256color"},
                    read_key_fn=lambda _fd, _to: next(keys_fail, "cancel"),
                )
            self.assertEqual(rc, 1)
            self.assertIn("disk full", err_buf.getvalue())
            self.assertEqual(ctx.zed_theme_path.read_bytes(), orig_zed2)

            # 5) Malformed theme.toml blocks Enter in picker without overwriting file
            lpath = local_config_path(ctx.xdg_config_home)
            lpath.write_text("default = [corrupt\n", encoding="utf-8")
            keys_mal = iter(["enter", "cancel"])
            with mock.patch("sys.stdout", io.StringIO()):
                rc_mal = run_picker(
                    ctx,
                    stdout=io.StringIO(),
                    env={"TERM": "xterm-256color"},
                    read_key_fn=lambda _fd, _to: next(keys_mal, "cancel"),
                )
            self.assertEqual(rc_mal, 0)
            self.assertEqual(lpath.read_text(encoding="utf-8"), "default = [corrupt\n")

            # 6) Symlinked preview target returns error without poisoning other targets or rollback
            ctx.t3_active_path.unlink(missing_ok=True)
            ctx.t3_active_path.symlink_to("/tmp/not-a-theme")
            tx = PreviewTransaction(ctx=ctx, live_apps=("zed", "t3"))
            tx.capture_initial()
            errs = tx.preview_effective(
                resolve_effective(seed, SelectionDoc(default="blume"), cat, local_exists=True),
                catalog=cat,
                target_apps=("zed", "t3"),
            )
            self.assertTrue(any("t3 preview unavailable" in e for e in errs))
            self.assertNotEqual(ctx.zed_theme_path.read_bytes(), orig_zed)
            tx.rollback()
            self.assertTrue(ctx.t3_active_path.is_symlink())

            # 7) Interactive commit after live-previewing T3 still emits Shell (apply_palette) hint
            ctx.t3_active_path.unlink()
            lpath.unlink(missing_ok=True)
            apply_effective(ctx, resolve_effective(seed, SelectionDoc(), cat), cat, apps=["shell", "t3"])
            keys_t3 = iter(["down", None, "enter"])
            ticks_t3 = iter([0.0, 0.0, 0.5, 0.5, 1.0])
            out_t3 = io.StringIO()
            with (
                mock.patch("theme.picker.time.monotonic", side_effect=lambda: next(ticks_t3, 5.0)),
                mock.patch("sys.stdout", out_t3),
            ):
                rc_t3 = run_picker(
                    ctx,
                    stdout=io.StringIO(),
                    env={"TERM": "xterm-256color"},
                    read_key_fn=lambda _fd, _to: next(keys_t3, "cancel"),
                )
            self.assertEqual(rc_t3, 0)
            self.assertIn("Shell (auto-syncs on next prompt or apply_palette)", out_t3.getvalue())


class VerifyCommandTests(unittest.TestCase):
    def test_showcase_python_compiles_and_ghostty_script_passes_bash_n(self) -> None:
        from theme.verify import build_ghostty_verify_script, default_showcase_path

        showcase = default_showcase_path(REPO_ROOT)
        self.assertTrue(showcase.is_file())
        compile(showcase.read_text(encoding="utf-8"), str(showcase), "exec")

        with tempfile.TemporaryDirectory() as td:
            _repo, ctx = _make_isolated_env(td)
            ctx.which = lambda name, _dirs=(): f"/usr/bin/{name}" if name in ("bat", "delta", "ghostty") else None
            script = build_ghostty_verify_script(ctx, showcase)
            self.assertIn("bat", script)
            self.assertIn("delta", script)
            self.assertIn("exec ", script)
            bash = shutil.which("bash")
            if bash:
                res = subprocess.run([bash, "-n"], input=script, text=True, capture_output=True, check=False)
                self.assertEqual(res.returncode, 0, res.stderr)

    def test_verify_launches_new_windows_ghostty_and_t3_sandbox_lifecycle(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            _repo, ctx = _make_isolated_env(td)
            ctx.t3_userdata_dir.mkdir(parents=True)
            ctx.t3_settings_path.write_text(
                json.dumps(
                    {
                        "defaultTheme": "global-theme",
                        "favorites": [{"provider": "antigravity", "model": "gemini-4-neon"}],
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            app_dir = Path(td) / "Applications"
            (app_dir / "Ghostty.app").mkdir(parents=True, exist_ok=True)
            ctx.app_dirs = (app_dir,)

            spawned: list[list[str]] = []
            ctx.spawn_cmd = lambda argv: spawned.append(list(argv))
            ctx.which = (
                lambda name, _dirs=(): f"/usr/local/bin/{name}"
                if name in ("subl", "code", "zed", "ghostty", "bat", "delta", "t3")
                else None
            )

            t3_calls: list[list[str]] = []
            sandbox_registered = {"added": False}
            threads_state: list[dict[str, object]] = []

            def _cp(rc: int, out: str = "", err: str = "") -> subprocess.CompletedProcess:
                return subprocess.CompletedProcess([], rc, out, err)

            def fake_run(argv: Sequence[str]) -> subprocess.CompletedProcess:
                cmd = list(argv)
                t3_calls.append(cmd)
                if len(cmd) >= 3 and cmd[1:3] == ["theme", "show"]:
                    return _cp(0, 'Environment theme: "global-theme".\nPublished themes: global-theme.\n')
                if len(cmd) >= 3 and cmd[1:3] == ["thread", "list"]:
                    if not sandbox_registered["added"]:
                        return _cp(1, "", "No T3 Code project matches path.")
                    return _cp(0, json.dumps(threads_state))
                if len(cmd) >= 3 and cmd[1:3] == ["project", "add"]:
                    sandbox_registered["added"] = True
                    return _cp(0, "ok\n")
                if len(cmd) >= 3 and cmd[1:3] == ["thread", "start"]:
                    threads_state.append(
                        {
                            "threadId": "tid-verify-1",
                            "title": "Theme verify",
                            "link": "https://app.t3.codes/threads/env/tid-verify-1",
                            "settled": False,
                        }
                    )
                    return _cp(
                        0,
                        json.dumps({"threadId": "tid-verify-1", "link": "https://app.t3.codes/threads/env/tid-verify-1"}),
                    )
                if len(cmd) >= 3 and cmd[1:3] == ["project", "remove"]:
                    sandbox_registered["added"] = False
                    threads_state.clear()
                    return _cp(0, "removed\n")
                return _cp(0, "")

            ctx.run_cmd = fake_run

            # 0) Default verify omits T3 agent invocation and shows opt-in tip
            buf0 = io.StringIO()
            with mock.patch("sys.stdout", buf0):
                rc0 = theme_main(["verify"], ctx=ctx)
            self.assertEqual(rc0, 0)
            self.assertIn("--with-t3", buf0.getvalue())
            self.assertEqual(t3_calls, [])

            # 1) --with-t3: opens new windows + adds sandbox & starts async T3 thread
            spawned.clear()
            buf1 = io.StringIO()
            with mock.patch("sys.stdout", buf1):
                rc1 = theme_main(["verify", "--with-t3"], ctx=ctx)
            self.assertEqual(rc1, 0)
            out1 = buf1.getvalue()
            self.assertIn("started 'Theme verify' in sandbox (async)", out1)
            self.assertIn("https://app.t3.codes/threads/env/tid-verify-1", out1)
            self.assertTrue(any(c[:2] == ["/usr/local/bin/subl", "-n"] for c in spawned))
            self.assertTrue(any(c[:2] == ["/usr/local/bin/code", "-n"] for c in spawned))
            self.assertTrue(any(c[:2] == ["/usr/local/bin/zed", "-n"] for c in spawned))
            self.assertTrue(any(c[:3] == ["open", "-na", "Ghostty.app"] for c in spawned))
            self.assertTrue(any("--title" in c and "sandbox" in c for c in t3_calls))
            # Must be async (never passes --wait) and include resolved --provider/--model
            start_cmds = [c for c in t3_calls if len(c) >= 3 and c[1:3] == ["thread", "start"]]
            self.assertEqual(len(start_cmds), 1)
            self.assertNotIn("--wait", start_cmds[0])
            self.assertIn("--provider", start_cmds[0])
            self.assertIn("antigravity", start_cmds[0])
            self.assertIn("--model", start_cmds[0])
            self.assertIn("gemini-4-neon", start_cmds[0])

            # 2) Second run with default showcase reuses existing T3 thread (no duplicate thread start)
            spawned.clear()
            buf2 = io.StringIO()
            with mock.patch("sys.stdout", buf2):
                rc2 = theme_main(["verify", "--app", "t3"], ctx=ctx)
            self.assertEqual(rc2, 0)
            self.assertIn("reusing 'Theme verify' in sandbox", buf2.getvalue())
            self.assertEqual(len([c for c in t3_calls if len(c) >= 3 and c[1:3] == ["thread", "start"]]), 1)

            # 3) --t3-new forces a fresh async thread start
            buf3 = io.StringIO()
            with mock.patch("sys.stdout", buf3):
                rc3 = theme_main(["verify", "--app", "t3", "--t3-new"], ctx=ctx)
            self.assertEqual(rc3, 0)
            self.assertEqual(len([c for c in t3_calls if len(c) >= 3 and c[1:3] == ["thread", "start"]]), 2)

            # 4) --clean-t3 removes sandbox project cleanly
            buf4 = io.StringIO()
            with mock.patch("sys.stdout", buf4):
                rc4 = theme_main(["verify", "--clean-t3"], ctx=ctx)
            self.assertEqual(rc4, 0)
            self.assertIn("Removed T3 'sandbox' project", buf4.getvalue())
            self.assertFalse(sandbox_registered["added"])

    def test_verify_inline_bat_delta_when_ghostty_missing_and_missing_file_errors(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            _repo, ctx = _make_isolated_env(td)
            ctx.os_name = "linux"
            ctx.which = lambda name, _dirs=(): f"/usr/bin/{name}" if name in ("bat", "delta") else None
            ran: list[list[str]] = []

            def fake_run(argv: Sequence[str]) -> subprocess.CompletedProcess:
                ran.append(list(argv))
                if "bat" in argv[0]:
                    return subprocess.CompletedProcess(list(argv), 0, "1 | print('bat ok')\n", "")
                if "delta" in argv[0]:
                    return subprocess.CompletedProcess(list(argv), 0, "+ delta ok\n", "")
                return subprocess.CompletedProcess(list(argv), 0, "", "")

            ctx.run_cmd = fake_run
            buf = io.StringIO()
            with mock.patch("sys.stdout", buf):
                rc = theme_main(["verify", "--app", "ghostty,bat,shell"], ctx=ctx)
            self.assertEqual(rc, 0)
            out = buf.getvalue()
            self.assertIn("not installed", out)
            self.assertIn("print('bat ok')", out)
            self.assertIn("+ delta ok", out)

            # Non-existent custom file fails cleanly with exit 1
            err = io.StringIO()
            with mock.patch("sys.stderr", err):
                rc_bad = theme_main(["verify", str(Path(td) / "nope.py")], ctx=ctx)
            self.assertEqual(rc_bad, 1)
            self.assertIn("verify file not found", err.getvalue())


class GalleryIndexTests(unittest.TestCase):
    def test_index_generates_self_contained_html_and_opens_browser(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo, ctx = _make_isolated_env(td)
            # Add a private palette to confirm live catalog discovery
            priv_dir = ctx.xdg_config_home / "dot" / "palettes"
            priv_dir.mkdir(parents=True, exist_ok=True)
            sample = (repo / "themes" / "palettes" / "panda-syntax.toml").read_text(encoding="utf-8")
            (priv_dir / "custom-priv.toml").write_text(
                sample.replace('id = "panda-syntax"', 'id = "custom-priv"').replace('name = "Panda Syntax"', 'name = "Custom Priv"'),
                encoding="utf-8",
            )

            spawned: list[list[str]] = []
            ctx.spawn_cmd = lambda argv: spawned.append(list(argv))

            buf = io.StringIO()
            with mock.patch("sys.stdout", buf):
                rc = theme_main(["index"], ctx=ctx)
            self.assertEqual(rc, 0)

            out_file = ctx.xdg_state_home / "dot" / "theme-index.html"
            self.assertTrue(out_file.is_file())
            self.assertEqual(spawned, [["open", str(out_file)]])
            self.assertIn("Opened in browser", buf.getvalue())

            content = out_file.read_text(encoding="utf-8")
            self.assertNotIn("<iframe", content)
            m = re.search(r'<script id="gallery-data" type="application/json">(.*?)</script>', content, re.DOTALL)
            self.assertIsNotNone(m)
            data = json.loads(m.group(1))
            pal_ids = [p["id"] for p in data["palettes"]]
            self.assertIn("custom-priv", pal_ids)
            self.assertIn("dark-modern", pal_ids)
            lang_ids = [l["id"] for l in data["langs"]]
            self.assertEqual(
                lang_ids,
                ["python", "bash", "markdown", "latex", "lua", "html", "css", "json", "toml"],
            )
            self.assertIn("vscode_pylance", data["tokens"]["python"])
            # Active main theme is marked and pre-selected
            active_entries = [p for p in data["palettes"] if p["active"]]
            self.assertEqual(len(active_entries), 1)
            self.assertEqual(data["initialTheme"], active_entries[0]["id"])

    def test_index_custom_out_theme_no_open_and_safety_guards(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo, ctx = _make_isolated_env(td)
            spawned: list[list[str]] = []
            ctx.spawn_cmd = lambda argv: spawned.append(list(argv))

            custom_out = Path(td) / "my-gallery.html"
            buf = io.StringIO()
            with mock.patch("sys.stdout", buf):
                rc = theme_main(["index", "--out", str(custom_out), "--theme", "dark-modern", "--no-open"], ctx=ctx)
            self.assertEqual(rc, 0)
            self.assertEqual(spawned, [])
            self.assertTrue(custom_out.is_file())
            self.assertIn('"initialTheme":"dark-modern"', custom_out.read_text(encoding="utf-8"))

            # Unknown palette fails cleanly with exit 1
            err = io.StringIO()
            with mock.patch("sys.stderr", err):
                rc_bad = theme_main(["index", "--theme", "no-such-palette", "--no-open"], ctx=ctx)
            self.assertEqual(rc_bad, 1)
            self.assertIn("unknown palette", err.getvalue())

            # Refuses to write inside repo root
            err2 = io.StringIO()
            with mock.patch("sys.stderr", err2):
                rc_repo = theme_main(["index", "--out", str(repo / "themes" / "oops.html"), "--no-open"], ctx=ctx)
            self.assertEqual(rc_repo, 1)
            self.assertIn("refusing to write", err2.getvalue())

    def test_index_linux_xdg_open_missing_warns_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            _repo, ctx = _make_isolated_env(td)
            ctx.os_name = "linux"
            ctx.which = lambda _name, _dirs=(): None
            buf = io.StringIO()
            with mock.patch("sys.stdout", buf):
                rc = theme_main(["index"], ctx=ctx)
            self.assertEqual(rc, 0)
            self.assertIn("xdg-open not found", buf.getvalue())

    def test_index_public_and_external_out_exclude_private_palettes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo, ctx = _make_isolated_env(td)
            priv_dir = ctx.xdg_config_home / "dot" / "palettes"
            priv_dir.mkdir(parents=True)
            src_pal = (repo / "themes" / "palettes" / "panda-syntax.toml").read_text(encoding="utf-8")
            (priv_dir / "secret-licensed.toml").write_text(
                src_pal.replace('id = "panda-syntax"', 'id = "secret-licensed"').replace('name = "Panda Syntax"', 'name = "Secret Licensed"'),
                encoding="utf-8",
            )

            # --public excludes private palettes even at default path
            buf1 = io.StringIO()
            with mock.patch("sys.stdout", buf1):
                rc1 = theme_main(["index", "--public", "--no-open"], ctx=ctx)
            self.assertEqual(rc1, 0)
            default_html = (ctx.xdg_state_home / "dot" / "theme-index.html").read_text(encoding="utf-8")
            self.assertNotIn("secret-licensed", default_html)

            # External --out excludes private palettes by default
            ext_out = Path(td) / "shared.html"
            buf2 = io.StringIO()
            with mock.patch("sys.stdout", buf2):
                rc2 = theme_main(["index", "--out", str(ext_out), "--no-open"], ctx=ctx)
            self.assertEqual(rc2, 0)
            self.assertNotIn("secret-licensed", ext_out.read_text(encoding="utf-8"))
            self.assertIn("excluded 1 private palette", buf2.getvalue())

            # --include-private opts back in for external --out
            buf3 = io.StringIO()
            with mock.patch("sys.stdout", buf3):
                rc3 = theme_main(["index", "--out", str(ext_out), "--include-private", "--no-open"], ctx=ctx)
            self.assertEqual(rc3, 0)
            self.assertIn("secret-licensed", ext_out.read_text(encoding="utf-8"))


class PhaseASafetyAndSyncTests(unittest.TestCase):
    def test_preview_transaction_permanently_quarantines_external_edit(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            _repo, ctx = _make_isolated_env(td)
            ctx.zed_settings_path.parent.mkdir(parents=True, exist_ok=True)
            ctx.zed_settings_path.write_text('{"theme":{"dark":"Global Theme"}}', encoding="utf-8")
            ctx.zed_theme_path.parent.mkdir(parents=True, exist_ok=True)
            zed_theme = ctx.zed_theme_path
            zed_theme.write_text('{"initial":true}', encoding="utf-8")

            catalog = load_catalog(ctx.repo_root, ctx.xdg_config_home)
            seed = load_shared_config(shared_config_path(ctx.repo_root))
            eff1 = resolve_effective(seed, SelectionDoc(default="panda-syntax"), catalog, local_exists=True)
            eff2 = resolve_effective(seed, SelectionDoc(default="velvet-dream"), catalog, local_exists=True)
            eff3 = resolve_effective(seed, SelectionDoc(default="dark-modern"), catalog, local_exists=True)

            tx = PreviewTransaction(ctx=ctx, live_apps=("zed",))
            # 1) First preview writes dracula
            errs1 = tx.preview_effective(eff1, catalog=catalog, target_apps=("zed",))
            self.assertEqual(errs1, [])
            # 2) User makes an external edit to zed theme file
            user_bytes = b'{"user_custom_edit":true}'
            zed_theme.write_bytes(user_bytes)
            # 3) Second preview detects external edit & quarantines
            errs2 = tx.preview_effective(eff2, catalog=catalog, target_apps=("zed",))
            self.assertTrue(any("external edit" in e for e in errs2))
            self.assertEqual(zed_theme.read_bytes(), user_bytes)
            # 4) Third preview MUST STILL preserve user_bytes (not overwrite!)
            errs3 = tx.preview_effective(eff3, catalog=catalog, target_apps=("zed",))
            self.assertTrue(any("external edit" in e for e in errs3))
            self.assertEqual(zed_theme.read_bytes(), user_bytes)
            # 5) Rollback MUST STILL preserve user_bytes
            tx.rollback()
            self.assertEqual(zed_theme.read_bytes(), user_bytes)
            self.assertIn("zed", tx.quarantined_apps())

    def test_apply_bumps_theme_generation_file(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            _repo, ctx = _make_isolated_env(td)
            gen_path = ctx.xdg_state_home / "dot" / "theme.gen"
            self.assertFalse(gen_path.exists())
            buf = io.StringIO()
            with mock.patch("sys.stdout", buf):
                rc = theme_main(["set", "panda-syntax", "--app", "shell"], ctx=ctx)
            self.assertEqual(rc, 0)
            self.assertTrue(gen_path.is_file())
            g1 = gen_path.read_text(encoding="utf-8").strip()
            self.assertTrue(g1.isdigit())
            with mock.patch("sys.stdout", buf):
                rc2 = theme_main(["set", "velvet-dream", "--app", "shell"], ctx=ctx)
            self.assertEqual(rc2, 0)
            g2 = gen_path.read_text(encoding="utf-8").strip()
            self.assertGreater(int(g2), int(g1))

    def test_cli_set_emits_live_osc_when_stdout_is_tty(self) -> None:
        class _FakeTTY(io.StringIO):
            def isatty(self) -> bool:
                return True

        with tempfile.TemporaryDirectory() as td:
            _repo, ctx = _make_isolated_env(td)
            tty_buf = _FakeTTY()
            with (
                mock.patch.dict(os.environ, {"TERM": "xterm-256color"}, clear=True),
                mock.patch("sys.stdout", tty_buf),
            ):
                rc = theme_main(["set", "panda-syntax", "--app", "shell"], ctx=ctx)
            self.assertEqual(rc, 0)
            # OSC 4 palette sequence emitted directly to TTY
            self.assertIn("\x1b]4;0;", tty_buf.getvalue())


class PhaseBShellAndLintTests(unittest.TestCase):
    def test_terminal_override_mechanics_and_upstream_ansi_preservation(self) -> None:
        from theme.palettes import lint_palette

        with tempfile.TemporaryDirectory() as td:
            _repo, ctx = _make_isolated_env(td)
            priv_dir = ctx.xdg_config_home / "dot" / "palettes"
            priv_dir.mkdir(parents=True, exist_ok=True)
            (priv_dir / "mp-tuned.toml").write_text(
                '[meta]\n'
                'id = "mp-tuned"\n'
                'name = "MP Tuned"\n'
                'extends = "monokai-pro"\n'
                '[terminal]\n'
                'c4 = "#6CB6E8"\n'
                'c8 = "#8A878C"\n'
                'c9 = "#FF84A3"\n'
                'c10 = "#BFE896"\n'
                'c11 = "#FFE58F"\n'
                'c12 = "#92CCF2"\n'
                'c13 = "#C3B7F7"\n'
                'c14 = "#9BE7F0"\n',
                encoding="utf-8",
            )
            cat = load_catalog(ctx.repo_root, ctx.xdg_config_home)
            # Upstream monokai-pro preserves verbatim orange c4 in [ansi]
            mp = cat.palettes["monokai-pro"]
            self.assertEqual(mp.ansi["c4"], "#FC9867")
            self.assertFalse(mp.has_terminal_overrides)
            raw_issues = lint_palette(mp, use_terminal=False)
            self.assertTrue(any(i.code == "ansi-blue-hue" for i in raw_issues))
            self.assertTrue(any(i.code == "ansi-collapsed-brights" for i in raw_issues))

            # Optional [terminal] overrides clean all lint issues & feed Ghostty/Shell renderers
            tuned = cat.palettes["mp-tuned"]
            self.assertTrue(tuned.has_terminal_overrides)
            self.assertEqual(tuned.ansi["c4"], "#FC9867")
            self.assertEqual(tuned.terminal_ansi["c4"], "#6CB6E8")
            self.assertEqual(lint_palette(tuned, use_terminal=True), [])
            g_out = render_ghostty(tuned)
            self.assertIn("palette = 4=#6CB6E8", g_out)
            sh_out = render_shell(tuned)
            self.assertIn("#6CB6E8", sh_out)

    def test_palette_extends_inheritance_and_cycle_rejection(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            _repo, ctx = _make_isolated_env(td)
            priv_dir = ctx.xdg_config_home / "dot" / "palettes"
            priv_dir.mkdir(parents=True, exist_ok=True)

            # Valid partial child extending dracula with custom accent + terminal override
            (priv_dir / "panda-soft.toml").write_text(
                '[meta]\n'
                'id = "panda-soft"\n'
                'name = "Panda Soft"\n'
                'extends = "panda-syntax"\n'
                'description = "Panda with softer accent"\n'
                '[ui]\n'
                'accent = "#8BE9FD"\n'
                '[terminal]\n'
                'c8 = "#8A94B8"\n',
                encoding="utf-8",
            )
            cat = load_catalog(ctx.repo_root, ctx.xdg_config_home)
            self.assertIn("panda-soft", cat.palettes)
            ds = cat.palettes["panda-soft"]
            self.assertEqual(ds.extends, "panda-syntax")
            self.assertEqual(ds.ui["accent"], "#8BE9FD")
            self.assertEqual(ds.ui["bg"], cat.palettes["panda-syntax"].ui["bg"])
            self.assertEqual(ds.terminal_ansi["c8"], "#8A94B8")

            # Circular private extends is safely skipped with warning (does not break catalog)
            (priv_dir / "cyc-a.toml").write_text(
                '[meta]\nid = "cyc-a"\nname = "A"\nextends = "cyc-b"\n',
                encoding="utf-8",
            )
            (priv_dir / "cyc-b.toml").write_text(
                '[meta]\nid = "cyc-b"\nname = "B"\nextends = "cyc-a"\n',
                encoding="utf-8",
            )
            cat2 = load_catalog(ctx.repo_root, ctx.xdg_config_home)
            self.assertNotIn("cyc-a", cat2.palettes)
            self.assertTrue(any("circular" in w for w in cat2.warnings))

    def test_shell_specimen_parses_tracked_dotfiles_and_feeds_picker_and_gallery(self) -> None:
        from theme.shell_specimen import (
            CALM_SCHEME,
            load_live_shell_scheme,
            render_picker_shell_lines,
        )

        scheme = load_live_shell_scheme(REPO_ROOT)
        self.assertEqual(scheme.id, "live")
        # Matches tracked Ember Dread shell/.dircolors, starship/starship.toml, and git/config
        self.assertEqual(scheme.dir.slot, 12)
        self.assertTrue(scheme.dir.bold)
        self.assertEqual(scheme.executable.slot, 10)
        self.assertEqual(scheme.code.slot, 2)
        self.assertEqual(scheme.orphan.slot, 1)
        self.assertTrue(scheme.orphan.bold)
        self.assertEqual(scheme.prompt_dir.slot, 12)
        self.assertTrue(scheme.prompt_dir.bold)
        self.assertEqual(scheme.prompt_host.slot, 13)
        self.assertEqual(scheme.git_deleted.slot, 12)

        # Default fallback scheme serializes cleanly
        self.assertEqual(CALM_SCHEME.to_payload()["id"], "default")

        with tempfile.TemporaryDirectory() as td:
            _repo, ctx = _make_isolated_env(td)
            cat = load_catalog(ctx.repo_root, ctx.xdg_config_home)
            lines = render_picker_shell_lines(cat.palettes["monokai-pro"], scheme, "", "")
            self.assertGreaterEqual(len(lines), 5)
            self.assertTrue(any("src/" in ln for ln in lines))

            # Gallery embeds live shellScheme + effective lint metadata
            out = Path(td) / "gal.html"
            buf = io.StringIO()
            with mock.patch("sys.stdout", buf):
                rc = theme_main(["index", "--out", str(out), "--no-open"], ctx=ctx)
            self.assertEqual(rc, 0)
            m = re.search(r'<script id="gallery-data" type="application/json">(.*?)</script>', out.read_text(encoding="utf-8"), re.DOTALL)
            self.assertIsNotNone(m)
            data = json.loads(m.group(1))
            self.assertEqual([s["id"] for s in data["shellSchemes"]], ["live"])
            mp_entry = next(p for p in data["palettes"] if p["id"] == "monokai-pro")
            self.assertTrue(len(mp_entry["lint"]) > 0)

    def test_cli_lint_and_audit_alias(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            _repo, ctx = _make_isolated_env(td)
            # Clean palettes (e.g. velvet-dream, ember-dread) pass lint with exit 0
            buf = io.StringIO()
            with mock.patch("sys.stdout", buf):
                rc = theme_main(["lint", "--palette", "velvet-dream", "--palette", "ember-dread"], ctx=ctx)
            self.assertEqual(rc, 0)
            self.assertIn("passed ANSI contrast", buf.getvalue())

            # --raw-ansi --strict flags monokai-pro raw ANSI issues and returns 1
            buf_raw = io.StringIO()
            with mock.patch("sys.stdout", buf_raw):
                rc_raw = theme_main(["audit", "--palette", "monokai-pro", "--raw-ansi", "--strict"], ctx=ctx)
            self.assertEqual(rc_raw, 1)
            self.assertIn("ansi-blue-hue", buf_raw.getvalue())


class PhaseC1ArchitectureAndWorkflowTests(unittest.TestCase):
    def test_target_registry_and_terminal_group(self) -> None:
        from theme.targets import TARGET_REGISTRY

        self.assertEqual(tuple(TARGET_REGISTRY.keys()), VALID_APPS)

        with tempfile.TemporaryDirectory() as td:
            _repo, ctx = _make_isolated_env(td)
            buf = io.StringIO()
            with mock.patch("sys.stdout", buf):
                rc = theme_main(["set", "velvet-dream", "--app", "terminal"], ctx=ctx)
            self.assertEqual(rc, 0)
            local, _ = load_local_config(local_config_path(ctx.xdg_config_home))
            self.assertEqual(local.apps_dict().get("ghostty"), "velvet-dream")
            self.assertEqual(local.apps_dict().get("shell"), "velvet-dream")

            # Follow terminal clears both ghostty and shell
            with mock.patch("sys.stdout", io.StringIO()):
                rc2 = theme_main(["follow", "terminal"], ctx=ctx)
            self.assertEqual(rc2, 0)
            local2, _ = load_local_config(local_config_path(ctx.xdg_config_home))
            self.assertNotIn("ghostty", local2.apps_dict())
            self.assertNotIn("shell", local2.apps_dict())

    def test_app_default_unmanaged_mode_and_picker_u_key(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            _repo, ctx = _make_isolated_env(td)
            ctx.zed_settings_path.parent.mkdir(parents=True, exist_ok=True)
            ctx.zed_settings_path.write_text('{"theme":{"dark":"One Dark"}}', encoding="utf-8")

            # Cannot set Main to 'default'
            err = io.StringIO()
            with mock.patch("sys.stderr", err):
                self.assertEqual(theme_main(["set", "default"], ctx=ctx), 1)
            self.assertIn("requires --app", err.getvalue())

            # First apply dracula to zed -> writes zed theme file
            with mock.patch("sys.stdout", io.StringIO()):
                self.assertEqual(theme_main(["set", "panda-syntax", "--app", "zed"], ctx=ctx), 0)
            self.assertTrue(ctx.zed_theme_path.is_file())

            # Now set zed to 'default' (unmanaged) -> removes generated theme file & silences inactive!
            buf = io.StringIO()
            with mock.patch("sys.stdout", buf):
                self.assertEqual(theme_main(["set", "default", "--app", "zed"], ctx=ctx), 0)
            self.assertFalse(ctx.zed_theme_path.exists())
            self.assertIn("App default (unmanaged)", buf.getvalue())

            st_buf = io.StringIO()
            with mock.patch("sys.stdout", st_buf):
                self.assertEqual(theme_main(["status"], ctx=ctx), 0)
            st_out = st_buf.getvalue()
            self.assertIn("unmanaged", st_out)
            self.assertNotIn("select 'Global Theme' in Zed", st_out)

            # Picker `u` key toggles unmanaged on an editor app tab
            self.assertEqual(parse_key_bytes(b"u"), "unmanage")
            keys = iter(["tab:2", "unmanage", "enter"])
            with mock.patch("sys.stdout", io.StringIO()):
                rc_p = run_picker(
                    ctx,
                    stdout=io.StringIO(),
                    env={"TERM": "xterm-256color"},
                    read_key_fn=lambda _fd, _to: next(keys, "cancel"),
                )
            self.assertEqual(rc_p, 0)
            loc_after, _ = load_local_config(local_config_path(ctx.xdg_config_home))
            self.assertEqual(loc_after.apps_dict().get("bat"), "default")

    def test_undo_diff_and_explain_commands(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            _repo, ctx = _make_isolated_env(td)
            # Diff on fresh env shows creates without writing anything
            d_buf = io.StringIO()
            with mock.patch("sys.stdout", d_buf):
                rc_d = theme_main(["diff", "--app", "shell"], ctx=ctx)
            self.assertEqual(rc_d, 0)
            self.assertIn("create", d_buf.getvalue())
            self.assertFalse(ctx.shell_palette_path.exists())

            # Set main to dracula, then classic, then undo -> back to dracula -> undo -> back to repo seed
            with mock.patch("sys.stdout", io.StringIO()):
                self.assertEqual(theme_main(["set", "panda-syntax"], ctx=ctx), 0)
                self.assertEqual(theme_main(["set", "velvet-dream", "--app", "terminal"], ctx=ctx), 0)

            # Explain shows provenance, [terminal] / files / embedded pair
            e_buf = io.StringIO()
            with mock.patch("sys.stdout", e_buf):
                self.assertEqual(theme_main(["explain"], ctx=ctx), 0)
            e_out = e_buf.getvalue()
            self.assertIn("own theme", e_out)
            self.assertIn("host bg (panda-syntax) + shell ANSI (velvet-dream)", e_out)

            # Undo 1: reverts terminal exception back to dracula + seed ember-dread terminal Look
            u1 = io.StringIO()
            with mock.patch("sys.stdout", u1):
                self.assertEqual(theme_main(["undo"], ctx=ctx), 0)
            loc1, _ = load_local_config(local_config_path(ctx.xdg_config_home))
            self.assertEqual(loc1.default, "panda-syntax")
            self.assertEqual(loc1.apps_dict(), {"ghostty": "ember-dread", "shell": "ember-dread"})

            # Undo 2: reverts initial set dracula -> removes local theme.toml (back to repo seed)
            u2 = io.StringIO()
            with mock.patch("sys.stdout", u2):
                self.assertEqual(theme_main(["undo"], ctx=ctx), 0)
            self.assertFalse(local_config_path(ctx.xdg_config_home).exists())

            # Undo 3: empty history is graceful no-op
            u3 = io.StringIO()
            with mock.patch("sys.stdout", u3):
                self.assertEqual(theme_main(["undo"], ctx=ctx), 0)
            self.assertIn("Nothing to undo", u3.getvalue())

    def test_import_all_four_formats(self) -> None:
        import plistlib

        with tempfile.TemporaryDirectory() as td:
            _repo, ctx = _make_isolated_env(td)
            src_dir = Path(td) / "imports"
            src_dir.mkdir()

            # 1) Ghostty config
            g_file = src_dir / "nordic-night"
            g_file.write_text(
                "background = #1E222A\nforeground = #ECEFF4\n"
                "palette = 0=#1E222A\npalette = 1=#BF616A\npalette = 2=#A3BE8C\n"
                "palette = 3=#EBCB8B\npalette = 4=#81A1C1\npalette = 5=#B48EAD\n"
                "palette = 6=#88C0D0\npalette = 7=#E5E9F0\n",
                encoding="utf-8",
            )
            buf1 = io.StringIO()
            with mock.patch("sys.stdout", buf1):
                self.assertEqual(theme_main(["import", str(g_file), "--id", "nordic-night"], ctx=ctx), 0)
            self.assertTrue((ctx.xdg_config_home / "dot" / "palettes" / "nordic-night.toml").is_file())
            self.assertIn("from ghostty", buf1.getvalue())

            # Refuses overwrite without --force, succeeds with --force
            err_dup = io.StringIO()
            with mock.patch("sys.stderr", err_dup):
                self.assertEqual(theme_main(["import", str(g_file), "--id", "nordic-night"], ctx=ctx), 1)
            with mock.patch("sys.stdout", io.StringIO()):
                self.assertEqual(theme_main(["import", str(g_file), "--id", "nordic-night", "--force"], ctx=ctx), 0)

            # 2) iTerm2 .itermcolors
            iterm_file = src_dir / "SampleTerm.itermcolors"
            plist_data = {
                "Background Color": {"Red Component": 0.1, "Green Component": 0.11, "Blue Component": 0.14},
                "Foreground Color": {"Red Component": 0.92, "Green Component": 0.93, "Blue Component": 0.95},
                "Ansi 4 Color": {"Red Component": 0.4, "Green Component": 0.65, "Blue Component": 0.95},
            }
            with iterm_file.open("wb") as fh:
                plistlib.dump(plist_data, fh)
            buf2 = io.StringIO()
            with mock.patch("sys.stdout", buf2):
                self.assertEqual(theme_main(["import", str(iterm_file)], ctx=ctx), 0)
            self.assertIn("from itermcolors", buf2.getvalue())

            # 3) VS Code JSON
            vs_file = src_dir / "my-vscode.json"
            vs_file.write_text(
                json.dumps({
                    "name": "My VS Code",
                    "colors": {
                        "editor.background": "#181A1F",
                        "editor.foreground": "#DCDFE4",
                        "focusBorder": "#61AFEF",
                    },
                    "tokenColors": [
                        {"scope": "keyword", "settings": {"foreground": "#C678DD"}},
                        {"scope": "string", "settings": {"foreground": "#98C379"}},
                    ],
                }),
                encoding="utf-8",
            )
            buf3 = io.StringIO()
            with mock.patch("sys.stdout", buf3):
                self.assertEqual(theme_main(["import", str(vs_file)], ctx=ctx), 0)
            self.assertIn("from vscode", buf3.getvalue())

            # 4) Zed JSON (--dry-run validates without writing)
            zed_file = src_dir / "my-zed.json"
            zed_file.write_text(
                json.dumps({
                    "name": "My Zed",
                    "themes": [{
                        "name": "My Zed Dark",
                        "appearance": "dark",
                        "style": {
                            "editor.background": "#191B20",
                            "text": "#EAECEF",
                            "syntax": {"keyword": {"color": "#C678DD"}},
                        },
                    }],
                }),
                encoding="utf-8",
            )
            buf4 = io.StringIO()
            with mock.patch("sys.stdout", buf4):
                self.assertEqual(theme_main(["import", str(zed_file), "--dry-run"], ctx=ctx), 0)
            self.assertIn("Validated (dry-run)", buf4.getvalue())
            self.assertFalse((ctx.xdg_config_home / "dot" / "palettes" / "my-zed-dark.toml").exists())

            # Catalog loads all 3 written imported palettes cleanly!
            cat = load_catalog(ctx.repo_root, ctx.xdg_config_home)
            for pid in ("nordic-night", "sampleterm", "my-vs-code"):
                self.assertIn(pid, cat.palettes)


class PhaseC2StudioWorkbenchTests(unittest.TestCase):
    def test_studio_server_csrf_apply_undo_and_shutdown(self) -> None:
        import http.client
        import threading

        from theme.studio import StudioHTTPServer
        from theme.targets import TargetResult

        with tempfile.TemporaryDirectory() as td:
            _repo, ctx = _make_isolated_env(td)
            srv = StudioHTTPServer(ctx, port=0, idle_timeout_s=60)
            host, port = srv.server_address[:2]
            thread = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
            thread.start()
            try:
                # 1) GET / serves live studio HTML with clear UX controls, Compare, Tweaker, CSRF token, and no CVD filters
                conn = http.client.HTTPConnection(host, port, timeout=5)
                try:
                    conn.request("GET", "/")
                    resp = conn.getresponse()
                    self.assertEqual(resp.status, 200)
                    self.assertEqual(resp.getheader("Cache-Control"), "no-store")
                    body = resp.read().decode("utf-8")
                finally:
                    conn.close()
                self.assertNotIn("cvd-protanopia", body)
                self.assertNotIn("vision-sel", body)
                self.assertNotIn("toggle-tweaker", body)
                self.assertNotIn("#ff5f57", body)
                self.assertNotIn("stipnis", body)
                self.assertIn('aria-live="polite"', body)
                self.assertIn("theme-search", body)
                self.assertIn("compare-sel", body)
                self.assertIn('id="dock"', body)
                m = re.search(r'<script id="gallery-data" type="application/json">(.*?)</script>', body, re.DOTALL)
                self.assertIsNotNone(m)
                data = json.loads(m.group(1))
                self.assertTrue(data["studio"]["live"])
                token = data["studio"]["token"]
                self.assertEqual(token, srv.token)

                def _post(path: str, payload: dict, tok: str | None) -> tuple[int, dict]:
                    c = http.client.HTTPConnection(host, port, timeout=5)
                    try:
                        hdrs = {"Content-Type": "application/json"}
                        if tok is not None:
                            hdrs["X-Dot-Token"] = tok
                        c.request("POST", path, body=json.dumps(payload).encode("utf-8"), headers=hdrs)
                        r = c.getresponse()
                        return r.status, json.loads(r.read().decode("utf-8"))
                    finally:
                        c.close()

                # 2) Heartbeat /api/ping works with token and rejects without token
                st_ping_no, _ = _post("/api/ping", {}, None)
                self.assertEqual(st_ping_no, 403)
                st_ping_ok, j_ping = _post("/api/ping", {}, token)
                self.assertEqual(st_ping_ok, 200)
                self.assertTrue(j_ping["ok"])

                # 3) Missing or wrong CSRF token -> 403 Forbidden (does not touch theme.toml)
                st_no, _ = _post("/api/apply", {"palette": "panda-syntax", "scope": "main"}, None)
                self.assertEqual(st_no, 403)
                st_bad, _ = _post("/api/apply", {"palette": "panda-syntax", "scope": "main"}, "wrong-token")
                self.assertEqual(st_bad, 403)
                self.assertFalse(local_config_path(ctx.xdg_config_home).exists())

                # 4) Invalid scoped palette MUST NOT pollute undo history!
                st_inv, j_inv = _post("/api/apply", {"palette": "no-such-pal", "scope": "terminal"}, token)
                self.assertEqual(st_inv, 400)
                self.assertFalse(j_inv["ok"])
                from theme.history import peek_history
                self.assertEqual(peek_history(ctx.xdg_state_home), [])

                # 5) Valid token applies Main -> dracula
                st1, j1 = _post("/api/apply", {"palette": "panda-syntax", "scope": "main"}, token)
                self.assertEqual(st1, 200)
                self.assertTrue(j1["ok"])
                self.assertEqual(j1["state"]["main"], "panda-syntax")
                self.assertEqual(j1["state"]["historyCount"], 1)

                # 6) Valid token pins terminal group -> classic
                st2, j2 = _post("/api/apply", {"palette": "velvet-dream", "scope": "terminal"}, token)
                self.assertEqual(st2, 200)
                self.assertEqual(j2["state"]["exceptions"].get("ghostty"), "velvet-dream")
                self.assertEqual(j2["state"]["exceptions"].get("shell"), "velvet-dream")

                # 7) Valid token sets zed -> default (unmanaged)
                st3, j3 = _post("/api/apply", {"palette": "default", "scope": "zed"}, token)
                self.assertEqual(st3, 200)
                self.assertEqual(j3["state"]["perAppSource"].get("zed"), "unmanaged")

                # 8) Valid token undo restores zed back to dracula
                st4, j4 = _post("/api/undo", {}, token)
                self.assertEqual(st4, 200)
                self.assertEqual(j4["state"]["perAppSource"].get("zed"), "main")

                # 9) Partial target failure surfaces ok=False and attention details on BOTH apply & undo
                failed_res = TargetResult(app="zed", palette_id="blume", status="error", detail="permission denied")
                with mock.patch("theme.actions.apply_effective", return_value=[failed_res]):
                    st_fail, j_fail = _post("/api/apply", {"palette": "blume", "scope": "zed"}, token)
                    self.assertEqual(st_fail, 200)
                    self.assertFalse(j_fail["ok"])
                    self.assertTrue(any("permission denied" in e for e in j_fail["errors"]))
                    self.assertTrue(any(a["kind"] == "error" for a in j_fail["attention"]))

                    st_ufail, j_ufail = _post("/api/undo", {}, token)
                    self.assertEqual(st_ufail, 200)
                    self.assertFalse(j_ufail["ok"])
                    self.assertTrue(any("permission denied" in e for e in j_ufail["errors"]))

                # 9b) /api/retry validates apps strictly and re-applies WITHOUT adding history entries
                st_ret_empty, _ = _post("/api/retry", {"apps": []}, token)
                self.assertEqual(st_ret_empty, 400)
                st_ret_str, _ = _post("/api/retry", {"apps": "shell"}, token)
                self.assertEqual(st_ret_str, 400)

                hist_before_retry = len(peek_history(ctx.xdg_state_home))
                st_ret, j_ret = _post("/api/retry", {"apps": ["shell"]}, token)
                self.assertEqual(st_ret, 200)
                self.assertTrue(j_ret["ok"])
                self.assertEqual(len(peek_history(ctx.xdg_state_home)), hist_before_retry)

                # 10) Shutdown endpoint stops server cleanly
                st5, j5 = _post("/api/shutdown", {}, token)
                self.assertEqual(st5, 200)
                self.assertTrue(j5["ok"])
                thread.join(timeout=2.0)
                self.assertFalse(thread.is_alive())
            finally:
                if thread.is_alive():
                    srv.request_shutdown()
                    thread.join(timeout=2.0)
                srv.server_close()

    def test_studio_public_mode_redacts_private_selections_and_undo_preserves_history_on_save_error(self) -> None:
        from theme.actions import (
            build_state_payload,
            set_theme_action,
            undo_theme_action,
        )
        from theme.history import peek_history

        with tempfile.TemporaryDirectory() as td:
            repo, ctx = _make_isolated_env(td)
            priv_dir = ctx.xdg_config_home / "dot" / "palettes"
            priv_dir.mkdir(parents=True)
            src_pal = (repo / "themes" / "palettes" / "panda-syntax.toml").read_text(encoding="utf-8")
            (priv_dir / "secret-priv.toml").write_text(
                src_pal.replace('id = "panda-syntax"', 'id = "secret-priv"').replace('name = "Panda Syntax"', 'name = "Secret Priv"'),
                encoding="utf-8",
            )
            outcome = set_theme_action(ctx, "secret-priv")
            pub_state = build_state_payload(ctx, outcome.effective, outcome.catalog, public_only=True)
            self.assertEqual(pub_state["main"], "(private)")
            self.assertNotIn("secret-priv", json.dumps(pub_state))

            # If restoring config fails during undo, history MUST NOT be popped!
            before_n = len(peek_history(ctx.xdg_state_home))
            self.assertGreaterEqual(before_n, 1)
            with (
                mock.patch("theme.actions.reset_local_config", side_effect=ThemeIOError("disk readonly")),
                self.assertRaises(ThemeIOError),
            ):
                undo_theme_action(ctx)
            self.assertEqual(len(peek_history(ctx.xdg_state_home)), before_n)

            # Public-mode undo MUST redact private palette IDs from outcome.message as well as state!
            set_theme_action(ctx, "panda-syntax")
            undo_pub = undo_theme_action(ctx, public_only=True)
            self.assertNotIn("secret-priv", undo_pub.message)
            pub_state2 = build_state_payload(ctx, undo_pub.effective, undo_pub.catalog, public_only=True)
            self.assertNotIn("secret-priv", json.dumps(pub_state2))

    def test_bat_probe_detects_missing_bat_config(self) -> None:
        from theme.targets import TargetRenderInput, _probe_bat

        with tempfile.TemporaryDirectory() as td:
            _repo, ctx = _make_isolated_env(td)
            bat_cfg_dir = Path(td) / "batcfg"
            bat_cfg_dir.mkdir()
            ctx.which = lambda name, _dirs=(): "/usr/bin/bat" if name == "bat" else None

            def fake_run(argv: Sequence[str]) -> subprocess.CompletedProcess:
                if "--config-dir" in argv:
                    return subprocess.CompletedProcess(list(argv), 0, str(bat_cfg_dir) + "\n", "")
                if "--config-file" in argv:
                    return subprocess.CompletedProcess(list(argv), 0, str(bat_cfg_dir / "config") + "\n", "")
                if "--list-themes" in argv:
                    return subprocess.CompletedProcess(list(argv), 0, "global-theme\n", "")
                return subprocess.CompletedProcess(list(argv), 0, "", "")

            ctx.run_cmd = fake_run
            cat = load_catalog(ctx.repo_root, ctx.xdg_config_home)
            pal = cat.palettes["panda-syntax"]
            tm = bat_cfg_dir / "themes" / "global-theme.tmTheme"
            tm.parent.mkdir(parents=True, exist_ok=True)
            tm.write_bytes(render_tmtheme(pal))
            # tmTheme + cache list present, but bat/config deleted -> probe reports missing!
            spec = TargetRenderInput(palette=pal, t3_base="default")
            st = _probe_bat(ctx, spec, [])
            self.assertIn("missing (bat config", st)
            (bat_cfg_dir / "config").write_text('# Managed by bin/theme\n--theme="global-theme"\n', encoding="utf-8")
            self.assertEqual(_probe_bat(ctx, spec, []), "synced")

    def test_loop3_css_contracts_template_safety_and_accent_contrast(self) -> None:
        from theme.config import load_state
        from theme.gallery import (
            _safe_accent_fg,
            load_gallery_tokens,
            render_gallery_html,
        )
        from theme.palettes import contrast_ratio

        # 1) Mid-gray accent #777777 picks #000000 (>= 4.5:1)
        fg = _safe_accent_fg("#777777", "#FFFFFF", "#FFFFFF")
        self.assertGreaterEqual(contrast_ratio("#777777", fg), 4.5)

        # 2) CSS contracts: [hidden] beats display:flex; hero terminal never clips; shell preview scrolls
        css_text = (REPO_ROOT / "lib" / "theme" / "web" / "studio.css").read_text(encoding="utf-8")
        self.assertIn("[hidden] { display: none !important; }", css_text)
        self.assertIn(".workbench > .term-pre", css_text)
        self.assertIn(".workbench.shell-wb > .term-pre", css_text)
        self.assertIn(".inspector-card", css_text)
        self.assertIn("color-scheme:", css_text)

        # 3) Single-pass template substitution survives literal __JS__ / __CSS__ in palette metadata
        with tempfile.TemporaryDirectory() as td:
            repo, ctx = _make_isolated_env(td)
            priv_dir = ctx.xdg_config_home / "dot" / "palettes"
            priv_dir.mkdir(parents=True)
            src_pal = (repo / "themes" / "palettes" / "panda-syntax.toml").read_text(encoding="utf-8")
            (priv_dir / "marker-test.toml").write_text(
                src_pal.replace('id = "panda-syntax"', 'id = "marker-test"')
                .replace('name = "Panda Syntax"', 'name = "Marker __JS__ __CSS__"')
                .replace('description = "', 'description = "Contains __JS__ literal '),
                encoding="utf-8",
            )
            cat, _seed, _loc, eff = load_state(ctx.repo_root, ctx.xdg_config_home)
            html_out = render_gallery_html(cat, eff, load_gallery_tokens(ctx.repo_root), initial_theme="marker-test")
            m = re.search(r'<script id="gallery-data" type="application/json">(.*?)</script>', html_out, re.DOTALL)
            self.assertIsNotNone(m)
            parsed = json.loads(m.group(1))
            mt = next(p for p in parsed["palettes"] if p["id"] == "marker-test")
            self.assertEqual(mt["name"], "Marker __JS__ __CSS__")

    def test_render_starship_valid_toml_and_palette_mapping(self) -> None:
        from theme.palettes import load_toml_file
        from theme.renderers import render_starship

        cat = load_catalog(REPO_ROOT, Path("/nonexistent-xdg"))
        pal = cat.palettes["monokai-pro-spectrum"]
        base_text = (REPO_ROOT / "starship" / "starship.toml").read_text(encoding="utf-8")
        rendered = render_starship(
            base_text,
            pal,
            {"directory": "bold cyan", "git_branch": "bright_magenta", "cmd_duration": "dimmed bright_black"},
        )
        with tempfile.TemporaryDirectory() as td:
            out_p = Path(td) / "starship.toml"
            out_p.write_text(rendered, encoding="utf-8")
            parsed = load_toml_file(out_p)

        self.assertEqual(parsed["palette"], "global")
        self.assertEqual(parsed["directory"]["style"], "bold prompt_dir")
        self.assertEqual(parsed["directory"]["truncation_length"], 4)
        self.assertEqual(parsed["git_branch"]["style"], "prompt_branch")
        self.assertEqual(parsed["cmd_duration"]["style"], "dimmed prompt_duration")
        self.assertEqual(parsed["username"]["style_root"], "bold prompt_root")
        self.assertEqual(parsed["character"]["success_symbol"], "[\\$](bold prompt_ok)")
        self.assertEqual(parsed["character"]["error_symbol"], "[\\$](bold prompt_err)")
        gp = parsed["palettes"]["global"]
        self.assertEqual(gp["prompt_dir"], pal.terminal_ansi["c6"])
        self.assertEqual(gp["prompt_branch"], pal.terminal_ansi["c13"])
        self.assertEqual(gp["prompt_duration"], pal.terminal_ansi["c8"])
        self.assertEqual(gp["prompt_ok"], pal.terminal_ansi["c2"])
        self.assertEqual(gp["prompt_err"], pal.terminal_ansi["c1"])
        self.assertEqual(gp["prompt_root"], pal.terminal_ansi["c1"])

    def test_prompt_config_persistence_shell_target_and_undo_roundtrip(self) -> None:
        from theme.actions import set_prompt_action, set_theme_action, undo_theme_action
        from theme.config import DEFAULT_PROMPT_ROLES, load_state, local_config_path
        from theme.palettes import load_toml_file
        from theme.targets import collect_status_diagnostics, plan_target_diffs

        with tempfile.TemporaryDirectory() as td:
            repo, ctx = _make_isolated_env(td)
            (repo / "starship").mkdir(parents=True, exist_ok=True)
            shutil.copy2(REPO_ROOT / "starship" / "starship.toml", repo / "starship" / "starship.toml")

            # Initial shell apply creates both palette.sh and starship.toml
            out0 = set_theme_action(ctx, "monokai-pro-spectrum", apps=("shell",))
            self.assertTrue(out0.ok)
            self.assertTrue(ctx.shell_palette_path.is_file())
            self.assertTrue(ctx.starship_config_path.is_file())
            p0 = load_toml_file(ctx.starship_config_path)
            self.assertEqual(p0["palettes"]["global"]["prompt_dir"], out0.catalog.palettes["monokai-pro-spectrum"].terminal_ansi["c4"])

            # Customizing prompt persists ONLY non-default overrides in [prompt] and regenerates starship.toml
            out1 = set_prompt_action(ctx, {"directory": "bold cyan", "git_branch": "bold bright_red"})
            self.assertTrue(out1.ok)
            self.assertEqual(out1.effective.prompt_overrides, {"directory": "bold cyan", "git_branch": "bold bright_red"})
            ltext = local_config_path(ctx.xdg_config_home).read_text(encoding="utf-8")
            self.assertIn("[prompt]", ltext)
            self.assertIn('directory = "bold cyan"', ltext)
            p1 = load_toml_file(ctx.starship_config_path)
            self.assertEqual(p1["palettes"]["global"]["prompt_dir"], out1.catalog.palettes["monokai-pro-spectrum"].terminal_ansi["c6"])
            self.assertEqual(p1["git_branch"]["style"], "bold prompt_branch")

            # Status probe detects starship.toml drift & diff reports update
            ctx.starship_config_path.write_text('palette = "global"\n', encoding="utf-8")
            cat, _s, _l, eff = load_state(ctx.repo_root, ctx.xdg_config_home)
            rows, _w = collect_status_diagnostics(ctx, eff, cat)
            shell_row = next(r for r in rows if r[0] == "shell")
            self.assertEqual(shell_row[3], "drifted")
            diffs = plan_target_diffs(ctx, eff, cat, apps=("shell",))
            self.assertTrue(any(d.path == ctx.starship_config_path and d.action == "update" for d in diffs))

            # Undo reverts [prompt] overrides AND restores starship.toml to Classic default
            undone = undo_theme_action(ctx)
            self.assertTrue(undone.ok)
            self.assertEqual(dict(undone.effective.prompt_overrides), {})
            self.assertEqual(dict(undone.effective.prompt_roles), dict(DEFAULT_PROMPT_ROLES))
            p2 = load_toml_file(ctx.starship_config_path)
            self.assertEqual(p2["palettes"]["global"]["prompt_dir"], undone.catalog.palettes["monokai-pro-spectrum"].terminal_ansi["c4"])

            # Unmanaging shell removes BOTH palette.sh and starship.toml
            out_unm = set_theme_action(ctx, "default", apps=("shell",))
            self.assertTrue(out_unm.ok)
            self.assertFalse(ctx.shell_palette_path.exists())
            self.assertFalse(ctx.starship_config_path.exists())

    def test_studio_api_terminal_prompt_and_cli_prompt_commands(self) -> None:
        import contextlib
        import threading
        import urllib.error
        import urllib.request

        from theme.studio import StudioHTTPServer

        with tempfile.TemporaryDirectory() as td:
            repo, ctx = _make_isolated_env(td)
            (repo / "starship").mkdir(parents=True, exist_ok=True)
            shutil.copy2(REPO_ROOT / "starship" / "starship.toml", repo / "starship" / "starship.toml")

            # CLI: show, set, reset
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = theme_main(["prompt"], ctx=ctx)
            self.assertEqual(rc, 0)
            self.assertIn("Starship Prompt Colors", buf.getvalue())

            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = theme_main(["prompt", "set", "directory", "bold", "accent"], ctx=ctx)
            self.assertEqual(rc, 0)
            self.assertTrue(ctx.starship_config_path.is_file())

            # Studio HTTP /api/terminal endpoint (prompt roles)
            srv = StudioHTTPServer(ctx, port=0, idle_timeout_s=0)
            thread = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
            thread.start()
            base = srv.url
            token = srv.token

            def _post(path: str, payload: dict, tok: str | None) -> tuple[int, dict]:
                req = urllib.request.Request(
                    base + path.lstrip("/"),
                    data=json.dumps(payload).encode("utf-8"),
                    method="POST",
                )
                req.add_header("Content-Type", "application/json")
                if tok is not None:
                    req.add_header("X-Dot-Token", tok)
                try:
                    with urllib.request.urlopen(req, timeout=3) as resp:
                        return resp.status, json.loads(resp.read().decode("utf-8"))
                except urllib.error.HTTPError as e:
                    with e:
                        return e.code, json.loads(e.read().decode("utf-8"))

            try:
                # HTML includes prompt metadata + promptTokens
                with urllib.request.urlopen(base, timeout=3) as resp:
                    html_body = resp.read().decode("utf-8")
                m = re.search(r'<script id="gallery-data" type="application/json">(.*?)</script>', html_body, re.DOTALL)
                self.assertIsNotNone(m)
                gdata = json.loads(m.group(1))
                self.assertIn("prompt", gdata)
                self.assertEqual(gdata["prompt"]["roles"]["directory"], "bold accent")
                self.assertIn("promptTokens", gdata["palettes"][0])

                # CSRF missing rejected
                st_no_tok, _ = _post("/api/terminal", {"palette": "velvet-dream"}, None)
                self.assertEqual(st_no_tok, 403)

                # Invalid segment / token rejected (400)
                st_bad_seg, _ = _post("/api/terminal", {"palette": "velvet-dream", "prompt": {"bogus": "accent"}}, token)
                self.assertEqual(st_bad_seg, 400)
                st_bad_tok, _ = _post("/api/terminal", {"palette": "velvet-dream", "prompt": {"directory": "not_a_token"}}, token)
                self.assertEqual(st_bad_tok, 400)

                # Valid custom update succeeds (supports bright_red and hyphen/purple aliases)
                st_ok, j_ok = _post(
                    "/api/terminal",
                    {"palette": "velvet-dream", "prompt": {"directory": "bold bright-red", "git_branch": "purple"}},
                    token,
                )
                self.assertEqual(st_ok, 200)
                self.assertTrue(j_ok["ok"])
                self.assertEqual(j_ok["state"]["prompt"]["directory"], "bold bright_red")
                self.assertEqual(j_ok["state"]["prompt"]["git_branch"], "magenta")

                # Resetting prompt via empty prompt object restores defaults
                st_rst, j_rst = _post("/api/terminal", {"palette": "velvet-dream", "prompt": {}}, token)
                self.assertEqual(st_rst, 200)
                self.assertTrue(j_rst["ok"])
                self.assertEqual(j_rst["state"]["promptOverrides"], {})
            finally:
                srv.request_shutdown()
                thread.join(timeout=2.0)
                srv.server_close()

    def test_dircolors_render_persistence_undo_api_and_cli(self) -> None:
        import contextlib
        import threading
        import urllib.error
        import urllib.request

        from theme.actions import (
            set_dircolors_action,
            set_theme_action,
            undo_theme_action,
        )
        from theme.config import DEFAULT_DIRCOLOR_ROLES, load_state, local_config_path
        from theme.renderers import render_dircolors_sh
        from theme.studio import StudioHTTPServer
        from theme.targets import collect_status_diagnostics, plan_target_diffs

        cat = load_catalog(REPO_ROOT, Path("/nonexistent-xdg"))
        pal = cat.palettes["velvet-dream"]
        base_dc = (REPO_ROOT / "shell" / ".dircolors").read_text(encoding="utf-8")
        rendered = render_dircolors_sh(
            base_dc,
            pal,
            {"dir": "bold cyan", "code": "fg", "archive": "yellow", "media": "accent"},
        )
        self.assertIn("LS_COLORS='", rendered)
        self.assertIn("export LS_COLORS", rendered)
        self.assertIn(":di=01;36:", rendered)
        self.assertIn(":*.py=00:", rendered)
        self.assertIn(":*.tar=00;33:", rendered)
        self.assertIn(":*.png=00;38;2;255;146;0:", rendered)

        with tempfile.TemporaryDirectory() as td:
            repo, ctx = _make_isolated_env(td)
            (repo / "shell").mkdir(parents=True, exist_ok=True)
            shutil.copy2(REPO_ROOT / "shell" / ".dircolors", repo / "shell" / ".dircolors")

            out0 = set_theme_action(ctx, "velvet-dream", apps=("shell",))
            self.assertTrue(out0.ok)
            self.assertTrue(ctx.dircolors_sh_path.is_file())

            out1 = set_dircolors_action(ctx, {"dir": "bold cyan", "code": "fg"})
            self.assertTrue(out1.ok)
            self.assertEqual(out1.effective.dircolor_overrides, {"dir": "bold cyan", "code": "fg"})
            ltext = local_config_path(ctx.xdg_config_home).read_text(encoding="utf-8")
            self.assertIn("[dircolors]", ltext)
            self.assertIn('dir = "bold cyan"', ltext)
            dc_text = ctx.dircolors_sh_path.read_text(encoding="utf-8")
            self.assertIn(":di=01;36:", dc_text)
            self.assertIn(":*.py=00:", dc_text)

            # Drift detection + diff on dircolors.sh
            ctx.dircolors_sh_path.write_text("LS_COLORS=''\nexport LS_COLORS\n", encoding="utf-8")
            cat_l, _s, _l, eff = load_state(ctx.repo_root, ctx.xdg_config_home)
            rows, _w = collect_status_diagnostics(ctx, eff, cat_l)
            self.assertEqual(next(r for r in rows if r[0] == "shell")[3], "drifted")
            diffs = plan_target_diffs(ctx, eff, cat_l, apps=("shell",))
            self.assertTrue(any(d.path == ctx.dircolors_sh_path and d.action == "update" for d in diffs))

            # Undo restores dircolors
            undone = undo_theme_action(ctx)
            self.assertTrue(undone.ok)
            self.assertEqual(dict(undone.effective.dircolor_overrides), {})
            self.assertEqual(dict(undone.effective.dircolor_roles), dict(DEFAULT_DIRCOLOR_ROLES))
            self.assertIn(":di=01;94:", ctx.dircolors_sh_path.read_text(encoding="utf-8"))

            # CLI commands
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                self.assertEqual(theme_main(["dircolors"], ctx=ctx), 0)
            self.assertIn("File & Directory Colors", buf.getvalue())
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(theme_main(["dircolors", "set", "dir", "bold", "cyan"], ctx=ctx), 0)
            self.assertIn(":di=01;36:", ctx.dircolors_sh_path.read_text(encoding="utf-8"))

            # Studio /api/terminal endpoint (dircolors roles)
            srv = StudioHTTPServer(ctx, port=0, idle_timeout_s=0)
            thread = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
            thread.start()
            base = srv.url
            token = srv.token

            def _post(path: str, payload: dict, tok: str | None) -> tuple[int, dict]:
                req = urllib.request.Request(
                    base + path.lstrip("/"),
                    data=json.dumps(payload).encode("utf-8"),
                    method="POST",
                )
                req.add_header("Content-Type", "application/json")
                if tok is not None:
                    req.add_header("X-Dot-Token", tok)
                try:
                    with urllib.request.urlopen(req, timeout=3) as resp:
                        return resp.status, json.loads(resp.read().decode("utf-8"))
                except urllib.error.HTTPError as e:
                    with e:
                        return e.code, json.loads(e.read().decode("utf-8"))

            try:
                st_no_tok, _ = _post("/api/terminal", {"palette": "velvet-dream"}, None)
                self.assertEqual(st_no_tok, 403)
                st_bad, _ = _post("/api/terminal", {"palette": "velvet-dream", "dircolors": {"bogus": "cyan"}}, token)
                self.assertEqual(st_bad, 400)
                st_ok, j_ok = _post("/api/terminal", {"palette": "velvet-dream", "dircolors": {"dir": "bold blue"}}, token)
                self.assertEqual(st_ok, 200)
                self.assertTrue(j_ok["ok"])
                self.assertEqual(j_ok["state"]["dircolors"]["dir"], "bold blue")
                st_rst, j_rst = _post("/api/terminal", {"palette": "velvet-dream", "dircolors": {}}, token)
                self.assertEqual(st_rst, 200)
                self.assertEqual(j_rst["state"]["dircolorOverrides"], {})
            finally:
                srv.request_shutdown()
                thread.join(timeout=2.0)
                srv.server_close()

            # Unmanaging shell removes dircolors.sh cleanly too
            out_unm = set_theme_action(ctx, "default", apps=("shell",))
            self.assertTrue(out_unm.ok)
            self.assertFalse(ctx.dircolors_sh_path.exists())

    def test_terminal_bg_shift_renderers_persistence_undo_api_and_cli(self) -> None:
        import contextlib
        import threading
        import urllib.error
        import urllib.request

        from theme.actions import set_terminal_bg_action, undo_theme_action
        from theme.config import adjust_terminal_bg, load_state, local_config_path
        from theme.renderers import (
            render_ghostty,
            render_t3,
            render_vscode_theme,
            render_zed,
            synthetic_t3_default_base,
        )
        from theme.studio import StudioHTTPServer
        from theme.targets import collect_status_diagnostics

        # Math: -100 reaches #000000, 0 is identity, positive gently lifts
        self.assertEqual(adjust_terminal_bg("#17191B", 0), "#17191B")
        self.assertEqual(adjust_terminal_bg("#17191B", -100), "#000000")
        self.assertEqual(adjust_terminal_bg("#17191B", -50), "#0C0D0E")
        self.assertEqual(adjust_terminal_bg("#020202", 50), "#282828")

        # All 4 renderers shift ONLY terminal bg, leaving editor/code bg untouched!
        cat = load_catalog(REPO_ROOT, Path("/nonexistent-xdg"))
        pal = cat.palettes["monokai-pro-spectrum"]
        adj = adjust_terminal_bg(pal.ui["bg"], -50)
        self.assertNotEqual(adj, pal.ui["bg"])

        gh = render_ghostty(pal, terminal_bg_shift=-50)
        self.assertIn(f"background = {adj}", gh)
        self.assertIn(f"cursor-text = {adj}", gh)

        zd = json.loads(render_zed(pal, terminal_bg_shift=-50))
        zd_style = zd["themes"][0]["style"]
        self.assertEqual(zd_style["editor.background"], pal.ui["bg"])
        self.assertEqual(zd_style["terminal.background"], adj)

        vs = json.loads(render_vscode_theme(pal, terminal_bg_shift=-50))
        self.assertEqual(vs["colors"]["editor.background"], pal.ui["bg"])
        self.assertEqual(vs["colors"]["terminal.background"], adj)

        t3_str, _w = render_t3(pal, synthetic_t3_default_base(pal), "default", terminal_bg_shift=-50)
        t3_doc = json.loads(t3_str)
        self.assertEqual(t3_doc["colors"]["codeBackground"], pal.ui["bg"])
        self.assertEqual(t3_doc["colors"]["terminalBackground"], adj)

        with tempfile.TemporaryDirectory() as td:
            _repo, ctx = _make_isolated_env(td)
            ctx.which = lambda name, _dirs=(): "/usr/bin/ghostty" if name in ("ghostty", "zed") else None
            ctx.t3_userdata_dir.mkdir(parents=True, exist_ok=True)

            out1 = set_terminal_bg_action(ctx, -50)
            self.assertTrue(out1.ok)
            self.assertEqual(out1.effective.terminal_bg_shift, -50)
            self.assertIn("terminal_bg_shift = -50", local_config_path(ctx.xdg_config_home).read_text(encoding="utf-8"))
            self.assertIn(f"background = {adjust_terminal_bg(out1.catalog.palettes[out1.effective.per_app['ghostty']].ui['bg'], -50)}", ctx.ghostty_theme_path.read_text(encoding="utf-8"))

            cat_l, _s, _l, eff = load_state(ctx.repo_root, ctx.xdg_config_home)
            rows, _w = collect_status_diagnostics(ctx, eff, cat_l)
            self.assertEqual(next(r for r in rows if r[0] == "ghostty")[3], "synced")

            undone = undo_theme_action(ctx)
            self.assertTrue(undone.ok)
            self.assertEqual(undone.effective.terminal_bg_shift, -15)

            # CLI: negative shift + show + reset
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(theme_main(["terminal-bg", "-40"], ctx=ctx), 0)
            _, _, _, eff_cli = load_state(ctx.repo_root, ctx.xdg_config_home)
            self.assertEqual(eff_cli.terminal_bg_shift, -40)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                self.assertEqual(theme_main(["terminal-bg"], ctx=ctx), 0)
            self.assertIn("-40% darker", buf.getvalue())

            # Studio /api/terminal endpoint (terminalBgShift)
            srv = StudioHTTPServer(ctx, port=0, idle_timeout_s=0)
            thread = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
            thread.start()
            base = srv.url
            token = srv.token

            def _post(path: str, payload: dict, tok: str | None) -> tuple[int, dict]:
                req = urllib.request.Request(
                    base + path.lstrip("/"),
                    data=json.dumps(payload).encode("utf-8"),
                    method="POST",
                )
                req.add_header("Content-Type", "application/json")
                if tok is not None:
                    req.add_header("X-Dot-Token", tok)
                try:
                    with urllib.request.urlopen(req, timeout=3) as resp:
                        return resp.status, json.loads(resp.read().decode("utf-8"))
                except urllib.error.HTTPError as e:
                    with e:
                        return e.code, json.loads(e.read().decode("utf-8"))

            try:
                st_no_tok, _ = _post("/api/terminal", {"palette": "velvet-dream", "bgShift": -20}, None)
                self.assertEqual(st_no_tok, 403)
                st_bad, _ = _post("/api/terminal", {"palette": "velvet-dream", "bgShift": 150}, token)
                self.assertEqual(st_bad, 400)
                st_ok, j_ok = _post("/api/terminal", {"palette": "velvet-dream", "bgShift": 25}, token)
                self.assertEqual(st_ok, 200)
                self.assertTrue(j_ok["ok"])
                self.assertEqual(j_ok["state"]["terminalBgShift"], 25)
                st_rst, j_rst = _post("/api/terminal", {"palette": "velvet-dream", "bgShift": 0}, token)
                self.assertEqual(st_rst, 200)
                self.assertEqual(j_rst["state"]["terminalBgShift"], 0)
            finally:
                srv.request_shutdown()
                thread.join(timeout=2.0)
                srv.server_close()

    def test_terminal_looks_bundle_actions_undo_privacy_api_and_cli(self) -> None:
        import contextlib
        import threading
        import urllib.error
        import urllib.request

        from theme.actions import (
            apply_terminal_action,
            build_state_payload,
            delete_look_action,
            save_look_action,
            undo_theme_action,
        )
        from theme.config import load_state
        from theme.looks import load_looks, private_looks_dir
        from theme.studio import StudioHTTPServer

        # Built-in starter looks load cleanly against real repo catalog
        real_cat = load_catalog(REPO_ROOT, Path("/nonexistent-xdg"))
        real_looks = load_looks(REPO_ROOT, Path("/nonexistent-xdg"), real_cat)
        self.assertIn("velvet-dream", real_looks.looks)
        self.assertIn("tangerine-pop", real_looks.looks)
        self.assertIn("ember-dread", real_looks.looks)
        self.assertEqual(real_looks.warnings, ())

        with tempfile.TemporaryDirectory() as td:
            repo, ctx = _make_isolated_env(td)
            (repo / "themes" / "looks").mkdir(parents=True, exist_ok=True)
            shutil.copy2(REPO_ROOT / "themes" / "looks" / "velvet-dream.toml", repo / "themes" / "looks" / "velvet-dream.toml")
            (repo / "starship").mkdir(parents=True, exist_ok=True)
            shutil.copy2(REPO_ROOT / "starship" / "starship.toml", repo / "starship" / "starship.toml")
            (repo / "shell").mkdir(parents=True, exist_ok=True)
            shutil.copy2(REPO_ROOT / "shell" / ".dircolors", repo / "shell" / ".dircolors")
            ctx.which = lambda name, _dirs=(): "/usr/bin/ghostty" if name == "ghostty" else None

            # 1) Save a custom private look + apply atomically
            out_save = save_look_action(
                ctx,
                name="Panda Deep",
                palette_id="panda-syntax",
                bg_shift=-50,
                prompt_roles={"directory": "bold cyan", "git_branch": "yellow"},
                dircolor_roles={"dir": "bold cyan", "code": "fg"},
                apply_now=True,
            )
            self.assertTrue(out_save.ok)
            self.assertEqual(out_save.effective.terminal_look, "panda-deep")
            self.assertEqual(out_save.effective.per_app["ghostty"], "panda-syntax")
            self.assertEqual(out_save.effective.per_app["shell"], "panda-syntax")
            self.assertEqual(out_save.effective.terminal_bg_shift, -50)
            self.assertEqual(out_save.effective.prompt_roles["directory"], "bold cyan")
            self.assertEqual(out_save.effective.dircolor_roles["dir"], "bold cyan")
            self.assertTrue((private_looks_dir(ctx.xdg_config_home) / "panda-deep.toml").is_file())

            # Public mode redacts private looks and active private terminalLook
            pub_state = build_state_payload(ctx, out_save.effective, out_save.catalog, public_only=True)
            self.assertEqual(pub_state["terminalLook"], "(private)")
            self.assertNotIn("panda-deep", [l["id"] for l in pub_state["looks"]])

            # 2) Switch to built-in look in 1 atomic call, then Undo restores panda-deep completely
            out_use = apply_terminal_action(ctx, look_id="velvet-dream")
            self.assertTrue(out_use.ok)
            self.assertEqual(out_use.effective.terminal_look, "velvet-dream")
            self.assertEqual(out_use.effective.per_app["ghostty"], "velvet-dream")
            self.assertEqual(out_use.effective.terminal_bg_shift, 30)

            undone = undo_theme_action(ctx)
            self.assertTrue(undone.ok)
            self.assertEqual(undone.effective.terminal_look, "panda-deep")
            self.assertEqual(undone.effective.per_app["ghostty"], "panda-syntax")
            self.assertEqual(undone.effective.terminal_bg_shift, -50)
            self.assertEqual(undone.effective.prompt_roles["directory"], "bold cyan")

            # 3) CLI: theme look list / save / use / delete
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                self.assertEqual(theme_main(["look"], ctx=ctx), 0)
            self.assertIn("panda-deep", buf.getvalue())
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(theme_main(["look", "use", "velvet-dream"], ctx=ctx), 0)
            _, _, _, eff_cl = load_state(ctx.repo_root, ctx.xdg_config_home)
            self.assertEqual(eff_cl.terminal_look, "velvet-dream")
            self.assertEqual(eff_cl.terminal_bg_shift, 30)

            # 4) Studio API: /api/terminal, /api/looks/save, /api/looks/delete
            srv = StudioHTTPServer(ctx, port=0, idle_timeout_s=0)
            thread = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
            thread.start()
            base = srv.url
            token = srv.token

            def _post(path: str, payload: dict, tok: str | None) -> tuple[int, dict]:
                req = urllib.request.Request(
                    base + path.lstrip("/"),
                    data=json.dumps(payload).encode("utf-8"),
                    method="POST",
                )
                req.add_header("Content-Type", "application/json")
                if tok is not None:
                    req.add_header("X-Dot-Token", tok)
                try:
                    with urllib.request.urlopen(req, timeout=3) as resp:
                        return resp.status, json.loads(resp.read().decode("utf-8"))
                except urllib.error.HTTPError as e:
                    with e:
                        return e.code, json.loads(e.read().decode("utf-8"))

            try:
                st_csrf, _ = _post("/api/terminal", {"palette": "velvet-dream"}, None)
                self.assertEqual(st_csrf, 403)

                st_t, j_t = _post(
                    "/api/terminal",
                    {
                        "palette": "velvet-dream",
                        "bgShift": 15,
                        "prompt": {"directory": "bold green"},
                        "dircolors": {"dir": "bold green"},
                    },
                    token,
                )
                self.assertEqual(st_t, 200)
                self.assertTrue(j_t["ok"])
                self.assertEqual(j_t["state"]["terminalBgShift"], 15)
                self.assertEqual(j_t["state"]["prompt"]["directory"], "bold green")
                self.assertEqual(j_t["state"]["dircolors"]["dir"], "bold green")
                self.assertIsNone(j_t["state"]["terminalLook"])

                st_s, j_s = _post(
                    "/api/looks/save",
                    {
                        "name": "Green Classic",
                        "palette": "velvet-dream",
                        "bgShift": 15,
                        "prompt": {"directory": "bold green"},
                        "dircolors": {"dir": "bold green"},
                    },
                    token,
                )
                self.assertEqual(st_s, 200)
                self.assertEqual(j_s["savedLookId"], "green-classic")
                self.assertEqual(j_s["state"]["terminalLook"], "green-classic")
                self.assertIn("green-classic", [l["id"] for l in j_s["state"]["looks"]])

                # Save-only (apply: false) saves the Look without changing active live terminal
                st_so, j_so = _post(
                    "/api/looks/save",
                    {
                        "name": "Draft Only",
                        "palette": "panda-syntax",
                        "bgShift": -25,
                        "apply": False,
                    },
                    token,
                )
                self.assertEqual(st_so, 200)
                self.assertEqual(j_so["savedLookId"], "draft-only")
                self.assertIn("draft-only", [l["id"] for l in j_so["state"]["looks"]])
                self.assertEqual(j_so["state"]["terminalLook"], "green-classic")
                self.assertEqual(j_so["state"]["terminalBgShift"], 15)

                # Refusing to delete built-in repo look
                st_del_repo, _ = _post("/api/looks/delete", {"id": "velvet-dream"}, token)
                self.assertEqual(st_del_repo, 400)

                # Deleting private look succeeds and clears active terminalLook
                st_del, j_del = _post("/api/looks/delete", {"id": "green-classic"}, token)
                self.assertEqual(st_del, 200)
                self.assertIsNone(j_del["state"]["terminalLook"])
                self.assertNotIn("green-classic", [l["id"] for l in j_del["state"]["looks"]])
            finally:
                srv.request_shutdown()
                thread.join(timeout=2.0)
                srv.server_close()

            # Deleting via direct action also works cleanly
            del_out = delete_look_action(ctx, "panda-deep")
            self.assertTrue(del_out.ok)

    def test_look_tree_defaults_and_web_contracts(self) -> None:
        from theme.config import (
            DEFAULT_DIRCOLOR_ROLES,
            DEFAULT_PROMPT_ROLES,
            load_state,
            normalize_prompt_style,
        )
        from theme.gallery import load_gallery_tokens, render_gallery_html

        # Defaults match Ember Dread and validate cleanly
        for seg, spec in DEFAULT_PROMPT_ROLES.items():
            self.assertEqual(normalize_prompt_style(spec, f"prompt.{seg}"), spec)
        for cat_k, spec in DEFAULT_DIRCOLOR_ROLES.items():
            self.assertEqual(normalize_prompt_style(spec, f"dircolors.{cat_k}"), spec)

        # Fresh machine with no theme.toml inherits seed editors + Ember Dread terminal Look
        cat, _seed, _local, eff = load_state(REPO_ROOT, Path("/nonexistent-xdg"))
        self.assertEqual(eff.main_palette, "monokai-pro-spectrum")
        self.assertEqual(eff.terminal_look, "ember-dread")
        self.assertEqual(eff.per_app["ghostty"], "ember-dread")
        self.assertEqual(eff.per_app["shell"], "ember-dread")
        self.assertEqual(eff.per_app["zed"], "monokai-pro-spectrum")
        self.assertEqual(eff.terminal_bg_shift, -15)

        html = render_gallery_html(cat, eff, load_gallery_tokens(REPO_ROOT), initial_theme="velvet-dream")
        for marker in (
            "btn-new-look",
            "look-tree-children",
            "overview-grid",
            "import-btn",
            "surface-slots-grid",
            "FOLLOW_MAIN_NODE",
            "Built-in preset (read-only)",
            "Save & Apply",
            "Duplicate…",
        ):
            self.assertIn(marker, html)

    def test_terminal_surface_overrides_across_renderers_looks_and_undo(self) -> None:
        from theme.actions import (
            apply_terminal_action,
            save_look_action,
            undo_theme_action,
        )
        from theme.config import load_state, resolve_surface_colors
        from theme.renderers import (
            render_ghostty,
            render_t3,
            render_vscode_theme,
            render_zed,
        )

        cat = load_catalog(REPO_ROOT, Path("/nonexistent-xdg"))
        pal = cat.palettes["panda-syntax"]
        surf = {"fg": "bright_white", "cursor": "red", "selection": "magenta"}
        sf = resolve_surface_colors(pal, bg_shift=-50, surface_roles=surf)
        self.assertEqual(sf["fg"], pal.terminal_ansi["c15"])
        self.assertEqual(sf["cursor"], pal.terminal_ansi["c1"])
        self.assertEqual(sf["selection"], pal.terminal_ansi["c5"])

        # Ghostty applies all 4 surface slots
        gh = render_ghostty(pal, terminal_bg_shift=-50, surface_roles=surf)
        self.assertIn(f"background = {sf['bg']}", gh)
        self.assertIn(f"foreground = {sf['fg']}", gh)
        self.assertIn(f"cursor-color = {sf['cursor']}", gh)
        self.assertIn(f"selection-background = {sf['selection']}", gh)

        # VS Code applies terminal surface slots without mutating editor slots
        vs = json.loads(render_vscode_theme(pal, terminal_bg_shift=-50, surface_roles=surf))
        self.assertEqual(vs["colors"]["terminal.background"], sf["bg"])
        self.assertEqual(vs["colors"]["terminal.foreground"], sf["fg"])
        self.assertEqual(vs["colors"]["terminalCursor.foreground"], sf["cursor"])
        self.assertEqual(vs["colors"]["terminal.selectionBackground"], sf["selection"])
        self.assertEqual(vs["colors"]["editor.background"], pal.ui["bg"])
        self.assertEqual(vs["colors"]["editorCursor.foreground"], pal.ui["cursor"])

        # Zed applies terminal bg & fg without mutating editor bg
        zd = json.loads(render_zed(pal, terminal_bg_shift=-50, surface_roles=surf))
        zstyle = zd["themes"][0]["style"]
        self.assertEqual(zstyle["terminal.background"], sf["bg"])
        self.assertEqual(zstyle["terminal.foreground"], sf["fg"])
        self.assertEqual(zstyle["editor.background"], pal.ui["bg"])

        # T3 applies terminal surface slots without mutating codeBackground
        t3_str, _w = render_t3(pal, {"appearance": "dark", "colors": {"canvas": "#191919"}}, "base1", terminal_bg_shift=-50, surface_roles=surf)
        t3 = json.loads(t3_str)
        self.assertEqual(t3["colors"]["terminalBackground"], sf["bg"])
        self.assertEqual(t3["colors"]["terminalForeground"], sf["fg"])
        self.assertEqual(t3["colors"]["terminalCursor"], sf["cursor"])
        self.assertEqual(t3["colors"]["terminalSelection"], sf["selection"])
        self.assertEqual(t3["colors"]["codeBackground"], pal.ui["bg"])

        # Round-trip save look -> switch look -> undo restores [surface]
        with tempfile.TemporaryDirectory() as td:
            repo, ctx = _make_isolated_env(td)
            (repo / "themes" / "looks").mkdir(parents=True, exist_ok=True)
            shutil.copy2(REPO_ROOT / "themes" / "looks" / "velvet-dream.toml", repo / "themes" / "looks" / "velvet-dream.toml")
            ctx.which = lambda name, _dirs=(): "/usr/bin/ghostty" if name == "ghostty" else None

            out = save_look_action(
                ctx,
                name="Panda Crimson",
                palette_id="panda-syntax",
                bg_shift=-50,
                surface_roles=surf,
                apply_now=True,
            )
            self.assertTrue(out.ok)
            self.assertEqual(out.effective.surface_roles["cursor"], "red")
            self.assertEqual(out.effective.surface_roles["selection"], "magenta")

            apply_terminal_action(ctx, look_id="velvet-dream")
            _, _, _, eff_c = load_state(ctx.repo_root, ctx.xdg_config_home)
            self.assertEqual(eff_c.surface_roles["cursor"], "default")

            undo_theme_action(ctx)
            _, _, _, eff_u = load_state(ctx.repo_root, ctx.xdg_config_home)
            self.assertEqual(eff_u.surface_roles["cursor"], "red")
            self.assertEqual(eff_u.surface_roles["fg"], "bright_white")

    def test_milestone1_correctness_security_and_parity_regressions(self) -> None:
        import threading
        import urllib.error
        import urllib.request

        from theme.config import resolve_surface_colors
        from theme.gallery import load_gallery_tokens, render_gallery_html
        from theme.history import snapshot_to_doc
        from theme.importer import (
            ImportError_,
            _norm_hex,
            _parse_itermcolors,
            _parse_vscode_json,
        )
        from theme.io_safety import ensure_not_under_repo
        from theme.looks import load_looks
        from theme.renderers import (
            VSCODE_CHROME_DARK_MODERN,
            render_vscode_theme,
            render_zed,
        )
        from theme.studio import StudioHTTPServer
        from theme.targets import _unmanage_vscode, plan_target_diffs

        with tempfile.TemporaryDirectory() as td:
            repo, ctx = _make_isolated_env(td)

            # 1) Symlinked subdir into repo root is blocked by ensure_not_under_repo
            sneaky_link = Path(td) / "sub_link"
            sneaky_link.symlink_to(repo / "themes")
            with self.assertRaises(ThemeIOError):
                ensure_not_under_repo(sneaky_link / "newfile.toml", repo)

            # Double FileLock.acquire() is idempotent and does not leak fd
            with FileLock(ctx.lock_path, repo_root=repo) as lk:
                fd0 = lk._fd
                lk.acquire()
                self.assertEqual(lk._fd, fd0)

            # 2) Private shadow of repo palette preserves built-in looks & repo extends chains
            (repo / "themes" / "looks").mkdir(parents=True, exist_ok=True)
            shutil.copy2(
                REPO_ROOT / "themes" / "looks" / "tangerine-pop.toml",
                repo / "themes" / "looks" / "tangerine-pop.toml",
            )
            priv_dir = ctx.xdg_config_home / "dot" / "palettes"
            _write_fake_palette(priv_dir, "monokai-pro-spectrum", bg="#111111")
            cat = load_catalog(repo, ctx.xdg_config_home)
            self.assertIn("monokai-pro-spectrum", cat.shadowed_ids)
            looks = load_looks(repo, ctx.xdg_config_home, cat)
            self.assertIn("tangerine-pop", looks.looks)

            # 3) snapshot_to_doc sanitizes corrupt default/t3_base so undo never wedges
            bad_doc, _ = snapshot_to_doc({"default": "BAD SLUG!", "t3_base": "global-theme"})
            self.assertIsNone(bad_doc.default)
            self.assertIsNone(bad_doc.t3_base)

            # 4) Importer composites #RRGGBBAA over bg, rejects empty JSON, wraps corrupt plist
            self.assertEqual(_norm_hex("#FFFFFF10", bg="#000000"), "#101010")
            self.assertEqual(_norm_hex("#ABC"), "#AABBCC")
            with self.assertRaises(ImportError_):
                _parse_vscode_json({"name": "not-a-theme"}, Path("pkg.json"))
            bad_plist = Path(td) / "corrupt.itermcolors"
            bad_plist.write_text("not xml at all", encoding="utf-8")
            with self.assertRaises(ImportError_):
                _parse_itermcolors(bad_plist)

            # 5) render_zed / render_vscode_theme use terminal_ansi; Ghostty OSC honors bg_shift + surface
            _write_fake_palette(priv_dir, "term-ovr", bg="#202020")
            ovr_path = priv_dir / "term-ovr.toml"
            ovr_path.write_text(
                ovr_path.read_text(encoding="utf-8") + '\n[terminal]\nc1 = "#ABCDEF"\n',
                encoding="utf-8",
            )
            cat2 = load_catalog(repo, ctx.xdg_config_home)
            pal_ovr = cat2.palettes["term-ovr"]
            zd = json.loads(render_zed(pal_ovr))
            self.assertEqual(zd["themes"][0]["style"]["terminal.ansi.red"], "#ABCDEF")
            vs = json.loads(render_vscode_theme(pal_ovr))
            self.assertEqual(vs["colors"]["terminal.ansiRed"], "#ABCDEF")
            sf = resolve_surface_colors(pal_ovr, bg_shift=-50, surface_roles={"cursor": "accent"})
            osc = build_osc_palette_seq(
                pal_ovr, "ghostty", terminal_bg_shift=-50, surface_roles={"cursor": "accent"}
            )
            self.assertIn(f"\x1b]11;{sf['bg']}\x07", osc)
            self.assertIn(f"\x1b]12;{sf['cursor']}\x07", osc)

            # 6) Unmanaged VS Code plans unchanged (no bogus remove) and sets changed=False
            eff_unm = resolve_effective(
                SelectionDoc(default="panda-syntax"),
                SelectionDoc(apps=(("vscode", "default"),)),
                cat2,
                local_exists=True,
            )
            diffs = plan_target_diffs(ctx, eff_unm, cat2, apps=("vscode",))
            self.assertEqual(len(diffs), 1)
            self.assertEqual(diffs[0].action, "unchanged")
            self.assertFalse(_unmanage_vscode(ctx).changed)

            # 7) --public redacts static terminalLook, embeds vscodeChrome, blocks look writes with 403 & sends security headers
            eff_priv_look = resolve_effective(
                SelectionDoc(default="panda-syntax"),
                SelectionDoc(default="panda-syntax", terminal_look="secret-look"),
                cat2,
                local_exists=True,
            )
            pub_html = render_gallery_html(
                cat2, eff_priv_look, load_gallery_tokens(REPO_ROOT), public_only=True
            )
            m = re.search(
                r'<script id="gallery-data" type="application/json">(.*?)</script>', pub_html, re.DOTALL
            )
            self.assertIsNotNone(m)
            gdata = json.loads(m.group(1))
            self.assertEqual(gdata["terminalLook"], "(private)")
            self.assertEqual(gdata["vscodeChrome"]["accent"], VSCODE_CHROME_DARK_MODERN["accent"])

            srv = StudioHTTPServer(ctx, port=0, public_only=True, idle_timeout_s=0)
            thread = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
            thread.start()
            try:
                with urllib.request.urlopen(srv.url, timeout=3) as resp:
                    self.assertEqual(resp.headers.get("X-Frame-Options"), "DENY")
                    self.assertEqual(resp.headers.get("X-Content-Type-Options"), "nosniff")
                    self.assertIn("frame-ancestors 'none'", resp.headers.get("Content-Security-Policy") or "")

                req = urllib.request.Request(
                    srv.url + "api/looks/save",
                    data=json.dumps({"name": "Nope", "palette": "panda-syntax"}).encode("utf-8"),
                    method="POST",
                )
                req.add_header("Content-Type", "application/json")
                req.add_header("X-Dot-Token", srv.token)
                with self.assertRaises(urllib.error.HTTPError) as cm:
                    urllib.request.urlopen(req, timeout=3)
                try:
                    self.assertEqual(cm.exception.code, 403)
                finally:
                    cm.exception.close()
            finally:
                srv.request_shutdown()
                thread.join(timeout=2.0)
                srv.server_close()

    def test_milestone3_acyclic_dag_unified_adapters_and_js_bundle(self) -> None:
        import ast

        from theme.gallery import _load_web_assets
        from theme.targets import LIVE_PREVIEW_APPS, TARGET_REGISTRY, TargetRenderInput

        theme_dir = REPO_ROOT / "lib" / "theme"
        graph: dict[str, list[str]] = {}
        for py in sorted(theme_dir.glob("*.py")):
            mod = py.stem
            tree = ast.parse(py.read_text(encoding="utf-8"))
            deps: set[str] = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.module and node.module.startswith("theme."):
                    deps.add(node.module.split(".")[1])
                elif isinstance(node, ast.Import):
                    for alias in node.names:
                        if alias.name.startswith("theme."):
                            deps.add(alias.name.split(".")[1])
            deps.discard(mod)
            graph[mod] = sorted(deps)

        cycles: list[list[str]] = []

        def _dfs(u: str, path: list[str]) -> None:
            for v in graph.get(u, []):
                if v in path:
                    cycles.append(path[path.index(v) :] + [v])
                else:
                    _dfs(v, path + [v])

        for m in graph:
            _dfs(m, [m])
        self.assertEqual(cycles, [], f"circular imports in lib/theme: {cycles}")

        # TargetAdapter unified dispatch contract & derived LIVE_PREVIEW_APPS
        self.assertEqual(tuple(TARGET_REGISTRY.keys()), VALID_APPS)
        self.assertEqual(
            LIVE_PREVIEW_APPS,
            frozenset(k for k, ad in TARGET_REGISTRY.items() if ad.supports_live_preview),
        )
        with tempfile.TemporaryDirectory() as td:
            _repo, ctx = _make_isolated_env(td)
            cat = load_catalog(ctx.repo_root, ctx.xdg_config_home)
            pal = cat.palettes["panda-syntax"]
            spec = TargetRenderInput(palette=pal, terminal_bg_shift=-15)
            diffs = TARGET_REGISTRY["ghostty"].plan_diff(ctx, spec)
            self.assertEqual(len(diffs), 1)
            self.assertEqual(diffs[0].action, "create")

        # Modular web JS bundle loads cleanly in strict order
        _tpl, _css, js = _load_web_assets()
        self.assertIn('"use strict";', js)
        for mod_name in (
            "01-core.js",
            "02-state.js",
            "03-renderers.js",
            "04-rail-topbar.js",
            "05-stage-terminal.js",
            "06-stage-editors.js",
            "07-dock.js",
            "08-api-events.js",
        ):
            self.assertIn(f"/* === {mod_name} === */", js)

    def test_help_flag_returns_clean_grouped_usage(self) -> None:
        from theme.cli import _has_local_gui

        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = theme_main(["--help"])
        self.assertEqual(rc, 0)
        out = buf.getvalue()
        self.assertIn("Usage:", out)
        self.assertIn("Switch & Inspect:", out)
        self.assertIn("Customize Terminal & UI:", out)
        self.assertIn("Targets:", out)
        self.assertIn("tui [--app APP|looks]", out)
        self.assertNotIn("{pick,set,follow,", out)

        # Smart default: studio locally on macOS/GUI Linux; tui over SSH or headless Linux
        self.assertTrue(_has_local_gui({}, platform="darwin"))
        self.assertFalse(_has_local_gui({"SSH_CONNECTION": "1 2 3 4"}, platform="darwin"))
        self.assertTrue(_has_local_gui({"WAYLAND_DISPLAY": "wayland-0"}, platform="linux"))
        self.assertFalse(_has_local_gui({}, platform="linux"))
        self.assertFalse(_has_local_gui({"DISPLAY": ":0", "SSH_TTY": "/dev/pts/0"}, platform="linux"))

        with tempfile.TemporaryDirectory() as td:
            _repo, ctx = _make_isolated_env(td)
            with (
                mock.patch("theme.cli._has_local_gui", return_value=True),
                mock.patch("theme.cli._cmd_index", return_value=0) as m_studio,
            ):
                self.assertEqual(theme_main([], ctx=ctx), 0)
                m_studio.assert_called_once()
                self.assertTrue(m_studio.call_args.kwargs["live"])
            with (
                mock.patch("theme.cli._has_local_gui", return_value=False),
                mock.patch("theme.cli._cmd_pick", return_value=0) as m_tui,
            ):
                self.assertEqual(theme_main([], ctx=ctx), 0)
                m_tui.assert_called_once()
            with mock.patch("theme.cli._cmd_pick", return_value=0) as m_tui2:
                self.assertEqual(theme_main(["tui", "--app", "looks"], ctx=ctx), 0)
                self.assertEqual(m_tui2.call_args.kwargs["app"], "looks")
            with mock.patch("theme.cli._cmd_pick", return_value=0) as m_pick_alias:
                self.assertEqual(theme_main(["pick"], ctx=ctx), 0)
                m_pick_alias.assert_called_once()

    def test_tui_looks_tab_switch_stage_unstage_and_follow_main(self) -> None:
        from theme.looks import load_looks
        from theme.picker import TABS

        with tempfile.TemporaryDirectory() as td:
            repo, ctx = _make_isolated_env(td)
            cat = load_catalog(repo, ctx.xdg_config_home)
            looks = load_looks(repo, ctx.xdg_config_home, cat)
            self.assertIn("velvet-dream", looks.looks)

            # Frame renders cleanly at wide and compact sizes with Looks tab focused
            for cols, rows in ((130, 36), (96, 28), (70, 20)):
                frame = render_picker_frame(
                    ordered_ids=cat.ordered_ids(),
                    catalog=cat,
                    tab_idx=1,
                    cursor=1,
                    main_palette_id="monokai-pro-spectrum",
                    exceptions={"ghostty": "ember-dread", "shell": "ember-dread"},
                    look_catalog=looks,
                    active_look_id="ember-dread",
                    size=(cols, rows),
                )
                lines = frame[len("\x1b[H") :].split("\n")
                self.assertEqual(len(lines), rows)
                for idx, ln in enumerate(lines):
                    self.assertEqual(_vis_len(ln), cols, f"Looks width mismatch row {idx} at {cols}x{rows}")
                self.assertIn("TERMINAL LOOKS", frame)
                self.assertIn("terminal & shell", frame)
                self.assertNotIn("train.py", frame)

            # Looks tab is the sole terminal tab (no separate ghostty/shell tabs; bat tab shows delta+bat)
            self.assertNotIn("ghostty", TABS)
            self.assertNotIn("shell", TABS)
            bframe = render_picker_frame(
                ordered_ids=cat.ordered_ids(),
                catalog=cat,
                tab_idx=2,  # bat
                cursor=1,
                main_palette_id="monokai-pro-spectrum",
                exceptions={},
                look_catalog=looks,
                size=(130, 36),
            )
            self.assertIn("git diff (delta)", bframe)
            self.assertIn("bat · Python", bframe)

            # Switch to last look (velvet-dream) via Looks tab (`app="looks"`)
            out_switch = io.StringIO()
            with mock.patch("sys.stdout", out_switch):
                keys = iter(["end", "enter"])
                self.assertEqual(
                    run_picker(
                        ctx,
                        app="looks",
                        stdout=io.StringIO(),
                        env={"TERM": "xterm-256color"},
                        read_key_fn=lambda _fd, _to: next(keys, "cancel"),
                    ),
                    0,
                )
            loc1, _ = load_local_config(local_config_path(ctx.xdg_config_home))
            last_look_id = looks.ordered_ids()[-1]
            self.assertEqual(loc1.terminal_look, last_look_id)
            self.assertEqual(loc1.apps_dict()["ghostty"], looks.looks[last_look_id].palette)
            self.assertEqual(loc1.apps_dict()["shell"], looks.looks[last_look_id].palette)
            self.assertIn("Terminal Look", out_switch.getvalue())

            # Stage a different look then Backspace unstages cleanly back to saved look
            with mock.patch("sys.stdout", io.StringIO()):
                keys_unstage = iter(["home", "select", "unstage", "enter"])
                self.assertEqual(
                    run_picker(
                        ctx,
                        app="looks",
                        stdout=io.StringIO(),
                        env={"TERM": "xterm-256color"},
                        read_key_fn=lambda _fd, _to: next(keys_unstage, "cancel"),
                    ),
                    0,
                )
            loc_same, _ = load_local_config(local_config_path(ctx.xdg_config_home))
            self.assertEqual(loc_same.terminal_look, last_look_id)

            # Row 0 (Follow main) resets terminal look & unpins ghostty/shell
            with mock.patch("sys.stdout", io.StringIO()):
                keys_follow = iter(["home", "enter"])
                self.assertEqual(
                    run_picker(
                        ctx,
                        app="looks",
                        stdout=io.StringIO(),
                        env={"TERM": "xterm-256color"},
                        read_key_fn=lambda _fd, _to: next(keys_follow, "cancel"),
                    ),
                    0,
                )
            loc_follow, _ = load_local_config(local_config_path(ctx.xdg_config_home))
            self.assertIsNone(loc_follow.terminal_look)
            self.assertEqual(loc_follow.terminal_bg_shift, 0)
            self.assertNotIn("ghostty", loc_follow.apps_dict())
            self.assertNotIn("shell", loc_follow.apps_dict())

            # Custom unsaved terminal (ghostty pinned with no Look) shows `Current (unsaved)` row
            # and pressing Enter immediately keeps the custom combo instead of resetting to Main!
            with mock.patch("sys.stdout", io.StringIO()):
                self.assertEqual(theme_main(["set", "panda-syntax", "--app", "ghostty"], ctx=ctx), 0)
                self.assertEqual(theme_main(["terminal-bg", "-20"], ctx=ctx), 0)
            custom_tty = io.StringIO()
            with mock.patch("sys.stdout", io.StringIO()):
                keys_keep = iter(["enter"])
                self.assertEqual(
                    run_picker(
                        ctx,
                        app="looks",
                        stdout=custom_tty,
                        env={"TERM": "xterm-256color"},
                        read_key_fn=lambda _fd, _to: next(keys_keep, "cancel"),
                    ),
                    0,
                )
            self.assertIn("Current (CLI)", custom_tty.getvalue())
            loc_custom, _ = load_local_config(local_config_path(ctx.xdg_config_home))
            self.assertIsNone(loc_custom.terminal_look)
            self.assertEqual(loc_custom.apps_dict()["ghostty"], "panda-syntax")
            self.assertEqual(loc_custom.terminal_bg_shift, -20)

    def test_holistic_review_regressions(self) -> None:
        from theme.config import load_state
        from theme.gallery import load_gallery_tokens, render_gallery_html
        from theme.picker import build_osc_reset_seq

        # 1) Shell OSC reset with None palette resets ANSI 0..15 instead of leaking
        self.assertEqual(build_osc_reset_seq("shell", None), "\x1b]104\x07")

        with tempfile.TemporaryDirectory() as td:
            repo, ctx = _make_isolated_env(td)
            # 2) `theme seed` without local theme.toml preserves seed.terminal_look (no immediate drift)
            with mock.patch("sys.stdout", io.StringIO()):
                self.assertEqual(theme_main(["seed", "dark-modern"], ctx=ctx), 0)
            cat, seed, _local, eff = load_state(repo, ctx.xdg_config_home)
            self.assertEqual(seed.default, "dark-modern")
            self.assertEqual(seed.terminal_look, "ember-dread")
            self.assertEqual(eff.terminal_look, "ember-dread")
            self.assertEqual(eff.terminal_bg_shift, -15)
            # Ghostty was rendered with ember-dread (shifted bg), not raw dark-modern
            self.assertIn("141517", ctx.ghostty_theme_path.read_text(encoding="utf-8"))

            # 3) `theme terminal-bg -40%` (negative with trailing %) & case-insensitive `--app Looks`
            with mock.patch("sys.stdout", io.StringIO()):
                self.assertEqual(theme_main(["terminal-bg", "-40%"], ctx=ctx), 0)
            loc_bg, _ = load_local_config(local_config_path(ctx.xdg_config_home))
            self.assertEqual(loc_bg.terminal_bg_shift, -40)
            with mock.patch("theme.cli._cmd_pick", return_value=0) as m_tui:
                self.assertEqual(theme_main(["tui", "--app", "Looks"], ctx=ctx), 0)
                self.assertEqual(m_tui.call_args.kwargs["app"], "looks")

            # 4) Static gallery embeds terminalPalette & terminalFollowsMain accurately
            _c, _s, _l, eff_now = load_state(repo, ctx.xdg_config_home)
            html = render_gallery_html(cat, eff_now, load_gallery_tokens(repo))
            self.assertIn('"terminalPalette":"ember-dread"', html)
            self.assertIn('"terminalFollowsMain":false', html)


if __name__ == "__main__":
    unittest.main()
