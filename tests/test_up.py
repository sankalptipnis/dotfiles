"""Unit tests for `bin/up` (`lib/up/`)."""

from __future__ import annotations

import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "lib"))

from up.cli import main, normalize_argv, render_override_config
from up.probes import (
    ERROR,
    OUTDATED,
    UNCHECKED,
    UP_TO_DATE,
    check_mas_spotlight_health,
    parse_apt_upgradable,
    parse_brew_outdated_json,
    parse_flatpak_updates,
    parse_mas_outdated,
    parse_npm_outdated_json,
    parse_softwareupdate_list,
    probe_step,
)
from up.registry import (
    STEP_MAP,
    UpError,
    build_topgrade_argv,
    groups_for_os,
    resolve_steps,
)


def _all_avail(_name: str) -> str:
    return "/usr/bin/fake"


class UpRegistryTests(unittest.TestCase):
    def test_resolve_steps_groups_excludes_and_os_guard(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            active, skipped = resolve_steps(
                ["all"],
                current_os="macos",
                excludes=["tlmgr", "os"],
                home=home,
                which_fn=_all_avail,
            )
            names = [s.name for s in active]
            skipped_map = {s.name: r for s, r in skipped}
            self.assertIn("brew", names)
            self.assertIn("mas", names)
            self.assertNotIn("tlmgr", names)
            self.assertNotIn("os", names)
            self.assertNotIn("apt", names)
            # Empty yazi, gh, and Brew-managed macOS uv auto-skip with clear reasons
            self.assertIn("yazi", skipped_map)
            self.assertIn("gh", skipped_map)
            self.assertIn("uv", skipped_map)

            # Once packages/tools are installed, they activate automatically
            (home / ".config" / "yazi").mkdir(parents=True)
            (home / ".config" / "yazi" / "package.toml").write_text("[[plugin.deps]]\nuse = 'demo'\n", encoding="utf-8")
            (home / ".local" / "share" / "gh" / "extensions" / "gh-dash").mkdir(parents=True)
            (home / ".local" / "share" / "uv" / "tools" / "ruff").mkdir(parents=True)
            active_populated, skipped_populated = resolve_steps(
                ["yazi", "gh", "uv"],
                current_os="macos",
                home=home,
                which_fn=_all_avail,
            )
            self.assertEqual([s.name for s in active_populated], ["uv", "gh", "yazi"])
            self.assertEqual(skipped_populated, [])

            # On macOS, uv argv skips redundant `uv self update` and runs only `uv tools`
            uv_mac_argv = build_topgrade_argv([STEP_MAP["uv"]], current_os="macos")
            self.assertNotIn("uv", uv_mac_argv[uv_mac_argv.index("--only") + 1 : uv_mac_argv.index("--custom-commands")])
            self.assertIn("uv tools", uv_mac_argv)

            # Missing tool is split into skipped with `<bin> not found`
            active2, skipped2 = resolve_steps(
                ["brew", "mas"],
                current_os="macos",
                home=home,
                which_fn=lambda b: "/opt/homebrew/bin/brew" if b == "brew" else None,
            )
            self.assertEqual([s.name for s in active2], ["brew"])
            self.assertEqual([(s.name, r) for s, r in skipped2], [("mas", "mas not found")])

        # Cross-OS mismatch and unknown targets raise UpError
        with self.assertRaises(UpError):
            resolve_steps(["apt"], current_os="macos", which_fn=_all_avail)
        with self.assertRaises(UpError):
            resolve_steps(["brew"], current_os="linux", which_fn=_all_avail)
        with self.assertRaises(UpError):
            resolve_steps(["doesnotexist"], current_os="macos", which_fn=_all_avail)

    def test_linux_groups_and_topgrade_argv(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            active, _ = resolve_steps(["quick"], current_os="linux", home=home, which_fn=_all_avail)
            names = [s.name for s in active]
            self.assertIn("flatpak", names)
            self.assertIn("bins", names)
            self.assertIn("uv", names)  # On Linux, standalone `uv self update` stays active even with 0 uv tools
            self.assertIn("opencode", names)
            self.assertNotIn("apt", names)
            self.assertNotIn("firmware", names)

            argv = build_topgrade_argv(
                active,
                current_os="linux",
                topgrade_bin="/usr/bin/topgrade",
                config_path="/tmp/up.toml",
                interactive=False,
                dry_run=True,
                cleanup=True,
            )
            self.assertIn("--dry-run", argv)
            self.assertIn("--yes", argv)
            self.assertIn("--no-ask-retry", argv)
            self.assertIn("--only", argv)
            self.assertIn("uv", argv)
            self.assertIn("custom_commands", argv)
            self.assertIn("--custom-commands", argv)
            self.assertIn("Linux standalone binaries", argv)
            self.assertIn("uv tools", argv)

            argv_i = build_topgrade_argv([STEP_MAP["brew"]], current_os="macos", interactive=True, cleanup=False)
            self.assertNotIn("--yes", argv_i)
            self.assertNotIn("--no-ask-retry", argv_i)
            self.assertNotIn("--cleanup", argv_i)

    def test_all_groups_reference_valid_os_steps(self) -> None:
        for os_name in ("macos", "linux"):
            for members in groups_for_os(os_name).values():
                for m in members:
                    self.assertIn(m, STEP_MAP)
                    self.assertIn(STEP_MAP[m].os, ("both", os_name))


class UpProbeParserTests(unittest.TestCase):
    def test_parsers(self) -> None:
        brew_raw = json.dumps(
            {
                "formulae": [{"name": "ripgrep", "installed_versions": ["14.1.0"], "current_version": "14.1.1"}],
                "casks": [{"name": "ghostty", "installed_versions": ["1.4.0"], "current_version": "1.4.1"}],
            }
        )
        f_items = parse_brew_outdated_json(brew_raw, kind="formulae")
        self.assertEqual(len(f_items), 1)
        self.assertEqual(f_items[0].item, "ripgrep")
        self.assertEqual(f_items[0].detail, "14.1.0 -> 14.1.1")

        c_items = parse_brew_outdated_json(brew_raw, kind="casks")
        self.assertEqual(c_items[0].step, "cask")
        self.assertEqual(c_items[0].item, "ghostty")

        mas_items = parse_mas_outdated("1470584107 Dato (5.8.3 -> 5.8.4)\n")
        self.assertEqual(len(mas_items), 1)
        self.assertEqual(mas_items[0].item, "Dato (1470584107)")
        self.assertEqual(mas_items[0].detail, "5.8.3 -> 5.8.4")

        apt_items = parse_apt_upgradable(
            "Listing...\ncurl/resolute-updates 8.12.1-1 amd64 [upgradable from: 8.12.0-1]\n"
        )
        self.assertEqual(len(apt_items), 1)
        self.assertEqual(apt_items[0].item, "curl")
        self.assertEqual(apt_items[0].detail, "8.12.0-1 -> 8.12.1-1")

        fp_items = parse_flatpak_updates("org.mozilla.firefox\t134.0\n")
        self.assertEqual(len(fp_items), 1)
        self.assertEqual(fp_items[0].item, "org.mozilla.firefox")

        npm_items = parse_npm_outdated_json(json.dumps({"typescript": {"current": "5.7.0", "latest": "5.8.0"}}))
        self.assertEqual(len(npm_items), 1)
        self.assertEqual(npm_items[0].detail, "5.7.0 -> 5.8.0")

        su_items = parse_softwareupdate_list("Software Update found:\n* Label: macOS 27.3.1-27D1\n")
        self.assertEqual(len(su_items), 1)
        self.assertEqual(su_items[0].item, "macOS 27.3.1-27D1")

    def test_slow_probe_and_mas_spotlight_health(self) -> None:
        res = probe_step(STEP_MAP["os"], include_slow=False)
        self.assertEqual(res[0].status, UNCHECKED)

        with tempfile.TemporaryDirectory() as td:
            apps = Path(td)
            (apps / "Dato.app" / "Contents" / "_MASReceipt").mkdir(parents=True)
            empty_proc = subprocess.CompletedProcess(["mas", "list"], 0, stdout="", stderr="")
            with mock.patch("up.probes._run_probe", return_value=empty_proc):
                warn = check_mas_spotlight_health(apps)
            self.assertIsNotNone(warn)
            self.assertIn("mdutil", warn or "")

            ok_proc = subprocess.CompletedProcess(["mas", "list"], 0, stdout="1470584107  Dato  (5.8.4)\n", stderr="")
            with mock.patch("up.probes._run_probe", return_value=ok_proc):
                self.assertIsNone(check_mas_spotlight_health(apps))


class UpCLITests(unittest.TestCase):
    def test_bare_up_prints_help_and_normalize_argv(self) -> None:
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = main([], repo_root=str(REPO_ROOT))
        self.assertEqual(rc, 0)
        out = buf.getvalue()
        self.assertIn("up <targets...> [flags]", out)
        self.assertIn("Targets (", out)
        self.assertNotIn("Groups (", out)
        self.assertNotIn("Steps (", out)
        self.assertNotIn("{list,diff,run,pick}", out)

        self.assertEqual(normalize_argv([]), ["--help"])
        self.assertEqual(normalize_argv(["list"]), ["list"])
        self.assertEqual(normalize_argv(["diff", "all"]), ["diff", "all"])
        self.assertEqual(normalize_argv(["quick"]), ["run", "quick"])
        self.assertEqual(normalize_argv(["-x", "tlmgr", "all"]), ["run", "-x", "tlmgr", "all"])
        self.assertEqual(normalize_argv(["-i"]), ["pick", "-i"])
        self.assertEqual(normalize_argv(["-i", "brew"]), ["run", "-i", "brew"])

    def test_render_override_config(self) -> None:
        base = "[misc]\nrun_in_tmux = false\nassume_yes = true\ncleanup = true\nask_retry = false\n\n[brew]\nautoremove = true\n"
        inter = render_override_config(base, interactive=True, cleanup=False)
        self.assertIn("assume_yes = false", inter)
        self.assertIn("ask_retry = true", inter)
        self.assertIn("cleanup = false", inter)
        self.assertIn("autoremove = true", inter)

    def test_diff_exit_codes(self) -> None:
        from up.probes import ProbeItem

        p_os = mock.patch("up.cli.detect_os", return_value="macos")
        p_which = mock.patch("up.registry.shutil.which", return_value="/opt/homebrew/bin/brew")

        with p_os, p_which, mock.patch(
            "up.cli.probe_steps_parallel",
            return_value={"brew": [ProbeItem("brew", "all formulae up to date", UP_TO_DATE)]},
        ):
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc0 = main(["diff", "brew"], repo_root=str(REPO_ROOT))
        self.assertEqual(rc0, 0)

        with p_os, p_which, mock.patch(
            "up.cli.probe_steps_parallel",
            return_value={"brew": [ProbeItem("brew", "ripgrep", OUTDATED, "14.1.0 -> 14.1.1")]},
        ):
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc1 = main(["diff", "brew"], repo_root=str(REPO_ROOT))
        self.assertEqual(rc1, 1)
        self.assertIn("ripgrep", buf.getvalue())

        with p_os, p_which, mock.patch(
            "up.cli.probe_steps_parallel",
            return_value={"brew": [ProbeItem("brew", "brew", ERROR, "failed")]},
        ):
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc2 = main(["diff", "brew"], repo_root=str(REPO_ROOT))
        self.assertEqual(rc2, 2)


if __name__ == "__main__":
    unittest.main()
