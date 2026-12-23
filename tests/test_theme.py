"""Unit and integration tests for standalone `bin/theme` and `lib/theme/`."""

from __future__ import annotations

import io
import json
import os
import plistlib
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

# Keep working tree clean even if invoked without `-B`
sys.dont_write_bytecode = True

REPO_ROOT = Path(__file__).resolve().parent.parent
LIB_DIR = REPO_ROOT / "lib"
if str(LIB_DIR) not in sys.path:
    sys.path.insert(0, str(LIB_DIR))

from theme.cli import main as theme_main  # noqa: E402
from theme.config import (  # noqa: E402
    ConfigError,
    SelectionDoc,
    detect_masked_warnings,
    load_local_config,
    load_shared_config,
    local_config_path,
    reset_local_config,
    resolve_effective,
    save_local_config,
    save_shared_config,
    shared_config_path,
    validate_palette_for_save,
    validate_t3_base_id,
    with_updated_selection,
)
from theme.io_safety import (  # noqa: E402
    FileLock,
    ThemeIOError,
    ThemeLockError,
    safe_atomic_write,
    strip_jsonc,
)
from theme.palettes import (  # noqa: E402
    PaletteError,
    contrast_ratio,
    load_catalog,
    parse_palette_file,
)
from theme.picker import (  # noqa: E402
    PreviewTransaction,
    _vis_len,
    build_osc_palette_seq,
    build_osc_reset_seq,
    detect_osc_mode,
    parse_key_bytes,
    render_picker_frame,
    run_picker,
)
from theme.renderers import (  # noqa: E402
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
    render_zed,
    synthetic_t3_default_base,
)
from theme.targets import (  # noqa: E402
    BAT_MANAGED_HEADER,
    TargetContext,
    apply_effective,
    collect_status_diagnostics,
    resolve_t3_base,
)


def _write_fake_palette(directory: Path, pid: str, *, bg: str = "#17191B", accent: str = "#EE9440", appearance: str = "dark") -> Path:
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


def _make_isolated_env(td: str) -> tuple:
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
    ctx = TargetContext(
        repo_root=repo,
        home=home,
        xdg_config_home=xdg_cfg,
        xdg_state_home=xdg_state,
        t3code_home=t3_home,
        os_name="macos",
        which=lambda _n, _e=(): None,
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
                    "classic",
                    "dark-modern",
                    "monokai-night",
                    "monokai-pro",
                    "monokai-pro-spectrum",
                    "catppuccin-mocha-transparent",
                    "blume",
                    "dracula",
                },
            )
            self.assertEqual(cat.warnings, ())

            # Add private palette + one that shadows a repo ID
            priv_dir = ctx.xdg_config_home / "dot" / "palettes"
            _write_fake_palette(priv_dir, "nosferatu", bg="#17191B")
            _write_fake_palette(priv_dir, "dracula", bg="#282A36")

            cat2 = load_catalog(repo, ctx.xdg_config_home)
            self.assertIn("nosferatu", cat2.private_ids)
            self.assertFalse(cat2.is_repo_shared_eligible("nosferatu"))
            self.assertTrue(cat2.is_repo_shared_eligible("dracula"))
            self.assertIn("dracula", cat2.shadowed_ids)
            self.assertTrue(any("shadows repo" in w for w in cat2.warnings))

    def test_invalid_palettes_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            # Light appearance rejected in v1
            p_light = _write_fake_palette(d, "daylight", appearance="light")
            with self.assertRaises(PaletteError):
                parse_palette_file(p_light, source="repo")

            # Lowercase hex rejected
            p_low = _write_fake_palette(d, "lowhex", bg="#17191b")
            with self.assertRaises(PaletteError):
                parse_palette_file(p_low, source="repo")

            # Mismatched id != stem rejected
            p_mis = _write_fake_palette(d, "good-id")
            renamed = d / "wrong-stem.toml"
            p_mis.rename(renamed)
            with self.assertRaises(PaletteError):
                parse_palette_file(renamed, source="repo")


class SelectionAndPrecedenceTests(unittest.TestCase):
    def test_precedence_private_guard_and_mask_warnings(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo, ctx = _make_isolated_env(td)
            _write_fake_palette(ctx.xdg_config_home / "dot" / "palettes", "nosferatu")
            cat = load_catalog(repo, ctx.xdg_config_home)

            shared = load_shared_config(shared_config_path(repo))
            self.assertEqual(shared.default, "monokai-pro")
            self.assertEqual(shared.t3_base, "t3-clawd-custom")

            # Private palette blocked from --shared
            with self.assertRaises(ConfigError):
                validate_palette_for_save("nosferatu", cat, shared=True)
            # Allowed locally
            validate_palette_for_save("nosferatu", cat, shared=False)

            local = SelectionDoc(default="nosferatu", apps=(("zed", "dracula"),))
            shared2 = SelectionDoc(default="monokai-pro", t3_base="t3-clawd-custom", apps=(("bat", "blume"),))
            eff = resolve_effective(shared2, local, cat)
            self.assertEqual(eff.per_app["zed"], "dracula")
            self.assertEqual(eff.per_app_source["zed"], "local.apps")
            self.assertEqual(eff.per_app["ghostty"], "nosferatu")
            self.assertEqual(eff.per_app_source["ghostty"], "local.default")
            # local.default overrides shared.apps!
            self.assertEqual(eff.per_app["bat"], "nosferatu")
            self.assertEqual(eff.per_app_source["bat"], "local.default")

            # Saving local default when local.apps[zed] exists warns
            masks = detect_masked_warnings(eff, scope="local", target_app=None, saved_palette="nosferatu")
            self.assertTrue(any("zed=dracula" in m for m in masks))

            # Saving shared default when local.default exists warns
            masks_s = detect_masked_warnings(eff, scope="shared", target_app=None, saved_palette="monokai-pro")
            self.assertTrue(any("machine-local default" in m for m in masks_s))

    def test_malformed_local_recovery_and_empty_unlink(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo, ctx = _make_isolated_env(td)
            lpath = local_config_path(ctx.xdg_config_home)
            lpath.parent.mkdir(parents=True)
            lpath.write_text("this is = [not valid toml\n", encoding="utf-8")

            local, warns = load_local_config(lpath)
            self.assertTrue(local.is_empty())
            self.assertTrue(any("malformed" in w for w in warns))

            # reset-local works without parsing
            self.assertTrue(reset_local_config(ctx.xdg_config_home, repo))
            self.assertFalse(lpath.exists())

            # Saving empty SelectionDoc unlinks theme.toml
            save_local_config(ctx.xdg_config_home, repo, SelectionDoc(default="dracula"))
            self.assertTrue(lpath.is_file())
            cleared = with_updated_selection(SelectionDoc(default="dracula"), unset=True)
            save_local_config(ctx.xdg_config_home, repo, cleared)
            self.assertFalse(lpath.exists())

    def test_missing_palette_falls_back_softly(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo, ctx = _make_isolated_env(td)
            cat = load_catalog(repo, ctx.xdg_config_home)
            shared = SelectionDoc(default="monokai-pro")
            local = SelectionDoc(default="nonexistent-palette")
            eff = resolve_effective(shared, local, cat)
            self.assertEqual(eff.per_app["ghostty"], "monokai-pro")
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
                self.assertEqual(parsed["name"], "Dot Active")
                # Clawd UI colors untouched
                self.assertEqual(parsed["colors"]["canvas"], "#191919")
                self.assertEqual(parsed["colors"]["sidebar"], "#1F1F1F")
                self.assertEqual(parsed["colors"]["accent"], "#D97757")
                self.assertEqual(parsed["variants"], base_data["variants"])
                # 6 embedded colors come from active palette
                self.assertEqual(parsed["colors"]["codeBackground"], pal.ui["bg"])
                self.assertEqual(parsed["colors"]["codeForeground"], pal.ui["fg"])
                self.assertEqual(parsed["colors"]["terminalBackground"], pal.ui["bg"])
                self.assertEqual(parsed["colors"]["terminalForeground"], pal.ui["fg"])
                self.assertEqual(parsed["colors"]["terminalCursor"], pal.ui["cursor"])
                self.assertEqual(parsed["colors"]["terminalSelection"], pal.ui["selection"])
                # syntax.dark regenerated from active palette
                self.assertEqual(parsed["syntax"]["dark"]["keyword"]["color"], pal.syntax["keyword"])
                self.assertEqual(parsed["syntax"]["dark"]["string"]["color"], pal.syntax["string"])
                # Delimited Shiki + pierre-dark diff rules present
                css = parsed["css"]
                self.assertIn(T3_CSS_START, css)
                self.assertIn(T3_CSS_END, css)
                self.assertIn(f"--diffs-addition-color-override:{pal.syntax['added']}", css)
                self.assertIn(".dark :is(.chat-markdown-codeblock,.shiki)", css)
                self.assertIn('[data-language=diff i],[data-language=patch i]', css)
                self.assertIn(f"color:{pal.ui['fg_muted']}!important", css)

                # Contrast border triggers for catppuccin & nosferatu, not monokai-pro
                border_snippet = f"border-color:{pal.ui['border']}!important"
                if contrast_ratio(pal.ui["bg"], "#191919") < 1.06:
                    self.assertIn(border_snippet, css, f"expected low-contrast border for {pid}")
                else:
                    self.assertNotIn(border_snippet, css, f"unexpected border for {pid}")

                # Idempotency: re-composing on previous output strips old block cleanly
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
        for bad in ("dot-active", "system", "light", "dark", "../evil", "a" * 49, "BadCase"):
            with self.assertRaises(ConfigError):
                validate_t3_base_id(bad)

        with tempfile.TemporaryDirectory() as td:
            repo, ctx = _make_isolated_env(td)
            cat = load_catalog(repo, ctx.xdg_config_home)
            pal = cat.palettes["dracula"]

            # Synthetic "default" base includes canvas & accent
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

            # Forbidden @import / external url() rejected
            bad_base = dict(synthetic_t3_default_base(pal), css='@import url("https://evil.example/x.css");')
            with self.assertRaises(RenderError):
                render_t3(pal, bad_base, "default")

            # Missing custom t3_base falls back softly to t3-clawd-custom
            fb_id, _fb_data, fb_origin, fb_warns = resolve_t3_base(ctx, "missing-base", pal)
            self.assertEqual(fb_id, "t3-clawd-custom")
            self.assertEqual(fb_origin, "repo")
            self.assertTrue(any("not found" in w for w in fb_warns))

    def test_clawd_layout_css_matches_base_json(self) -> None:
        """Ensure t3/themes/clawd-layout.css does not silently drift from t3-clawd-custom.json."""
        json_css = json.loads((REPO_ROOT / "t3" / "themes" / "t3-clawd-custom.json").read_text(encoding="utf-8"))["css"]
        raw_css = (REPO_ROOT / "t3" / "themes" / "clawd-layout.css").read_text(encoding="utf-8")
        # Strip leading header comment and blank lines/indentation from clawd-layout.css
        body = raw_css.split("*/", 1)[1]
        norm_file = "\n".join(line.strip() for line in body.splitlines() if line.strip() and not line.strip().startswith("/*"))
        # Base JSON has 3 :root lines prepended before body {}
        json_body = json_css[json_css.index("body {"):]
        norm_json = "\n".join(line.strip() for line in json_body.splitlines() if line.strip())
        self.assertEqual(norm_file, norm_json)


class TargetsAndSafetyTests(unittest.TestCase):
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
            self.assertEqual(tm["name"], "Dot Active")

            zed = json.loads(render_zed(pal))
            self.assertNotIn("players", zed)
            self.assertIn("players", zed["themes"][0]["style"])
            self.assertEqual(zed["themes"][0]["name"], "Dot Active")

            sub_scheme = json.loads(render_sublime_scheme(pal))
            self.assertEqual(sub_scheme["name"], "Dot Active")
            sub_prefs = json.loads(render_sublime_prefs())
            self.assertEqual(sub_prefs["color_scheme"], "Packages/Dot/dot-active.sublime-color-scheme")

            vsix = build_vscode_vsix(pal)
            with zipfile.ZipFile(io.BytesIO(vsix), "r") as zf:
                names = set(zf.namelist())
                self.assertEqual(
                    names,
                    {"[Content_Types].xml", "extension.vsixmanifest", "extension/package.json", "extension/themes/dot-active.json"},
                )
                pkg = json.loads(zf.read("extension/package.json"))
                self.assertTrue(pkg["contributes"]["themes"][0]["_watch"])
            # Deterministic bytes
            self.assertEqual(vsix, build_vscode_vsix(pal))

    def test_bat_and_delta_decoupled_and_unmanaged_config_protected(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo, ctx = _make_isolated_env(td)
            bat_cfg_dir = ctx.xdg_config_home / "bat"
            bat_cfg_file = bat_cfg_dir / "config"
            bat_cache_dir = ctx.home / ".cache" / "bat"
            bat_cfg_dir.mkdir(parents=True)
            bat_cache_dir.mkdir(parents=True)

            # Pre-seed unmanaged bat config -> must NOT be overwritten
            bat_cfg_file.write_text("--style=plain\n", encoding="utf-8")
            # Pre-seed stale managed delta.gitconfig -> must be removed when delta lacks dot-active
            ctx.delta_gitconfig_path.parent.mkdir(parents=True)
            ctx.delta_gitconfig_path.write_text(f"{BAT_MANAGED_HEADER}\n[delta]\n\tsyntax-theme = dot-active\n", encoding="utf-8")

            calls: list = []

            def fake_run(argv):
                calls.append(list(argv))
                cmd = argv[0]
                if cmd == "/fake/bat":
                    if argv[1:] == ["--config-dir"]:
                        return subprocess.CompletedProcess(argv, 0, str(bat_cfg_dir) + "\n", "")
                    if argv[1:] == ["--config-file"]:
                        return subprocess.CompletedProcess(argv, 0, str(bat_cfg_file) + "\n", "")
                    if argv[1:] == ["--cache-dir"]:
                        return subprocess.CompletedProcess(argv, 0, str(bat_cache_dir) + "\n", "")
                    if argv[1:] == ["--list-themes"]:
                        return subprocess.CompletedProcess(argv, 0, "Monokai Extended\ndot-active\n", "")
                    if argv[1:] == ["cache", "--build"]:
                        (bat_cache_dir / "themes.bin").write_bytes(b"cache")
                        return subprocess.CompletedProcess(argv, 0, "", "")
                if cmd == "/fake/delta" and argv[1:] == ["--list-syntax-themes"]:
                    # Simulate Ubuntu syntect mismatch: delta does NOT list dot-active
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

            # Now when delta DOES list dark\tdot-active, delta.gitconfig is created
            def fake_run_ok(argv):
                if argv[0] == "/fake/delta":
                    return subprocess.CompletedProcess(argv, 0, "dark\tDracula\ndark\tdot-active\n", "")
                return fake_run(argv)

            ctx.run_cmd = fake_run_ok
            res2 = apply_effective(ctx, eff, cat, apps=["bat"])[0]
            self.assertEqual(res2.status, "applied")
            self.assertTrue(ctx.delta_gitconfig_path.is_file())
            self.assertIn("syntax-theme = dot-active", ctx.delta_gitconfig_path.read_text(encoding="utf-8"))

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
                        (ext_dir / "themes" / "dot-active.json").write_bytes(zf.read("extension/themes/dot-active.json"))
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

            # Second switch updates themes/dot-active.json in place without reinstalling VSIX
            eff2 = resolve_effective(SelectionDoc(default="dracula"), SelectionDoc(), cat)
            r2 = apply_effective(ctx, eff2, cat, apps=["vscode"])[0]
            self.assertEqual(r2.status, "applied")
            self.assertEqual(install_calls["count"], 1)
            theme_data = json.loads((ext_dir / "themes" / "dot-active.json").read_text(encoding="utf-8"))
            self.assertEqual(theme_data["colors"]["editor.background"], cat.palettes["dracula"].ui["bg"])

    def test_ghostty_sigusr2_gated_on_version_1_2(self) -> None:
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

            # Older Ghostty 1.1.3 must NOT get SIGUSR2
            ctx.run_cmd = make_runner("1.1.3")
            eff1 = resolve_effective(SelectionDoc(default="monokai-pro"), SelectionDoc(), cat)
            r1 = apply_effective(ctx, eff1, cat, apps=["ghostty"])[0]
            self.assertEqual(r1.status, "applied")
            self.assertEqual(pkill_calls, [])
            self.assertTrue(any("Cmd+Shift+," in h for h in r1.hints))

            # Ghostty 1.2.0 receives exact -USR2 -x -U <uid> ghostty
            ctx.run_cmd = make_runner("1.2.0")
            eff2 = resolve_effective(SelectionDoc(default="dracula"), SelectionDoc(), cat)
            r2 = apply_effective(ctx, eff2, cat, apps=["ghostty"])[0]
            self.assertEqual(r2.status, "applied")
            self.assertEqual(pkill_calls, [["/fake/pkill", "-USR2", "-x", "-U", str(os.getuid()), "ghostty"]])

    def test_sublime_jsonc_status_and_safety_guards(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo, ctx = _make_isolated_env(td)
            # JSONC with comments & trailing commas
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
            self.assertTrue(any("overrides Packages/Dot" in w for w in warns))

            # Symlink refusal & repo-write guard
            sym = ctx.xdg_config_home / "dot" / "palette.sh"
            sym.parent.mkdir(parents=True, exist_ok=True)
            sym.symlink_to("/tmp/elsewhere")
            with self.assertRaises(ThemeIOError):
                safe_atomic_write(sym, b"data", repo_root=repo)

            # Parent symlink pointing inside repo refused
            sneaky_dir = ctx.home / "sneaky"
            sneaky_dir.symlink_to(repo / "themes")
            with self.assertRaises(ThemeIOError):
                safe_atomic_write(sneaky_dir / "evil.txt", b"x", repo_root=repo)

            # Symlinked lock file refused; second lock holder raises ThemeLockError
            bad_lock = ctx.xdg_state_home / "dot" / "bad.lock"
            bad_lock.parent.mkdir(parents=True, exist_ok=True)
            bad_lock.symlink_to("/tmp/other")
            with self.assertRaises(ThemeIOError):
                with FileLock(bad_lock, repo_root=repo):
                    pass

            with FileLock(ctx.lock_path, repo_root=repo):
                with self.assertRaises(ThemeLockError):
                    with FileLock(ctx.lock_path, repo_root=repo):
                        pass

    def test_shell_palette_script_passes_bash_n(self) -> None:
        bash = shutil.which("bash")
        if not bash:
            self.skipTest("bash unavailable")
        res = subprocess.run([bash, "-n", str(REPO_ROOT / "shell" / ".palette.sh")], capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, res.stderr)

    def test_cli_end_to_end_isolated_home(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo, ctx = _make_isolated_env(td)
            ctx.t3_userdata_dir.mkdir(parents=True)
            env = {
                **os.environ,
                "HOME": str(ctx.home),
                "XDG_CONFIG_HOME": str(ctx.xdg_config_home),
                "XDG_STATE_HOME": str(ctx.xdg_state_home),
                "T3CODE_HOME": str(ctx.t3code_home),
            }
            with mock.patch.dict(os.environ, env, clear=True):
                buf = io.StringIO()
                with mock.patch("sys.stdout", buf):
                    rc = theme_main(["list"], repo_root=str(repo))
                self.assertEqual(rc, 0)
                self.assertIn("monokai-pro", buf.getvalue())

                # Set locally & apply
                buf2 = io.StringIO()
                with mock.patch("sys.stdout", buf2):
                    rc = theme_main(["set", "dracula", "--app", "zed"], repo_root=str(repo))
                self.assertEqual(rc, 0)
                self.assertTrue(ctx.zed_theme_path.is_file())
                zed_doc = json.loads(ctx.zed_theme_path.read_text(encoding="utf-8"))
                self.assertEqual(zed_doc["themes"][0]["style"]["editor.background"], "#282A36")

                # Unset shared default rejected
                err = io.StringIO()
                with mock.patch("sys.stderr", err):
                    rc = theme_main(["unset", "--shared"], repo_root=str(repo))
                self.assertEqual(rc, 1)
                self.assertIn("cannot unset shared", err.getvalue())

                # t3-base default works and applies cleanly
                buf3 = io.StringIO()
                with mock.patch("sys.stdout", buf3):
                    rc = theme_main(["t3-base", "default"], repo_root=str(repo))
                self.assertEqual(rc, 0)
                self.assertTrue(ctx.t3_active_path.is_file())


class InteractivePickerTests(unittest.TestCase):
    def test_key_parser_csi_ss3_and_bare_esc(self) -> None:
        self.assertEqual(parse_key_bytes(b"\x1b"), "cancel")
        self.assertEqual(parse_key_bytes(b"\x1b[A"), "up")
        self.assertEqual(parse_key_bytes(b"\x1bOA"), "up")
        self.assertEqual(parse_key_bytes(b"k"), "up")
        self.assertEqual(parse_key_bytes(b"\x1b[B"), "down")
        self.assertEqual(parse_key_bytes(b"\x1bOB"), "down")
        self.assertEqual(parse_key_bytes(b"j"), "down")
        self.assertEqual(parse_key_bytes(b"\r"), "enter")
        self.assertEqual(parse_key_bytes(b"s"), "save_shared")
        self.assertEqual(parse_key_bytes(b"\x03"), "cancel")

    def test_osc_mode_gating_across_terminals(self) -> None:
        # Ghostty only emits OSC when ghostty is targeted
        self.assertEqual(detect_osc_mode({"TERM": "xterm-ghostty", "TERM_PROGRAM": "ghostty"}, ["ghostty"]), "ghostty")
        self.assertEqual(detect_osc_mode({"TERM": "xterm-ghostty", "TERM_PROGRAM": "ghostty"}, ["shell"]), "none")
        # Non-Ghostty terminal only emits OSC when shell is targeted
        self.assertEqual(detect_osc_mode({"TERM": "xterm-256color"}, ["shell"]), "shell")
        self.assertEqual(detect_osc_mode({"TERM": "xterm-256color"}, ["ghostty"]), "none")
        self.assertEqual(detect_osc_mode({"TERM": "xterm-256color"}, ["zed", "t3"]), "none")
        # Multiplexers & SSH always disable OSC
        self.assertEqual(detect_osc_mode({"TERM": "xterm-256color", "SSH_CONNECTION": "1 2 3 4"}, ["shell"]), "none")
        self.assertEqual(detect_osc_mode({"TERM": "xterm-256color", "TMUX": "/tmp/tmux"}, ["shell"]), "none")
        self.assertEqual(detect_osc_mode({"TERM": "screen-256color"}, ["shell"]), "none")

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
            shared = load_shared_config(shared_config_path(repo))
            local = SelectionDoc()

            # Pre-seed Zed with original bytes; Sublime & T3 do NOT exist yet
            ctx.zed_theme_path.parent.mkdir(parents=True)
            ctx.zed_theme_path.write_bytes(b"original-zed\n")

            tx = PreviewTransaction(ctx=ctx, scope_apps=("zed", "sublime", "t3"), live_apps=("zed", "sublime", "t3"))
            tx.capture_initial()
            tx.preview_candidate("dracula", shared=shared, local=local, catalog=cat, app_filter=None)

            self.assertTrue(ctx.sublime_scheme_path.is_file())
            self.assertTrue(ctx.sublime_prefs_path.is_file())
            self.assertTrue(ctx.t3_active_path.is_file())
            self.assertNotEqual(ctx.zed_theme_path.read_bytes(), b"original-zed\n")

            # Simulate an external edit to T3 mid-session -> rollback must preserve it and warn
            ctx.t3_active_path.write_bytes(b'{"external":"edit"}\n')
            warns = tx.rollback()
            self.assertEqual(ctx.zed_theme_path.read_bytes(), b"original-zed\n")
            self.assertFalse(ctx.sublime_scheme_path.exists())
            self.assertFalse(ctx.sublime_prefs_path.exists())
            self.assertEqual(ctx.t3_active_path.read_bytes(), b'{"external":"edit"}\n')
            self.assertTrue(any("external edit" in w for w in warns))

    def test_picker_esc_restores_shell_osc_and_files(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo, ctx = _make_isolated_env(td)
            cat = load_catalog(repo, ctx.xdg_config_home)
            # Trigger debounce (None) after moving down, then cancel (Esc)
            keys = iter(["down", None, "cancel"])
            out = io.StringIO()
            with mock.patch("theme.picker.time.monotonic", side_effect=[0.0, 0.0, 1.0, 1.0, 2.0]):
                rc = run_picker(
                    ctx,
                    stdout=out,
                    env={"TERM": "xterm-256color"},
                    read_key_fn=lambda _fd, _to: next(keys, "cancel"),
                )
            self.assertEqual(rc, 0)
            # Live-previewed Zed/Sublime files removed on cancel
            self.assertFalse(ctx.zed_theme_path.exists())
            self.assertFalse(ctx.sublime_scheme_path.exists())
            # Outside Ghostty, shell OSC was restored to pre-pick monokai-pro (NOT OSC 104)
            output = out.getvalue()
            self.assertNotIn("\x1b]104\x07", output)
            self.assertIn(build_osc_palette_seq(cat.palettes["monokai-pro"], "shell"), output)

    def test_picker_private_shared_blocked_inline_and_rapid_enter_commits_cursor(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo, ctx = _make_isolated_env(td)
            _write_fake_palette(ctx.xdg_config_home / "dot" / "palettes", "zz-private")
            # Ordered IDs: blume(0), catppuccin(1), dracula(2), monokai-pro(3), monokai-pro-spectrum(4), zz-private(5)
            # Start at monokai-pro(3), press 'end' -> zz-private(5), press 'save_shared' (inline error!), then 'enter' (local commit!)
            keys = iter(["end", "save_shared", "enter"])
            out = io.StringIO()
            with mock.patch("sys.stdout", io.StringIO()):
                rc = run_picker(
                    ctx,
                    stdout=out,
                    env={"TERM": "xterm-256color"},
                    read_key_fn=lambda _fd, _to: next(keys, "cancel"),
                )
            self.assertEqual(rc, 0)
            self.assertIn("private palette and cannot be saved to shared", out.getvalue())
            # Shared config untouched; local theme.toml saved zz-private; commit-only ghostty & shell written!
            self.assertEqual(load_shared_config(shared_config_path(repo)).default, "monokai-pro")
            local_doc, _ = load_local_config(local_config_path(ctx.xdg_config_home))
            self.assertEqual(local_doc.default, "zz-private")
            self.assertTrue(ctx.ghostty_theme_path.is_file())
            self.assertTrue(ctx.shell_palette_path.is_file())

    def test_picker_ghostty_esc_resets_osc_and_masked_save_warns(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo, ctx = _make_isolated_env(td)
            # Pre-seed local.apps.zed = dracula
            save_local_config(ctx.xdg_config_home, repo, SelectionDoc(apps=(("zed", "dracula"),)))

            # Inside Ghostty: preview triggers OSC 4+10+11+12; Esc sends 104+110+111+112
            keys_cancel = iter(["down", None, "cancel"])
            out_cancel = io.StringIO()
            with mock.patch("theme.picker.time.monotonic", side_effect=[0.0, 0.0, 1.0, 1.0, 2.0]):
                rc = run_picker(
                    ctx,
                    stdout=out_cancel,
                    env={"TERM": "xterm-ghostty", "TERM_PROGRAM": "ghostty"},
                    read_key_fn=lambda _fd, _to: next(keys_cancel, "cancel"),
                )
            self.assertEqual(rc, 0)
            self.assertIn("\x1b]104\x07\x1b]110\x07\x1b]111\x07\x1b]112\x07", out_cancel.getvalue())

            # Saving local default to blume warns that local.apps.zed still masks default, and Zed renders dracula
            keys_save = iter(["home", "enter"])
            err = io.StringIO()
            with mock.patch("sys.stderr", err), mock.patch("sys.stdout", io.StringIO()):
                rc2 = run_picker(
                    ctx,
                    stdout=io.StringIO(),
                    env={"TERM": "xterm-256color"},
                    read_key_fn=lambda _fd, _to: next(keys_save, "cancel"),
                )
            self.assertEqual(rc2, 0)
            self.assertIn("zed=dracula", err.getvalue())
            zed_doc = json.loads(ctx.zed_theme_path.read_text(encoding="utf-8"))
            self.assertEqual(zed_doc["themes"][0]["style"]["editor.background"], "#282A36")

    def test_picker_frame_fills_terminal_dimensions_without_overflow(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo, ctx = _make_isolated_env(td)
            cat = load_catalog(repo, ctx.xdg_config_home)
            ordered = cat.ordered_ids()
            for cols, rows in ((140, 40), (100, 30), (70, 20)):
                frame = render_picker_frame(
                    ordered_ids=ordered,
                    catalog=cat,
                    cursor=0,
                    active_id="monokai-pro",
                    app_filter=None,
                    live_enabled=True,
                    live_apps=("zed", "sublime", "t3"),
                    masked_apps={"zed": "dracula"},
                    size=(cols, rows),
                )
                self.assertTrue(frame.startswith("\x1b[H"))
                lines = frame[len("\x1b[H") :].split("\n")
                self.assertEqual(len(lines), rows, f"row count mismatch at {cols}x{rows}")
                for idx, line in enumerate(lines):
                    self.assertEqual(
                        _vis_len(line),
                        cols,
                        f"visible width mismatch on row {idx} at {cols}x{rows}",
                    )
                if cols >= 92:
                    self.assertIn("train.py", frame)
                    self.assertIn("git diff (delta)", frame)
                if rows >= 34:
                    self.assertIn("terminal & config", frame)

    def test_picker_interactive_target_toggling_and_subset_commit(self) -> None:
        self.assertEqual(parse_key_bytes(b"1"), "toggle:0")
        self.assertEqual(parse_key_bytes(b"7"), "toggle:6")
        self.assertEqual(parse_key_bytes(b"a"), "toggle_all")

        with tempfile.TemporaryDirectory() as td:
            repo, ctx = _make_isolated_env(td)
            ctx.t3_userdata_dir.mkdir(parents=True)
            # Start with all 7 selected; press 'a' (clears all 7), 'enter' (inline error!),
            # then 'toggle:3' (zed) + 'toggle:6' (t3), move to 'home' (blume), debounce (None),
            # uncheck 'toggle:6' (t3 immediately rolls back!), then 'enter' (saves ONLY [apps].zed = blume!)
            keys = iter(["toggle_all", "enter", "toggle:3", "toggle:6", "home", None, "toggle:6", "enter"])
            out = io.StringIO()
            with mock.patch("theme.picker.time.monotonic", side_effect=[0.0, 0.0, 0.0, 0.0, 0.0, 1.0, 1.0, 2.0, 2.0, 3.0]):
                with mock.patch("sys.stdout", io.StringIO()):
                    rc = run_picker(
                        ctx,
                        stdout=out,
                        env={"TERM": "xterm-256color"},
                        read_key_fn=lambda _fd, _to: next(keys, "cancel"),
                    )
            self.assertEqual(rc, 0)
            self.assertIn("select at least one target first", out.getvalue())
            # T3 was live-previewed then unchecked -> rolled back (did not exist before, so unlinked!)
            self.assertFalse(ctx.t3_active_path.exists())
            # Ghostty & shell were never checked -> untouched
            self.assertFalse(ctx.ghostty_theme_path.exists())
            self.assertFalse(ctx.shell_palette_path.exists())
            # Only [apps].zed saved locally; local default stays None!
            local_doc, _ = load_local_config(local_config_path(ctx.xdg_config_home))
            self.assertIsNone(local_doc.default)
            self.assertEqual(local_doc.apps_dict(), {"zed": "blume"})
            self.assertTrue(ctx.zed_theme_path.is_file())

    def test_help_overlay_typo_suggestions_and_multi_app_cli(self) -> None:
        self.assertEqual(parse_key_bytes(b"?"), "help")
        with tempfile.TemporaryDirectory() as td:
            repo, ctx = _make_isolated_env(td)
            cat = load_catalog(repo, ctx.xdg_config_home)
            ordered = cat.ordered_ids()

            # Help overlay renders cleanly inside exact terminal dimensions
            help_frame = render_picker_frame(
                ordered_ids=ordered,
                catalog=cat,
                cursor=0,
                active_id="monokai-pro",
                live_enabled=True,
                live_apps=("zed", "sublime", "t3"),
                masked_apps={},
                show_help=True,
                size=(120, 36),
            )
            lines = help_frame[len("\x1b[H") :].split("\n")
            self.assertEqual(len(lines), 36)
            for idx, ln in enumerate(lines):
                self.assertEqual(_vis_len(ln), 120, f"help row {idx} width mismatch")
            self.assertIn("Quick Guide & Legend", help_frame)
            self.assertIn("pinned", help_frame)

            # Pressing ? opens help, next key closes it without exiting
            keys = iter(["help", "noop", "cancel"])
            out = io.StringIO()
            rc = run_picker(ctx, stdout=out, env={"TERM": "xterm-256color"}, read_key_fn=lambda _fd, _to: next(keys, "cancel"))
            self.assertEqual(rc, 0)
            self.assertIn("Quick Guide & Legend", out.getvalue())

            # CLI typo suggestion & comma-separated --app
            env = {
                **os.environ,
                "HOME": str(ctx.home),
                "XDG_CONFIG_HOME": str(ctx.xdg_config_home),
                "XDG_STATE_HOME": str(ctx.xdg_state_home),
                "T3CODE_HOME": str(ctx.t3code_home),
                "NO_COLOR": "1",
            }
            with mock.patch.dict(os.environ, env, clear=True):
                err = io.StringIO()
                with mock.patch("sys.stderr", err):
                    rc_bad = theme_main(["set", "dracual"], repo_root=str(repo))
                self.assertEqual(rc_bad, 1)
                self.assertIn("did you mean: dracula", err.getvalue())

                buf = io.StringIO()
                with mock.patch("sys.stdout", buf):
                    rc_multi = theme_main(["set", "classic", "--app", "ghostty,shell"], repo_root=str(repo))
                self.assertEqual(rc_multi, 0)
                local_doc, _ = load_local_config(local_config_path(ctx.xdg_config_home))
                self.assertEqual(local_doc.apps_dict(), {"ghostty": "classic", "shell": "classic"})

    def test_picker_double_press_number_unpins_only_that_app(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo, ctx = _make_isolated_env(td)
            # Pre-seed TWO local pins: shell=classic and zed=dracula
            save_local_config(ctx.xdg_config_home, repo, SelectionDoc(apps=(("shell", "classic"), ("zed", "dracula"))))

            # Single press of 4 (zed) arms unpin; moving away / canceling leaves BOTH pins intact
            keys_one = iter(["toggle:3", "cancel"])
            out_one = io.StringIO()
            rc_one = run_picker(ctx, stdout=out_one, env={"TERM": "xterm-256color"}, read_key_fn=lambda _fd, _to: next(keys_one, "cancel"))
            self.assertEqual(rc_one, 0)
            self.assertIn("zed is pinned to 'dracula'", out_one.getvalue())
            self.assertIn("press 4 again to unpin", out_one.getvalue())
            local_after_one, _ = load_local_config(local_config_path(ctx.xdg_config_home))
            self.assertEqual(local_after_one.apps_dict(), {"shell": "classic", "zed": "dracula"})

            # Pressing 4 TWICE unpins ONLY zed (shell stays pinned to classic!), then home (blume) + Enter
            keys_two = iter(["toggle:3", "toggle:3", "home", "enter"])
            with mock.patch("sys.stdout", io.StringIO()):
                rc_two = run_picker(ctx, stdout=io.StringIO(), env={"TERM": "xterm-256color"}, read_key_fn=lambda _fd, _to: next(keys_two, "cancel"))
            self.assertEqual(rc_two, 0)
            local_after_two, _ = load_local_config(local_config_path(ctx.xdg_config_home))
            self.assertEqual(local_after_two.default, "blume")
            # zed unpinned; shell STILL pinned to classic!
            self.assertEqual(local_after_two.apps_dict(), {"shell": "classic"})
            zed_doc = json.loads(ctx.zed_theme_path.read_text(encoding="utf-8"))
            self.assertEqual(zed_doc["themes"][0]["style"]["editor.background"], "#1F2023")

            # Regression: unchecking 7 (t3) while 2 (shell) is pinned must keep shell pinned ([◆]) and untouched on save!
            keys_toggle_other = iter(["toggle:6", "end", "enter"])
            out_other = io.StringIO()
            with mock.patch("theme.picker.shutil.get_terminal_size", return_value=os.terminal_size((120, 36))):
                with mock.patch("sys.stdout", io.StringIO()):
                    rc_other = run_picker(
                        ctx,
                        stdout=out_other,
                        env={"TERM": "xterm-256color"},
                        read_key_fn=lambda _fd, _to: next(keys_toggle_other, "cancel"),
                    )
            self.assertEqual(rc_other, 0)
            # After pressing 7 (t3), frame still displays shell as [◆] pinned!
            frames = out_other.getvalue().split("\x1b[H")
            self.assertTrue(any("[◆]" in f and "[ ] " in f for f in frames))
            local_after_other, _ = load_local_config(local_config_path(ctx.xdg_config_home))
            self.assertEqual(local_after_other.apps_dict().get("shell"), "classic")
            self.assertNotIn("t3", local_after_other.apps_dict())


if __name__ == "__main__":
    unittest.main()
