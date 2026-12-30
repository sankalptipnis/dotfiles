"""Stdlib unittest suite for ./dot (runs under Python 3.9 and Homebrew Python 3.13+)."""

from __future__ import annotations

import base64
import errno
import hashlib
import io
import json
import os
import stat
import subprocess
import sys
import tarfile
import tempfile
import unittest
import urllib.request
import zipfile
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
LIB_DIR = REPO_ROOT / "lib"
if str(LIB_DIR) not in sys.path:
    sys.path.insert(0, str(LIB_DIR))

from dot.cleanup import (
    collect_cleanup_state_entries,
    plan_brew_cleanup,
    plan_vscode_cleanup,
)
from dot.cli import _cmd_apply, _cmd_cleanup, build_handlers
from dot.config import (
    VALID_MODULE_KINDS,
    ConfigError,
    Context,
    LinkSpec,
    Manifest,
    ModuleSpec,
    _parse_octal_mode,
    load_manifest,
    load_toml,
)
from dot.engine import (
    CONFLICT,
    DEFERRED,
    DRIFTED,
    MISSING,
    SKIPPED,
    SYNCED,
    UNTRACKED,
    Change,
    FileLock,
    ModuleHandler,
    ModuleResult,
    execute_apply,
    plan_sudo_need,
    resolve_targets,
    sudo_write_bytes,
)
from dot.files import (
    LinksHandler,
    _restore_backup,
    backup_destination,
    execute_unlink,
    plan_unlink,
)
from dot.linux import (
    LinuxAptHandler,
    LinuxDesktopHandler,
    LinuxReposHandler,
    dearmor_pgp_key,
    format_deb822_sources,
)
from dot.macos import (
    DefaultsHandler,
    DockHandler,
    DutiHandler,
    SystemHandler,
    _defaults_write_args,
    _export_domain_plist,
    defaults_equal,
    has_active_pam_tid,
    normalize_dock_path,
    parse_dutifile,
    parse_firewall_global_state,
    parse_firewall_stealth_mode,
    render_sudo_local,
)
from dot.packages import (
    BrewHandler,
    MasHandler,
    VscodeExtHandler,
    parse_brew_cleanup_preview,
    parse_brewfile,
    parse_codefile,
    parse_masfile,
    short_brew_name,
)
from dot.releases import (
    LinuxBinsHandler,
    _extract_binaries_from_bytes,
    _HttpsOnlyRedirectHandler,
    _swap_staged_directory,
    http_get_bytes,
    install_github_binary_entry,
    install_nerd_font,
    safe_extract_tar,
    update_all_linux_binaries,
    verify_sha256_bytes,
)
from dot.shell import LoginShellHandler


class _IsolatedEnvTestCase(unittest.TestCase):
    """Base test case isolating XDG_STATE_HOME so temp-home tests never touch real user state."""

    def setUp(self) -> None:
        super().setUp()
        self._env_patch = mock.patch.dict(os.environ, {}, clear=False)
        self._env_patch.start()
        os.environ.pop("XDG_STATE_HOME", None)

    def tearDown(self) -> None:
        self._env_patch.stop()
        super().tearDown()


# ─── Manifest & DAG ──────────────────────────────────────────────────────────


class ManifestAndDAGTests(_IsolatedEnvTestCase):
    def test_handler_registry_matches_valid_module_kinds(self) -> None:
        self.assertEqual(set(build_handlers().keys()), set(VALID_MODULE_KINDS))

    def test_real_manifest_loads_for_both_oses(self) -> None:
        m_mac = load_manifest(REPO_ROOT, "macos")
        m_lin = load_manifest(REPO_ROOT, "linux")
        self.assertIn("shell", m_mac.modules)
        self.assertIn("brew", m_mac.modules)
        self.assertIn("linux-apt", m_lin.modules)
        self.assertEqual(len(m_mac.modules["shell"].links), 4)
        self.assertEqual(len(m_lin.modules["shell"].links), 3)
        self.assertEqual(len(m_mac.modules["t3"].links), 4)
        self.assertEqual(len(m_lin.modules["t3"].links), 4)

    def test_dag_ordering_macos(self) -> None:
        m = load_manifest(REPO_ROOT, "macos")
        order, doms = resolve_targets(m, ["all"], "macos")
        self.assertEqual(doms, set())
        self.assertLess(order.index("shell"), order.index("brew"))
        self.assertLess(order.index("brew"), order.index("mas"))
        self.assertLess(order.index("brew"), order.index("system"))
        self.assertLess(order.index("brew"), order.index("dock"))
        self.assertLess(order.index("defaults"), order.index("dock"))
        self.assertLess(order.index("mas"), order.index("dock"))
        # Opt-in module `duti` is omitted from default `all` / `macos`, but selectable explicitly
        self.assertNotIn("duti", order)
        duti_order, _ = resolve_targets(m, ["brew", "duti"], "macos")
        self.assertLess(duti_order.index("brew"), duti_order.index("duti"))

    def test_dag_ordering_linux(self) -> None:
        m = load_manifest(REPO_ROOT, "linux")
        order, _ = resolve_targets(m, ["linux-packages", "vscode-ext"], "linux")
        self.assertLess(order.index("linux-repos"), order.index("linux-apt"))
        self.assertLess(order.index("linux-apt"), order.index("linux-bins"))
        self.assertLess(order.index("linux-apt"), order.index("linux-desktop"))
        self.assertLess(order.index("linux-apt"), order.index("vscode-ext"))

    def test_defaults_domain_subtargets_and_validation(self) -> None:
        m_mac = load_manifest(REPO_ROOT, "macos")
        order, doms = resolve_targets(m_mac, ["defaults.com.apple.dock", "defaults.com.apple.finder"], "macos")
        self.assertEqual(order, ["defaults"])
        self.assertEqual(doms, {"com.apple.dock", "com.apple.finder"})

        m_lin = load_manifest(REPO_ROOT, "linux")
        with self.assertRaises(ConfigError):
            resolve_targets(m_lin, ["defaults.com.apple.dock"], "linux")

        ctx = Context(repo_root=REPO_ROOT, current_os="macos", arch="arm64", home=REPO_ROOT)
        ctx.defaults_domain_filters = {"com.apple.dokc"}
        with self.assertRaises(ConfigError):
            DefaultsHandler().probe(ctx, m_mac.modules["defaults"])

    def test_octal_mode_rejects_non_octal_digits(self) -> None:
        self.assertEqual(_parse_octal_mode("0700", "test"), 0o700)
        with self.assertRaises(ConfigError):
            _parse_octal_mode("0999", "test")

    def test_wrong_os_module_and_empty_cross_os_group_rejected(self) -> None:
        m_lin = load_manifest(REPO_ROOT, "linux")
        with self.assertRaises(ConfigError):
            resolve_targets(m_lin, ["brew"], "linux")
        with self.assertRaises(ConfigError):
            resolve_targets(m_lin, ["macos"], "linux")

        m_mac = load_manifest(REPO_ROOT, "macos")
        with self.assertRaises(ConfigError):
            resolve_targets(m_mac, ["linux-packages"], "macos")

    def test_manifest_rejects_unknown_keys_and_non_list_depends(self) -> None:
        bad_cases = [
            '[modules.a]\nkind = "links"\naftr = ["b"]\n',
            '[modules.a]\nkind = "links"\nlinks = [{ src = "x", dst = "~/x", dirmode = "0700" }]\n',
            '[modules.a]\nkind = "links"\ndepends = "brew"\n',
            '[modules.a]\nkind = "links"\nafter = 123\n',
            'bogus_top = 1\n[modules.a]\nkind = "links"\n',
        ]
        for toml_text in bad_cases:
            with tempfile.TemporaryDirectory() as td:
                repo = Path(td)
                (repo / "manifest.toml").write_text(toml_text, encoding="utf-8")
                with self.assertRaises(ConfigError, msg=toml_text):
                    load_manifest(repo, "macos")


# ─── Symlinks, Backups & TOCTOU ──────────────────────────────────────────────


class SymlinkAndBackupTests(_IsolatedEnvTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.repo = self.root / "repo"
        self.home = self.root / "home"
        self.repo.mkdir()
        self.home.mkdir()
        (self.repo / "foo.conf").write_text("desired = true\n", encoding="utf-8")
        (self.repo / "bar.conf").write_text("bar = 1\n", encoding="utf-8")
        (self.repo / "mydir").mkdir()
        (self.repo / "mydir" / "a.txt").write_text("hi\n", encoding="utf-8")

    def tearDown(self) -> None:
        self.tmp.cleanup()
        super().tearDown()

    def _ctx(self, patch: bool = False) -> Context:
        return Context(repo_root=self.repo, current_os="macos", arch="arm64", home=self.home, patch=patch)

    def _single_spec(self, *, dir_mode=None) -> ModuleSpec:
        return ModuleSpec(
            name="demo",
            os="both",
            kind="links",
            description="demo",
            links=(LinkSpec(src="foo.conf", dst="~/.config/foo.conf", dir_mode=dir_mode),),
        )

    def test_file_dir_external_link_lifecycle_and_dir_mode(self) -> None:
        spec = ModuleSpec(
            name="demo",
            os="both",
            kind="links",
            description="demo",
            links=(
                LinkSpec(src="foo.conf", dst="~/.config/foo.conf", dir_mode=0o700),
                LinkSpec(src="mydir", dst="~/.mydir", mode="dir"),
                LinkSpec(src="~/does/not/exist/agent.sock", dst="~/.1password/agent.sock", mode="external", dir_mode=0o700),
            ),
        )
        ctx = self._ctx()
        h = LinksHandler()

        plan = h.probe(ctx, spec)
        self.assertTrue(all(c.status == MISSING for c in plan))
        res = h.apply(ctx, spec, plan)
        self.assertTrue(res.ok)
        self.assertEqual(res.applied, 3)

        plan2 = h.probe(ctx, spec)
        self.assertTrue(all(c.status == SYNCED for c in plan2), plan2)
        self.assertEqual(os.stat(str(self.home / ".1password")).st_mode & 0o777, 0o700)

    def test_missing_refuses_newly_appeared_file_or_symlink(self) -> None:
        spec = self._single_spec()
        ctx = self._ctx()
        h = LinksHandler()
        dst = self.home / ".config" / "foo.conf"

        # Case 1: planned MISSING, real file appears before apply -> must fail safely without backing up
        plan_file = h.probe(ctx, spec)
        self.assertEqual(plan_file[0].status, MISSING)
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text("appeared-after-plan\n", encoding="utf-8")
        res_file = h.apply(ctx, spec, plan_file)
        self.assertFalse(res_file.ok)
        self.assertEqual(dst.read_text(encoding="utf-8"), "appeared-after-plan\n")
        self.assertFalse((ctx.state_dir / "backups").exists())

        # Case 2: planned MISSING, symlink appears before apply -> must fail safely without replacing
        os.unlink(str(dst))
        plan_sym = h.probe(ctx, spec)
        os.symlink(str(self.repo / "bar.conf"), str(dst))
        res_sym = h.apply(ctx, spec, plan_sym)
        self.assertFalse(res_sym.ok)
        self.assertEqual(os.readlink(str(dst)), str(self.repo / "bar.conf"))

    def test_drifted_atomic_swap_and_toctou_refusal(self) -> None:
        spec = self._single_spec()
        ctx = self._ctx()
        h = LinksHandler()
        dst = self.home / ".config" / "foo.conf"
        dst.parent.mkdir(parents=True)
        os.symlink(str(self.repo / "bar.conf"), str(dst))

        plan = h.probe(ctx, spec)
        self.assertEqual(plan[0].status, DRIFTED)
        res = h.apply(ctx, spec, plan)
        self.assertTrue(res.ok)
        self.assertEqual(os.readlink(str(dst)), str((self.repo / "foo.conf").resolve()))

        # Replace DRIFTED symlink with real file after probe -> apply must refuse
        os.unlink(str(dst))
        os.symlink(str(self.repo / "bar.conf"), str(dst))
        drifted_plan = h.probe(ctx, spec)
        os.unlink(str(dst))
        dst.write_text("user-saved-file\n", encoding="utf-8")
        res_toctou = h.apply(ctx, spec, drifted_plan)
        self.assertFalse(res_toctou.ok)
        self.assertEqual(dst.read_text(encoding="utf-8"), "user-saved-file\n")

    def test_conflict_patch_exdev_backup_collision_and_inode_toctou(self) -> None:
        spec = self._single_spec()
        dst = self.home / ".config" / "foo.conf"
        dst.parent.mkdir(parents=True)
        dst.write_text("old = false\n", encoding="utf-8")
        ctx = self._ctx(patch=True)
        h = LinksHandler()

        plan = h.probe(ctx, spec)
        self.assertEqual(plan[0].status, CONFLICT)
        self.assertIn("-old = false", plan[0].patch)
        self.assertIn("+desired = true", plan[0].patch)

        # Guaranteed distinct inode via sibling creation + os.replace while dst still exists
        other = dst.with_name("foo.conf.new")
        other.write_text("replaced-with-new-inode\n", encoding="utf-8")
        os.replace(str(other), str(dst))
        res_inode = h.apply(ctx, spec, plan)
        self.assertFalse(res_inode.ok)
        self.assertEqual(dst.read_text(encoding="utf-8"), "replaced-with-new-inode\n")

        # Re-probe and apply under simulated EXDEV
        plan2 = h.probe(ctx, spec)
        with mock.patch("dot.files.os.rename", side_effect=OSError(errno.EXDEV, "Cross-device link")):
            res = h.apply(ctx, spec, plan2)
        self.assertTrue(res.ok)
        self.assertEqual(os.stat(str(ctx.state_dir / "backups")).st_mode & 0o777, 0o700)

        # Second backup in same run gets .1 suffix; rollback refuses to clobber newly created file
        os.unlink(str(dst))
        dst.write_text("second = true\n", encoding="utf-8")
        b2 = backup_destination(ctx, dst)
        self.assertTrue(b2.name.endswith(".1"))
        dst.write_text("newly-created\n", encoding="utf-8")
        _restore_backup(b2, dst)
        self.assertEqual(dst.read_text(encoding="utf-8"), "newly-created\n")
        self.assertTrue(b2.exists())

    def test_backup_rejects_symlinked_root_and_unlink_revalidates_identity(self) -> None:
        # Symlinked backups root rejected
        home2 = self.root / "home2"
        home2.mkdir()
        ctx2 = Context(repo_root=self.repo, current_os="macos", arch="arm64", home=home2)
        ctx2.state_dir.mkdir(parents=True)
        os.symlink("/tmp", str(ctx2.state_dir / "backups"))
        victim = home2 / "x"
        victim.write_text("data\n", encoding="utf-8")
        with self.assertRaises(OSError):
            backup_destination(ctx2, victim)

        # Safe unlink revalidates identity
        spec = self._single_spec()
        ctx = self._ctx()
        h = LinksHandler()
        h.apply(ctx, spec, h.probe(ctx, spec))
        removable = plan_unlink(ctx, [spec])
        self.assertEqual(len(removable), 1)
        os.unlink(str(removable[0].dst))
        removable[0].dst.write_text("user file!\n", encoding="utf-8")
        with self.assertRaises(OSError):
            execute_unlink(removable[0])
        self.assertTrue(removable[0].dst.is_file())

    def test_file_lock_blocks_second_holder(self) -> None:
        lock_path = self.root / "dot.lock"
        with FileLock(lock_path), self.assertRaises(RuntimeError), FileLock(lock_path):
            pass


# ─── Packages (Brew, MAS, VS Code) ───────────────────────────────────────────


class PackageParserAndLogicTests(_IsolatedEnvTestCase):
    def test_real_brewfile_masfile_codefile_dutifile_parse(self) -> None:
        bf = parse_brewfile(REPO_ROOT / "homebrew" / "Brewfile")
        self.assertIn("nikitabobko/tap", bf["tap"])
        self.assertIn("bash", bf["brew"])
        self.assertIn("nikitabobko/tap/aerospace", bf["cask"])
        self.assertEqual(short_brew_name("nikitabobko/tap/aerospace"), "aerospace")

        mf = parse_masfile(REPO_ROOT / "homebrew" / "Masfile")
        self.assertEqual(len(mf), 7)
        self.assertIn(("Amphetamine", "937984704"), mf)

        cf = parse_codefile(REPO_ROOT / "vscode" / "extensions" / "Codefile")
        self.assertGreater(len(cf), 5)

        df = parse_dutifile(REPO_ROOT / "duti" / "Dutifile")
        self.assertGreater(len(df), 50)

    def test_brewfile_rejects_unknown_directive(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "Brewfile"
            p.write_text("whalebrew 'foo'\n", encoding="utf-8")
            with self.assertRaises(ConfigError):
                parse_brewfile(p)

    def test_brew_missing_uses_all_installed_not_leaves(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            (repo / "Brewfile").write_text(
                "tap 'nikitabobko/tap'\nbrew 'xz'\ncask 'nikitabobko/tap/aerospace', trusted: true\n",
                encoding="utf-8",
            )
            ctx = Context(repo_root=repo, current_os="macos", arch="arm64", home=repo)
            spec = ModuleSpec(name="brew", os="macos", kind="brew", description="", file="Brewfile")

            def fake_run(cmd, _ctx, **kwargs):
                joined = " ".join(cmd)
                if "list --formula" in joined:
                    return subprocess.CompletedProcess(cmd, 0, stdout="xz\nfoo-dep\n", stderr="")
                if "list --cask" in joined:
                    return subprocess.CompletedProcess(cmd, 0, stdout="aerospace\nextra-app\n", stderr="")
                if joined.endswith(" tap"):
                    return subprocess.CompletedProcess(cmd, 0, stdout="homebrew/core\nnikitabobko/tap\n", stderr="")
                if "leaves" in joined:
                    return subprocess.CompletedProcess(cmd, 0, stdout="extra-cli\n", stderr="")
                raise AssertionError(f"Unexpected cmd: {cmd}")

            with mock.patch.object(ctx, "which_brew_tool", return_value="/opt/homebrew/bin/brew"), mock.patch("dot.packages.run_cmd", side_effect=fake_run):
                changes = BrewHandler().probe(ctx, spec)

            by_item = {c.item: c.status for c in changes}
            self.assertEqual(by_item["brew:xz"], SYNCED)
            self.assertEqual(by_item["cask:nikitabobko/tap/aerospace"], SYNCED)
            self.assertEqual(by_item["tap:nikitabobko/tap"], SYNCED)
            self.assertEqual(by_item["brew:extra-cli"], UNTRACKED)
            self.assertEqual(by_item["cask:extra-app"], UNTRACKED)

    def test_brew_apply_trusts_third_party_taps_and_sets_noninteractive(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            bf = repo / "Brewfile"
            bf.write_text(
                "tap 'homebrew/core'\ntap 'nikitabobko/tap'\ntap 'openai/tools'\nbrew 'openai/tools/tart'\n",
                encoding="utf-8",
            )
            ctx = Context(repo_root=repo, current_os="macos", arch="arm64", home=repo)
            spec = ModuleSpec(name="brew", os="macos", kind="brew", description="", file="Brewfile")

            calls: list[tuple[list[str], dict[str, str] | None]] = []

            def fake_run(cmd, _ctx, **kwargs):
                calls.append((list(cmd), kwargs.get("env")))
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

            with mock.patch.object(ctx, "which_brew_tool", return_value="/opt/homebrew/bin/brew"), mock.patch("dot.packages.run_cmd", side_effect=fake_run):
                res = BrewHandler().apply(ctx, spec, [Change("brew", "brew:openai/tools/tart", MISSING)])

            self.assertTrue(res.ok)
            self.assertEqual(res.warnings, [])
            self.assertEqual(len(calls), 2)
            self.assertEqual(calls[0][0], ["/opt/homebrew/bin/brew", "trust", "--tap", "nikitabobko/tap", "openai/tools"])
            self.assertEqual(calls[0][1]["NONINTERACTIVE"], "1")
            self.assertEqual(calls[1][0], ["/opt/homebrew/bin/brew", "bundle", "install", f"--file={bf}", "--no-upgrade"])
            self.assertEqual(calls[1][1]["NONINTERACTIVE"], "1")

            # Older Homebrew without `brew trust` degrades cleanly without warning
            def fake_run_old(cmd, _ctx, **kwargs):
                if len(cmd) > 1 and cmd[1] == "trust":
                    return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="Error: Unknown command: brew trust\n")
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

            with mock.patch.object(ctx, "which_brew_tool", return_value="/opt/homebrew/bin/brew"), mock.patch("dot.packages.run_cmd", side_effect=fake_run_old):
                res_old = BrewHandler().apply(ctx, spec, [Change("brew", "brew:openai/tools/tart", MISSING)])
            self.assertTrue(res_old.ok)
            self.assertEqual(res_old.warnings, [])

    def test_mas_apply_uses_sudo_for_mas_install(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            (repo / "Masfile").write_text('mas "Amphetamine", id: 937984704\n', encoding="utf-8")
            ctx = Context(repo_root=repo, current_os="macos", arch="arm64", home=repo)
            spec = ModuleSpec(name="mas", os="macos", kind="mas", description="", file="Masfile")

            seen = []

            def fake_run(cmd, _ctx, **kwargs):
                seen.append(list(cmd))
                if cmd[-1] == "list":
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
                if cmd == ["sudo", "-n", "/opt/homebrew/bin/mas", "install", "937984704"]:
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
                raise AssertionError(f"Unexpected cmd: {cmd}")

            h = MasHandler()
            with mock.patch.object(ctx, "which_brew_tool", return_value="/opt/homebrew/bin/mas"), mock.patch("dot.packages.run_cmd", side_effect=fake_run):
                plan = h.probe(ctx, spec)
                self.assertTrue(plan[0].requires_sudo)
                res = h.apply(ctx, spec, [c for c in plan if c.actionable])
            self.assertTrue(res.ok)
            self.assertIn(["sudo", "-n", "/opt/homebrew/bin/mas", "install", "937984704"], seen)

    def test_brew_cleanup_preview_parser_and_rc1_empty_stdout_error(self) -> None:
        parsed = parse_brew_cleanup_preview("Would uninstall formulae:\nack\nRun `brew bundle cleanup --force` to make these changes.\n")
        self.assertEqual(parsed, ["ack"])

        ctx = Context(repo_root=REPO_ROOT, current_os="macos", arch="arm64", home=REPO_ROOT)
        m = load_manifest(REPO_ROOT, "macos")
        p_brew = mock.patch.object(ctx, "which_brew_tool", return_value="/opt/homebrew/bin/brew")
        p_run = mock.patch(
            "dot.cleanup.run_cmd",
            return_value=subprocess.CompletedProcess([], 1, stdout="", stderr="Syntax error in Brewfile"),
        )
        with p_brew, p_run, self.assertRaises(RuntimeError):
            plan_brew_cleanup(ctx, m)

    def test_test_mode_skips_absent_mas_and_code(self) -> None:
        ctx = Context(repo_root=REPO_ROOT, current_os="macos", arch="arm64", home=REPO_ROOT, test_mode=True)
        m = load_manifest(REPO_ROOT, "macos")
        with mock.patch.object(ctx, "which", return_value=None):
            mas_ch = MasHandler().probe(ctx, m.modules["mas"])
            code_ch = VscodeExtHandler().probe(ctx, m.modules["vscode-ext"])
        self.assertEqual(mas_ch[0].status, SKIPPED)
        self.assertEqual(code_ch[0].status, SKIPPED)

    def test_vscode_ext_ignores_transitive_dependencies(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            ext_dir = home / ".vscode" / "extensions"
            # Declared extension `ms-python.python` depends on `ms-python.debugpy`, which packs `pub.subdep`
            (ext_dir / "ms-python.python-2026.1").mkdir(parents=True)
            (ext_dir / "ms-python.python-2026.1" / "package.json").write_text(
                json.dumps(
                    {
                        "publisher": "ms-python",
                        "name": "python",
                        "extensionDependencies": ["ms-python.debugpy"],
                    }
                ),
                encoding="utf-8",
            )
            (ext_dir / "ms-python.debugpy-1.0").mkdir(parents=True)
            (ext_dir / "ms-python.debugpy-1.0" / "package.json").write_text(
                json.dumps(
                    {
                        "publisher": "ms-python",
                        "name": "debugpy",
                        "extensionPack": ["pub.subdep", "ms-python.python"],
                    }
                ),
                encoding="utf-8",
            )
            # Stale version directory with an old dependency should be ignored via extensions.json
            (ext_dir / "ms-python.python-2020.0").mkdir(parents=True)
            (ext_dir / "ms-python.python-2020.0" / "package.json").write_text(
                json.dumps(
                    {
                        "publisher": "ms-python",
                        "name": "python",
                        "extensionDependencies": ["old.stale-dep"],
                    }
                ),
                encoding="utf-8",
            )
            (ext_dir / "extensions.json").write_text(
                json.dumps(
                    [
                        {"relativeLocation": "ms-python.python-2026.1"},
                        {"relativeLocation": "ms-python.debugpy-1.0"},
                    ]
                ),
                encoding="utf-8",
            )

            codefile = home / "Codefile"
            codefile.write_text("ms-python.python\n", encoding="utf-8")
            spec = ModuleSpec(
                name="vscode-ext",
                os="both",
                kind="vscode-ext",
                description="test",
                file="Codefile",
            )
            ctx = Context(repo_root=home, current_os="macos", arch="arm64", home=home)
            installed_out = "ms-python.python\nms-python.debugpy\npub.subdep\nold.stale-dep\ndot.dot-theme\nstray.extra"
            with mock.patch("dot.packages.find_vscode_bin", return_value="/usr/bin/code"), mock.patch(
                "dot.packages.run_cmd",
                return_value=subprocess.CompletedProcess([], 0, stdout=installed_out + "\n", stderr=""),
            ):
                changes = VscodeExtHandler().probe(ctx, spec)

            by_item = {c.item: c.status for c in changes}
            self.assertEqual(by_item.get("ms-python.python"), SYNCED)
            self.assertNotIn("ms-python.debugpy", by_item)
            self.assertNotIn("pub.subdep", by_item)
            self.assertNotIn("dot.dot-theme", by_item)
            self.assertEqual(by_item.get("old.stale-dep"), UNTRACKED)
            self.assertEqual(by_item.get("stray.extra"), UNTRACKED)

    def test_vscode_cleanup_handles_cascade_and_dep_order(self) -> None:
        from dot.cleanup import plan_vscode_cleanup

        ctx = Context(repo_root=REPO_ROOT, current_os="macos", arch="arm64", home=REPO_ROOT)
        m = load_manifest(REPO_ROOT, "macos")
        fake_changes = [
            Change("vscode-ext", "a.base", UNTRACKED),
            Change("vscode-ext", "b.depends-on-a", UNTRACKED),
            Change("vscode-ext", "c.pack", UNTRACKED),
            Change("vscode-ext", "d.cascaded", UNTRACKED),
        ]
        installed = {"a.base", "b.depends-on-a", "c.pack", "d.cascaded"}

        def fake_uninstall(cmd, _ctx, **_kw):
            ext = cmd[-1]
            if ext not in installed:
                return subprocess.CompletedProcess(cmd, 1, stdout="", stderr=f"Extension '{ext}' is not installed.")
            if ext == "a.base" and "b.depends-on-a" in installed:
                return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="b.depends-on-a depends on this.")
            installed.remove(ext)
            if ext == "c.pack":
                installed.discard("d.cascaded")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        with mock.patch("dot.cleanup.find_vscode_bin", return_value="/usr/bin/code"), mock.patch.object(
            VscodeExtHandler, "probe", return_value=fake_changes
        ), mock.patch("dot.cleanup.run_cmd", side_effect=fake_uninstall):
            act = plan_vscode_cleanup(ctx, m)
            self.assertIsNotNone(act)
            assert act is not None
            self.assertEqual(act.run(), 0)
            self.assertEqual(installed, set())


# ─── macOS Helpers ───────────────────────────────────────────────────────────


class MacOSHelpersTests(_IsolatedEnvTestCase):
    def test_defaults_equal_tolerances_and_non_path_strings(self) -> None:
        home = Path("/Users/alice")
        self.assertTrue(defaults_equal(0, False, home=home))
        self.assertTrue(defaults_equal(1, True, home=home))
        self.assertFalse(defaults_equal(2, True, home=home))
        self.assertTrue(defaults_equal(46.0, 46, home=home))
        self.assertTrue(defaults_equal(0.3000001, 0.3, home=home))
        self.assertTrue(defaults_equal("/Users/alice/Desktop/", "~/Desktop", home=home))
        self.assertTrue(defaults_equal(["4"], ["4"], home=home))
        # Ordinary non-path strings must compare literally
        self.assertFalse(defaults_equal(".", "", home=home))
        self.assertFalse(defaults_equal("", ".", home=home))
        self.assertFalse(defaults_equal("foo/", "foo", home=home))
        self.assertFalse(defaults_equal("foo/./bar", "foo/bar", home=home))

    def test_defaults_write_args_types(self) -> None:
        self.assertEqual(_defaults_write_args(True), ["-bool", "true"])
        self.assertEqual(_defaults_write_args(15), ["-int", "15"])
        self.assertEqual(_defaults_write_args(0.3), ["-float", "0.3"])
        self.assertEqual(_defaults_write_args("~/Desktop"), ["-string", "~/Desktop"])
        self.assertEqual(_defaults_write_args([4]), ["-array", "-int", "4"])
        self.assertEqual(_defaults_write_args(["en-GB", "en"]), ["-array", "-string", "en-GB", "-string", "en"])

    def test_symbolic_hotkeys_probe_apply_and_validation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg = root / "defaults.toml"
            cfg.write_text(
                '[symbolic_hotkeys."64"]\nenabled = false\nparameters = [65535, 49, 1048576]\ntype = "standard"\n',
                encoding="utf-8",
            )
            spec = ModuleSpec(name="defaults", os="macos", kind="defaults", description="", file="defaults.toml")
            ctx = Context(repo_root=root, current_os="macos", arch="arm64", home=root)

            # Live already matches (even with int 0 for False) -> SYNCED
            live_synced = {
                "AppleSymbolicHotKeys": {
                    "64": {"enabled": 0, "value": {"parameters": [65535, 49, 1048576], "type": "standard"}},
                    "65": {"enabled": True, "value": {"parameters": [65535, 49, 1572864], "type": "standard"}},
                }
            }
            with mock.patch("dot.macos._export_domain_plist", return_value=live_synced):
                changes = DefaultsHandler().probe(ctx, spec)
            self.assertEqual(len(changes), 1)
            self.assertEqual(changes[0].item, "symbolic_hotkeys.64")
            self.assertEqual(changes[0].status, SYNCED)

            # Live missing -> MISSING, and apply issues `defaults write ... -dict-add 64 <xml>`
            with mock.patch("dot.macos._export_domain_plist", return_value={}):
                missing = DefaultsHandler().probe(ctx, spec)
            self.assertEqual(missing[0].status, MISSING)

            calls: list[list[str]] = []

            def _fake_run(cmd: list[str], _ctx: Context, **_kw: object) -> subprocess.CompletedProcess[str]:
                calls.append(cmd)
                return subprocess.CompletedProcess(cmd, 1 if cmd[0] == "pgrep" else 0, stdout="", stderr="")

            with mock.patch("dot.macos.run_cmd", side_effect=_fake_run):
                res = DefaultsHandler().apply(ctx, spec, missing)
            self.assertTrue(res.ok)
            self.assertEqual(res.applied, 1)
            write_cmds = [c for c in calls if c[:2] == ["defaults", "write"]]
            self.assertEqual(len(write_cmds), 1)
            self.assertEqual(
                write_cmds[0][:6],
                ["defaults", "write", "com.apple.symbolichotkeys", "AppleSymbolicHotKeys", "-dict-add", "64"],
            )
            self.assertIn("<false", write_cmds[0][6])
            self.assertIn("<integer>1048576</integer>", write_cmds[0][6])

            # Domain filter recognizes com.apple.symbolichotkeys
            ctx_filtered = Context(
                repo_root=root,
                current_os="macos",
                arch="arm64",
                home=root,
                defaults_domain_filters=frozenset({"com.apple.symbolichotkeys"}),
            )
            with mock.patch("dot.macos._export_domain_plist", return_value=live_synced):
                self.assertEqual(len(DefaultsHandler().probe(ctx_filtered, spec)), 1)

            # Validation rejects non-numeric ID, bool in parameters, and unknown fields
            for bad in (
                '[symbolic_hotkeys.spotlight]\nenabled = false\nparameters = [1, 2, 3]\n',
                '[symbolic_hotkeys."64"]\nenabled = false\nparameters = [true, 49, 1048576]\n',
                '[symbolic_hotkeys."64"]\nenabled = false\nparameters = [65535, 49, 1048576]\nextra = 1\n',
            ):
                cfg.write_text(bad, encoding="utf-8")
                with self.assertRaises(ConfigError):
                    DefaultsHandler().probe(ctx, spec)

    def test_export_domain_plist_propagates_errors_and_handles_empty(self) -> None:
        ctx = Context(repo_root=REPO_ROOT, current_os="macos", arch="arm64", home=REPO_ROOT)
        p_err = mock.patch(
            "dot.macos.run_cmd",
            return_value=subprocess.CompletedProcess([], 1, stdout=b"", stderr=b"Permission denied"),
        )
        with p_err, self.assertRaises(RuntimeError):
            _export_domain_plist(ctx, "system", "com.apple.SoftwareUpdate")

        with mock.patch(
            "dot.macos.run_cmd",
            return_value=subprocess.CompletedProcess([], 0, stdout=b"", stderr=b""),
        ):
            self.assertEqual(_export_domain_plist(ctx, "user", "empty"), {})

    def test_firewall_output_parsers_and_probe_errors(self) -> None:
        self.assertTrue(parse_firewall_stealth_mode("Firewall stealth mode is on\n"))
        self.assertFalse(parse_firewall_stealth_mode("Firewall stealth mode is off\n"))
        self.assertTrue(parse_firewall_stealth_mode("Stealth mode enabled\n"))
        self.assertFalse(parse_firewall_stealth_mode("Stealth mode disabled\n"))
        with self.assertRaises(RuntimeError):
            parse_firewall_stealth_mode("unexpected garbage")

        self.assertTrue(parse_firewall_global_state("Firewall is enabled. (State = 1)\n"))
        self.assertTrue(parse_firewall_global_state("Firewall is set to block all non-essential incoming connections (State = 2)\n"))
        self.assertFalse(parse_firewall_global_state("Firewall is disabled. (State = 0)\n"))
        with self.assertRaises(RuntimeError):
            parse_firewall_global_state("unexpected")

        ctx = Context(repo_root=REPO_ROOT, current_os="macos", arch="arm64", home=REPO_ROOT)
        spec = ModuleSpec(name="system", os="macos", kind="system", description="", file="macos/system.toml")
        with mock.patch("dot.macos.run_cmd", side_effect=RuntimeError("Command failed (rc=1)")), self.assertRaises(RuntimeError):
            SystemHandler().probe(ctx, spec)

    def test_render_sudo_local_modes_and_idempotency(self) -> None:
        already = "# custom\nauth       sufficient     pam_tid.so\n"
        self.assertEqual(render_sudo_local(already, None), already)

        from_empty = render_sudo_local("", None)
        self.assertFalse(from_empty.startswith("\n"))
        self.assertTrue(has_active_pam_tid(from_empty))

        from_existing = render_sudo_local("auth optional custom.so\n", None)
        self.assertIn("auth optional custom.so", from_existing)
        self.assertTrue(has_active_pam_tid(from_existing))

        from_tmpl = render_sudo_local(None, "# note about pam_tid.so\n#auth       sufficient     pam_tid.so\n")
        self.assertIn("# note about pam_tid.so", from_tmpl)
        self.assertTrue(has_active_pam_tid(from_tmpl))

        from_scratch = render_sudo_local(None, None)
        self.assertTrue(has_active_pam_tid(from_scratch))

    def test_dock_cryptex_and_url_normalization(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            real_app = root / "Cryptex" / "Safari.app"
            real_app.mkdir(parents=True)
            link_app = root / "Safari.app"
            os.symlink(str(real_app), str(link_app))
            self.assertEqual(normalize_dock_path(f"file://{real_app}/"), normalize_dock_path(str(link_app)))

        url = "file:///Applications/T3%20Code%20(Nightly).app/"
        self.assertEqual(normalize_dock_path(url), "/Applications/T3 Code (Nightly).app")

    def test_duti_apply_passes_leading_dot_extension(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            (repo / "Dutifile").write_text("com.sarensx.MacPacker 7z all\n", encoding="utf-8")
            ctx = Context(repo_root=repo, current_os="macos", arch="arm64", home=repo)
            spec = ModuleSpec(name="duti", os="macos", kind="duti", description="", file="Dutifile", opt_in=True)
            seen = []

            def fake_run(cmd, _ctx, **kwargs):
                seen.append(list(cmd))
                if "-x" in cmd:
                    return subprocess.CompletedProcess(cmd, 0, stdout="Archive Utility\n/app\ncom.apple.archiveutility\n", stderr="")
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

            h = DutiHandler()
            with mock.patch.object(ctx, "which_brew_tool", return_value="/opt/homebrew/bin/duti"), mock.patch("dot.macos.scan_installed_bundle_ids", return_value={"com.sarensx.macpacker"}), mock.patch("dot.macos.run_cmd", side_effect=fake_run):
                plan = h.probe(ctx, spec)
                res = h.apply(ctx, spec, [c for c in plan if c.actionable])
            self.assertTrue(res.ok)
            self.assertIn(["/opt/homebrew/bin/duti", "-s", "com.sarensx.MacPacker", ".7z", "all"], seen)


# ─── Login Shell ─────────────────────────────────────────────────────────────


class LoginShellTests(_IsolatedEnvTestCase):
    def test_probe_defers_when_bash5_missing(self) -> None:
        ctx = Context(repo_root=REPO_ROOT, current_os="macos", arch="arm64", home=REPO_ROOT)
        spec = ModuleSpec(name="login-shell", os="both", kind="login-shell", description="")
        with mock.patch("dot.shell._is_bash5", return_value=False):
            ch = LoginShellHandler().probe(ctx, spec)
        self.assertEqual(len(ch), 1)
        self.assertEqual(ch[0].status, DEFERRED)
        self.assertTrue(ch[0].requires_sudo)

    def test_apply_adds_leading_newline_and_skips_chsh_when_etc_shells_fails(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            fake_shells = Path(td) / "shells"
            fake_shells.write_bytes(b"/bin/bash")  # no trailing newline
            ctx = Context(repo_root=REPO_ROOT, current_os="macos", arch="arm64", home=Path(td))
            spec = ModuleSpec(name="login-shell", os="both", kind="login-shell", description="")

            seen_writes: list[tuple[Path, bytes, str]] = []
            seen_cmds: list[list[str]] = []

            def fake_write(_ctx, dst, content, mode="0644"):
                seen_writes.append((dst, content, mode))

            def fake_run_ok(cmd, _ctx, **kwargs):
                seen_cmds.append(list(cmd))
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

            h = LoginShellHandler()
            p_b5 = mock.patch("dot.shell._is_bash5", return_value=True)
            p_u = mock.patch("dot.shell.current_username", return_value="alice")
            p_sh = mock.patch("dot.shell.current_account_shell", return_value="/bin/zsh")
            p_path = mock.patch("dot.shell.Path", side_effect=lambda p: fake_shells if p == "/etc/shells" else Path(p))
            with p_b5, p_u, p_sh, p_path:
                plan = h.probe(ctx, spec)
                self.assertEqual([c.status for c in plan], [MISSING, DRIFTED])
                with mock.patch("dot.shell.sudo_write_bytes", side_effect=fake_write), mock.patch("dot.shell.run_cmd", side_effect=fake_run_ok):
                    res = h.apply(ctx, spec, plan)

            self.assertTrue(res.ok)
            self.assertEqual(seen_writes, [(fake_shells, b"/bin/bash\n/opt/homebrew/bin/bash\n", "0644")])
            self.assertEqual(seen_cmds, [["sudo", "-n", "chsh", "-s", "/opt/homebrew/bin/bash", "alice"]])

            # If /etc/shells atomic write fails, chsh must NOT run
            chsh_called: list[list[str]] = []

            def fake_run_fail(cmd, _ctx, **kwargs):
                chsh_called.append(list(cmd))
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

            p_wf = mock.patch("dot.shell.sudo_write_bytes", side_effect=RuntimeError("write failed"))
            with p_path, p_wf, mock.patch("dot.shell.run_cmd", side_effect=fake_run_fail):
                res_fail = h.apply(ctx, spec, plan)
            self.assertFalse(res_fail.ok)
            self.assertEqual(chsh_called, [])
            self.assertTrue(any("Skipped shell change" in e for e in res_fail.errors))


# ─── Linux & Archive Security ────────────────────────────────────────────────


class LinuxPackagesAndArchiveSecurityTests(_IsolatedEnvTestCase):
    def test_real_linux_packages_toml_structure(self) -> None:
        cfg = load_toml(REPO_ROOT / "linux" / "packages.toml")
        self.assertEqual(cfg["modules_load"], ["uinput"])
        self.assertNotIn("modules_load", cfg["local_bin_symlinks"])
        self.assertIn("ripgrep", cfg["apt"])
        self.assertNotIn("gh", cfg["apt"])
        self.assertNotIn("yt-dlp", cfg["apt"])
        self.assertNotIn("ghostty", cfg["apt"])
        self.assertIn("ghostty", cfg["apt_desktop"])
        self.assertIn("libopengl0", cfg["apt_desktop"])
        self.assertIn("focused-window-dbus@flexagoon.com", cfg["gnome_extensions"]["enable"])
        self.assertEqual(cfg["nerd_fonts"]["families"], ["FiraCode", "Hack", "JetBrainsMono", "Meslo"])
        gh_repo = next(r for r in cfg["deb822_repos"] if r["name"] == "github-cli")
        self.assertEqual(gh_repo["packages"], ["gh"])
        self.assertEqual(gh_repo["sources_file"], "/etc/apt/sources.list.d/github-cli.sources")
        gh_src = format_deb822_sources(gh_repo)
        self.assertIn("URIs: https://cli.github.com/packages", gh_src)
        self.assertIn("Signed-By: /etc/apt/keyrings/githubcli-archive-keyring.gpg", gh_src)
        inst_names = [i["name"] for i in cfg["installers"]]
        self.assertIn("yt-dlp", inst_names)
        self.assertLess(inst_names.index("uv"), inst_names.index("yt-dlp"))
        yt_inst = next(i for i in cfg["installers"] if i["name"] == "yt-dlp")
        self.assertEqual(yt_inst["check_bin"], "yt-dlp")
        self.assertIn('uv tool install "yt-dlp[default]"', yt_inst["command"])
        sublime_repo = next(r for r in cfg["deb822_repos"] if r["name"] == "sublime-text")
        sources_txt = format_deb822_sources(sublime_repo)
        self.assertNotIn("Components:", sources_txt)
        self.assertIn("Suites: apt/stable/", sources_txt)

    def test_linux_apt_discloses_unconfigured_vendor_packages_as_deferred(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            ctx = Context(repo_root=REPO_ROOT, current_os="linux", arch="x86_64", home=home)
            m = load_manifest(REPO_ROOT, "linux")
            orig_is_file = Path.is_file

            def fake_is_file(path_self: Path) -> bool:
                if str(path_self).startswith("/etc/apt/sources.list.d/"):
                    return False
                return orig_is_file(path_self)

            with mock.patch("dot.linux._installed_dpkg_set", return_value=set()), mock.patch.object(Path, "is_file", fake_is_file):
                changes = LinuxAptHandler().probe(ctx, m.modules["linux-apt"])
            by_item = {c.item: c for c in changes}
            self.assertEqual(by_item["apt:ripgrep"].status, MISSING)
            self.assertEqual(by_item["apt:gh"].status, DEFERRED)
            self.assertIn("github-cli", by_item["apt:gh"].detail)
            self.assertEqual(by_item["apt:code"].status, DEFERRED)
            self.assertIn("linux-repos", by_item["apt:code"].detail)

    def test_pgp_dearmor_multi_block_and_rejects_truncated_eof(self) -> None:
        raw1 = b"\x99\x01first-key"
        raw2 = b"\x99\x02second-key"
        armored = (
            "-----BEGIN PGP PUBLIC KEY BLOCK-----\nVersion: 1\n\n"
            f"{base64.b64encode(raw1).decode('ascii')}\n=aaaa\n"
            "-----END PGP PUBLIC KEY BLOCK-----\n\n"
            "-----BEGIN PGP PUBLIC KEY BLOCK-----\n\n"
            f"{base64.b64encode(raw2).decode('ascii')}\n=bbbb\n"
            "-----END PGP PUBLIC KEY BLOCK-----\n"
        )
        self.assertEqual(dearmor_pgp_key(armored), raw1 + raw2)

        truncated = (
            "-----BEGIN PGP PUBLIC KEY BLOCK-----\n\n"
            f"{base64.b64encode(raw1).decode('ascii')}\n"
            "-----END PGP PUBLIC KEY BLOCK-----\n"
            "-----BEGIN PGP PUBLIC KEY BLOCK-----\n\n"
            f"{base64.b64encode(raw2).decode('ascii')}\n"
        )
        with self.assertRaises(ValueError):
            dearmor_pgp_key(truncated)

    def test_http_get_bytes_enforces_https_blocks_downgrade_and_strips_auth_on_redirect(self) -> None:
        for bad_url in ("http://example.com/a", "file:///etc/passwd", "ftp://example.com/a"):
            with self.assertRaises(RuntimeError):
                http_get_bytes(bad_url)

        handler = _HttpsOnlyRedirectHandler()
        req = urllib.request.Request("https://api.github.com/repos/a/b/releases/latest")
        with self.assertRaises(RuntimeError):
            handler.redirect_request(req, None, 302, "Found", {}, "http://example.com/downgrade")

        # Verify Authorization is attached as an unredirected header so cross-origin HTTPS redirects drop it
        captured_req: list = []

        class _FakeResp:
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return None
            def read(self, _n: int = -1):
                return b"{}"

        def fake_open(request, timeout=30):
            captured_req.append(request)
            return _FakeResp()

        with mock.patch("dot.releases._HTTPS_OPENER.open", side_effect=fake_open):
            http_get_bytes(
                "https://api.github.com/repos/a/b/releases/latest",
                headers={"Authorization": "Bearer secret-token", "Accept": "application/vnd.github+json"},
            )
        sent_req = captured_req[0]
        self.assertEqual(sent_req.unredirected_hdrs.get("Authorization"), "Bearer secret-token")
        self.assertNotIn("Authorization", sent_req.headers)
        redirected = handler.redirect_request(
            sent_req, None, 302, "Found", {}, "https://other-host.example.com/download"
        )
        self.assertIsNotNone(redirected)
        assert redirected is not None
        self.assertNotIn("Authorization", redirected.headers)
        self.assertNotIn("Authorization", redirected.unredirected_hdrs)

    def test_sha256_tamper_fails_closed(self) -> None:
        good = b"binary-bytes"
        good_sha = hashlib.sha256(good).hexdigest()
        verify_sha256_bytes(good, f"sha256:{good_sha}", "test")
        with self.assertRaises(RuntimeError):
            verify_sha256_bytes(b"tampered!", f"sha256:{good_sha}", "test")

    def test_safe_extract_tar_rejects_symlinks_hardlinks_and_traversal(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            dest = Path(td) / "out"
            dest.mkdir()

            for kind, name, linkname in (
                (tarfile.SYMTYPE, "sub", "/tmp"),
                (tarfile.LNKTYPE, "hard", "/etc/passwd"),
                (tarfile.REGTYPE, "../escape", ""),
            ):
                buf = io.BytesIO()
                with tarfile.open(fileobj=buf, mode="w:gz") as tf:
                    ti = tarfile.TarInfo(name)
                    ti.type = kind
                    if linkname:
                        ti.linkname = linkname
                        tf.addfile(ti)
                    else:
                        data = b"pwn"
                        ti.size = len(data)
                        tf.addfile(ti, io.BytesIO(data))
                buf.seek(0)
                with tarfile.open(fileobj=buf, mode="r:gz") as tf, self.assertRaises(RuntimeError):
                    safe_extract_tar(tf, dest)

    def test_in_memory_zip_and_tar_extract_rejects_symlinks_and_traversal(self) -> None:
        # Zip symlink
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zi = zipfile.ZipInfo("evil_link")
            zi.external_attr = (stat.S_IFLNK | 0o777) << 16
            zf.writestr(zi, "/etc/passwd")
        with self.assertRaises(RuntimeError):
            _extract_binaries_from_bytes(buf.getvalue(), "zip", ["demo"], "test/repo")

        # Zip traversal
        buf2 = io.BytesIO()
        with zipfile.ZipFile(buf2, "w") as zf:
            zf.writestr("../escape.txt", b"pwn")
        with self.assertRaises(RuntimeError):
            _extract_binaries_from_bytes(buf2.getvalue(), "zip", ["escape.txt"], "test/repo")

        # Tar.gz symlink & traversal via live in-memory extractor
        tbuf = io.BytesIO()
        with tarfile.open(fileobj=tbuf, mode="w:gz") as tf:
            ti = tarfile.TarInfo("evil_link")
            ti.type = tarfile.SYMTYPE
            ti.linkname = "/etc/passwd"
            tf.addfile(ti)
        with self.assertRaises(RuntimeError):
            _extract_binaries_from_bytes(tbuf.getvalue(), "tar.gz", ["demo"], "test/repo")

    def test_swap_staged_directory_rollback_and_double_failure_preserves_backup(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            target = root / "FiraCode"
            stage = root / ".FiraCode.stage"
            target.mkdir()
            (target / "old.ttf").write_text("old-font", encoding="utf-8")
            stage.mkdir()
            (stage / "new.ttf").write_text("new-font", encoding="utf-8")

            real_rename = os.rename
            calls = {"n": 0}

            def flaky_rename(src, dst):
                calls["n"] += 1
                if calls["n"] == 2:
                    raise OSError(errno.EIO, "simulated swap failure")
                return real_rename(src, dst)

            with mock.patch("dot.releases.os.rename", side_effect=flaky_rename), self.assertRaises(OSError):
                _swap_staged_directory(stage, target)

            self.assertEqual((target / "old.ttf").read_text(encoding="utf-8"), "old-font")

            # Double failure reports recovery path instead of silently swallowing rollback error
            calls["n"] = 0

            def double_fail_rename(src, dst):
                calls["n"] += 1
                if calls["n"] >= 2:
                    raise OSError(errno.EIO, "simulated failure")
                return real_rename(src, dst)

            with mock.patch("dot.releases.os.rename", side_effect=double_fail_rename), self.assertRaises(RuntimeError) as ctx_err:
                _swap_staged_directory(stage, target)
            self.assertIn("previous installation preserved at", str(ctx_err.exception))

    def test_install_nerd_font_sets_0755_and_probe_requires_version(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            buf = io.BytesIO()
            with tarfile.open(fileobj=buf, mode="w:xz") as tf:
                data = b"font-bytes"
                ti = tarfile.TarInfo("Demo.ttf")
                ti.size = len(data)
                tf.addfile(ti, io.BytesIO(data))
            payload = buf.getvalue()
            sha = hashlib.sha256(payload).hexdigest()
            sha_txt = f"{sha}  Demo.tar.xz\n".encode()

            def fake_get(url, **kwargs):
                if url.endswith("SHA-256.txt"):
                    return sha_txt
                if url.endswith("Demo.tar.xz"):
                    return payload
                raise AssertionError(f"Unexpected URL: {url}")

            with mock.patch("dot.releases.http_get_bytes", side_effect=fake_get):
                install_nerd_font("Demo", "v3.4.0", root)
            self.assertEqual(os.stat(str(root / "Demo")).st_mode & 0o777, 0o755)
            self.assertEqual((root / "Demo" / ".dot-version").read_text(encoding="utf-8").strip(), "v3.4.0")

            # Probe rejects missing version when families are declared
            (root / "bad.toml").write_text('[nerd_fonts]\nfamilies = ["Demo"]\n', encoding="utf-8")
            ctx = Context(repo_root=root, current_os="linux", arch="x86_64", home=root)
            spec = ModuleSpec(name="linux-bins", os="linux", kind="linux-bins", description="", file="bad.toml")
            with self.assertRaises(ConfigError):
                LinuxBinsHandler().probe(ctx, spec)

    def test_update_linux_binaries_macos_noop_and_arm64_skips_gh_bins_in_probe(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            mac_ctx = Context(repo_root=REPO_ROOT, current_os="macos", arch="arm64", home=home)
            self.assertEqual(update_all_linux_binaries(mac_ctx, REPO_ROOT / "linux" / "packages.toml"), 0)

            arm_lin_ctx = Context(repo_root=REPO_ROOT, current_os="linux", arch="arm64", home=home)
            self.assertEqual(update_all_linux_binaries(arm_lin_ctx, REPO_ROOT / "linux" / "packages.toml"), 1)

            m = load_manifest(REPO_ROOT, "linux")
            ch = LinuxBinsHandler().probe(arm_lin_ctx, m.modules["linux-bins"])
            gh_statuses = [c.status for c in ch if c.item.startswith("gh-bin:")]
            inst_statuses = [c.status for c in ch if c.item.startswith("installer:")]
            self.assertTrue(all(s == SKIPPED for s in gh_statuses))
            self.assertTrue(all(s == MISSING for s in inst_statuses))

    def test_linux_desktop_fresh_flatpak_converges_single_pass_with_user_scope(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            (repo / "packages.toml").write_text(
                'apt_desktop = ["flatpak"]\n'
                '[flatpak]\nremote_name = "flathub"\nremote_url = "https://example.invalid/flathub.flatpakrepo"\n'
                'apps = ["md.obsidian.Obsidian"]\n',
                encoding="utf-8",
            )
            ctx = Context(repo_root=repo, current_os="linux", arch="x86_64", home=repo)
            spec = ModuleSpec(name="linux-desktop", os="linux", kind="linux-desktop", description="", file="packages.toml")

            state = {"apt_installed": False, "remote_added": False, "app_installed": False}
            seen_cmds = []

            def fake_which(binary, extra_dirs=()):
                return "/usr/bin/flatpak" if (binary == "flatpak" and state["apt_installed"]) else None

            def fake_run(cmd, _ctx, **kwargs):
                seen_cmds.append(list(cmd))
                joined = " ".join(cmd)
                if cmd[0] == "dpkg-query":
                    out = "flatpak\tinstalled\n" if state["apt_installed"] else ""
                    return subprocess.CompletedProcess(cmd, 0, stdout=out, stderr="")
                if "apt-get update" in joined:
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
                if "apt-get install" in joined:
                    state["apt_installed"] = True
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
                if cmd == ["/usr/bin/flatpak", "remotes", "--user", "--columns=name"]:
                    return subprocess.CompletedProcess(cmd, 0, stdout="flathub\n" if state["remote_added"] else "", stderr="")
                if "remote-add --user" in joined:
                    state["remote_added"] = True
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
                if cmd == ["/usr/bin/flatpak", "list", "--user", "--app", "--columns=application"]:
                    return subprocess.CompletedProcess(cmd, 0, stdout="md.obsidian.Obsidian\n" if state["app_installed"] else "", stderr="")
                if "install --user" in joined:
                    state["app_installed"] = True
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
                raise AssertionError(f"Unexpected cmd: {cmd}")

            h = LinuxDesktopHandler()
            with mock.patch.object(ctx, "which", side_effect=fake_which), mock.patch("dot.linux.run_cmd", side_effect=fake_run):
                initial = h.probe(ctx, spec)
                res = h.apply(ctx, spec, [c for c in initial if c.actionable])
                post = [c for c in h.probe(ctx, spec) if c.actionable]

            self.assertTrue(res.ok)
            self.assertEqual(post, [])
            apt_install_cmd = next(c for c in seen_cmds if "install" in c and "apt-get" in c)
            self.assertEqual(apt_install_cmd[:5], ["sudo", "-n", "env", "DEBIAN_FRONTEND=noninteractive", "apt-get"])
            self.assertIn("Dpkg::Options::=--force-confdef", " ".join(apt_install_cmd))

    def test_installer_pipefail_and_missing_check_bin_independently(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            (home / "p1.toml").write_text(
                '[[installers]]\nname = "demo"\ncheck_bin = "demo"\n'
                'command = "mkdir -p \\"$HOME/.local/bin\\" && touch \\"$HOME/.local/bin/demo\\" && chmod +x \\"$HOME/.local/bin/demo\\" && false | true"\n',
                encoding="utf-8",
            )
            ctx1 = Context(repo_root=home, current_os="linux", arch="x86_64", home=home)
            spec1 = ModuleSpec(name="linux-bins", os="linux", kind="linux-bins", description="", file="p1.toml")
            h = LinuxBinsHandler()
            res1 = h.apply(ctx1, spec1, [c for c in h.probe(ctx1, spec1) if c.actionable])
            self.assertFalse(res1.ok)
            self.assertIn("exited 1", res1.errors[0])

            (home / "p2.toml").write_text(
                '[[installers]]\nname = "missingbin"\ncheck_bin = "nevercreated"\ncommand = "true"\n',
                encoding="utf-8",
            )
            spec2 = ModuleSpec(name="linux-bins", os="linux", kind="linux-bins", description="", file="p2.toml")
            res2 = h.apply(ctx1, spec2, [c for c in h.probe(ctx1, spec2) if c.actionable])
            self.assertFalse(res2.ok)
            self.assertIn("missing/not executable", res2.errors[0])

    def test_github_binary_in_memory_zip_and_targz_install(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            local_bin = home / ".local" / "bin"
            ctx = Context(repo_root=home, current_os="linux", arch="x86_64", home=home)

            # Zip
            zbuf = io.BytesIO()
            with zipfile.ZipFile(zbuf, "w") as zf:
                zf.writestr("yazi-dir/yazi", b"#!/bin/sh\necho yazi\n")
                zf.writestr("yazi-dir/ya", b"#!/bin/sh\necho ya\n")
            zpayload = zbuf.getvalue()
            zrel = {
                "tag_name": "v26.9.1",
                "assets": [{
                    "name": "yazi.zip",
                    "browser_download_url": "https://example.invalid/yazi.zip",
                    "digest": "sha256:" + hashlib.sha256(zpayload).hexdigest(),
                }],
            }
            zentry = {"name": "yazi", "repo": "sxyazi/yazi", "asset_pattern": "yazi.zip", "format": "zip", "binaries": ["yazi", "ya"]}
            with mock.patch("dot.releases._github_latest_release", return_value=zrel), mock.patch("dot.releases.http_get_bytes", return_value=zpayload):
                self.assertEqual(install_github_binary_entry(zentry, local_bin, ctx), "v26.9.1")
            self.assertTrue((local_bin / "yazi").is_file() and os.access(str(local_bin / "yazi"), os.X_OK))
            self.assertTrue((local_bin / "ya").is_file())

            # Tar.gz
            tbuf = io.BytesIO()
            with tarfile.open(fileobj=tbuf, mode="w:gz") as tf:
                data = b"#!/bin/sh\necho topgrade\n"
                ti = tarfile.TarInfo("topgrade")
                ti.size = len(data)
                tf.addfile(ti, io.BytesIO(data))
            tpayload = tbuf.getvalue()
            trel = {
                "tag_name": "v16.0.0",
                "assets": [{
                    "name": "topgrade.tar.gz",
                    "browser_download_url": "https://example.invalid/topgrade.tar.gz",
                    "digest": "sha256:" + hashlib.sha256(tpayload).hexdigest(),
                }],
            }
            tentry = {"name": "topgrade", "repo": "topgrade-rs/topgrade", "asset_pattern": "topgrade.tar.gz", "format": "tar.gz", "binaries": ["topgrade"]}
            with mock.patch("dot.releases._github_latest_release", return_value=trel), mock.patch("dot.releases.http_get_bytes", return_value=tpayload):
                self.assertEqual(install_github_binary_entry(tentry, local_bin, ctx), "v16.0.0")
            self.assertTrue((local_bin / "topgrade").is_file())


# ─── Engine, Atomic Sudo Write & CLI Safety ──────────────────────────────────


class EngineAndCLISafetyTests(_IsolatedEnvTestCase):
    def test_sudo_write_bytes_stages_atomically_and_cleans_up_on_failure(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            dst = root / "sudo_local"
            dst.write_bytes(b"original-content\n")
            ctx = Context(repo_root=root, current_os="macos", arch="arm64", home=root)

            # Success path: mktemp -> tee -> chmod -> mv -f (no mkdir when parent exists)
            seen = []

            def fake_ok(cmd, _ctx, **kwargs):
                seen.append(list(cmd))
                if cmd[2] == "mktemp":
                    return subprocess.CompletedProcess(cmd, 0, stdout=f"{root}/.sudo_local.dot-tmp.abc123\n", stderr="")
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

            with mock.patch("dot.engine.run_cmd", side_effect=fake_ok):
                sudo_write_bytes(ctx, dst, b"new-content\n", mode="0444")
            self.assertEqual([c[2] for c in seen], ["mktemp", "tee", "chmod", "mv"])

            # Failure during tee cleans up temp file and leaves original untouched
            seen.clear()

            def fake_fail(cmd, _ctx, **kwargs):
                seen.append(list(cmd))
                if cmd[2] == "mktemp":
                    return subprocess.CompletedProcess(cmd, 0, stdout=f"{root}/.sudo_local.dot-tmp.xyz789\n", stderr="")
                if cmd[2] == "tee":
                    raise RuntimeError("disk full")
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

            with mock.patch("dot.engine.run_cmd", side_effect=fake_fail), self.assertRaises(RuntimeError):
                sudo_write_bytes(ctx, dst, b"partial", mode="0444")
            self.assertEqual([c[2] for c in seen], ["mktemp", "tee", "rm"])
            self.assertEqual(dst.read_bytes(), b"original-content\n")

    def test_mid_run_reprobe_dependency_skip_and_best_effort_settlement(self) -> None:
        m = Manifest(
            modules={
                "a": ModuleSpec(name="a", os="both", kind="a", description=""),
                "b": ModuleSpec(name="b", os="both", kind="b", description="", depends=("a",)),
                "c": ModuleSpec(name="c", os="both", kind="c", description=""),
                "d": ModuleSpec(name="d", os="both", kind="d", description=""),
            },
            groups={},
            module_order=("a", "b", "c", "d"),
        )
        ctx = Context(repo_root=REPO_ROOT, current_os="macos", arch="arm64", home=REPO_ROOT)

        class FailA(ModuleHandler):
            def probe(self, _ctx, spec):
                return [Change(spec.name, "x", MISSING)]
            def apply(self, _ctx, spec, changes):
                return ModuleResult(module=spec.name, ok=False, errors=["boom"], reprobe_downstream=True)

        class DepB(ModuleHandler):
            def probe(self, _ctx, spec):
                return [Change(spec.name, "y", MISSING)]
            def apply(self, _ctx, spec, changes):
                raise AssertionError("DepB should have been skipped")

        class ProbeCrashC(ModuleHandler):
            def __init__(self) -> None:
                self.calls = 0
            def probe(self, _ctx, spec):
                self.calls += 1
                if self.calls > 1:
                    raise RuntimeError("transient probe failure")
                return [Change(spec.name, "z", MISSING)]
            def apply(self, _ctx, spec, changes):
                return ModuleResult(module=spec.name, ok=True, applied=1)

        class BestEffortDeferredD(ModuleHandler):
            best_effort = True
            def probe(self, _ctx, spec):
                return [Change(spec.name, "mas", DEFERRED, detail="mas missing")]
            def apply(self, _ctx, spec, changes):
                raise AssertionError("should not apply deferred")

        handlers: dict = {"a": FailA(), "b": DepB(), "c": ProbeCrashC(), "d": BestEffortDeferredD()}
        initial = {n: handlers[n].probe(ctx, m.modules[n]) for n in ("a", "b", "c", "d")}
        results, _ = execute_apply(ctx, m, ["a", "b", "c", "d"], initial, handlers)

        by_mod = {r.module: r for r in results}
        self.assertFalse(by_mod["a"].ok)
        self.assertTrue(by_mod["b"].skipped)
        self.assertFalse(by_mod["c"].ok)
        self.assertIn("mid-run re-probe failed", by_mod["c"].errors[0])
        self.assertTrue(by_mod["d"].ok)
        self.assertEqual(by_mod["d"].warnings, ["mas missing"])

    def test_post_apply_verification_flags_unresolved_required_deferral(self) -> None:
        m = Manifest(
            modules={"x": ModuleSpec(name="x", os="both", kind="x", description="")},
            groups={},
            module_order=("x",),
        )
        ctx = Context(repo_root=REPO_ROOT, current_os="linux", arch="x86_64", home=REPO_ROOT)

        class PartialHandler(ModuleHandler):
            def __init__(self) -> None:
                self.applied = False
            def probe(self, _ctx, spec):
                return [
                    Change(spec.name, "pkg1", SYNCED if self.applied else MISSING),
                    Change(spec.name, "pkg2", DEFERRED, detail="requires linux-repos"),
                ]
            def apply(self, _ctx, spec, changes):
                self.applied = True
                return ModuleResult(module=spec.name, ok=True, applied=len(changes))

        h = PartialHandler()
        initial = {"x": h.probe(ctx, m.modules["x"])}
        _, post_drift = execute_apply(ctx, m, ["x"], initial, {"x": h})
        self.assertIn("x", post_drift)
        self.assertEqual(post_drift["x"][0].status, DEFERRED)

    def test_deferred_only_apply_fails_for_required_and_warns_for_best_effort(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            ctx = Context(repo_root=REPO_ROOT, current_os="macos", arch="arm64", home=home, assume_yes=False)
            m = load_manifest(REPO_ROOT, "macos")

            class RequiredDeferred(ModuleHandler):
                def probe(self, _ctx, spec):
                    return [Change(spec.name, "tool", DEFERRED, detail="run brew first", requires_sudo=True)]
                def apply(self, _ctx, spec, changes):
                    raise AssertionError("apply should not run")

            class BestEffortDeferred(ModuleHandler):
                best_effort = True
                def probe(self, _ctx, spec):
                    return [Change(spec.name, "mas", DEFERRED, detail="run brew first", requires_sudo=True)]
                def apply(self, _ctx, spec, changes):
                    raise AssertionError("apply should not run")

            with mock.patch("dot.cli._confirm", side_effect=AssertionError("must not prompt")):
                self.assertEqual(_cmd_apply(ctx, m, ["duti"], {"duti": RequiredDeferred()}), 1)
                self.assertEqual(_cmd_apply(ctx, m, ["mas"], {"mas": BestEffortDeferred()}), 0)

    def test_mid_run_reprobe_preserves_approved_symlink_identity(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "packages.toml").write_text(
                'apt = []\n[local_bin_symlinks]\nfd = "/usr/bin/fdfind"\n',
                encoding="utf-8",
            )
            ctx = Context(repo_root=root, current_os="linux", arch="x86_64", home=root)
            m = Manifest(
                modules={
                    "repos": ModuleSpec(name="repos", os="linux", kind="repos", description=""),
                    "linux-apt": ModuleSpec(
                        name="linux-apt",
                        os="linux",
                        kind="linux-apt",
                        description="",
                        file="packages.toml",
                        after=("repos",),
                    ),
                },
                groups={},
                module_order=("repos", "linux-apt"),
            )
            fd_dst = root / ".local" / "bin" / "fd"

            class TriggerRepos(ModuleHandler):
                def probe(self, _ctx, spec):
                    return [Change(spec.name, "repo:x", MISSING)]
                def apply(self, _ctx, spec, changes):
                    # Simulate a file appearing at ~/.local/bin/fd AFTER confirmation!
                    fd_dst.parent.mkdir(parents=True, exist_ok=True)
                    fd_dst.write_text("user-file-appeared-mid-run\n", encoding="utf-8")
                    return ModuleResult(module=spec.name, ok=True, applied=1, reprobe_downstream=True)

            handlers: dict = {"repos": TriggerRepos(), "linux-apt": LinuxAptHandler()}
            with mock.patch("dot.linux._installed_dpkg_set", return_value=set()):
                initial = {
                    "repos": handlers["repos"].probe(ctx, m.modules["repos"]),
                    "linux-apt": handlers["linux-apt"].probe(ctx, m.modules["linux-apt"]),
                }
                self.assertEqual(initial["linux-apt"][0].status, MISSING)
                results, _ = execute_apply(ctx, m, ["repos", "linux-apt"], initial, handlers)

            apt_res = next(r for r in results if r.module == "linux-apt")
            self.assertFalse(apt_res.ok)
            self.assertEqual(fd_dst.read_text(encoding="utf-8"), "user-file-appeared-mid-run\n")
            self.assertFalse((ctx.state_dir / "backups").exists())

    def test_optional_mas_sudo_never_blocks_unprivileged_work(self) -> None:
        m = load_manifest(REPO_ROOT, "macos")
        handlers = build_handlers()

        # 1. Missing shell link + deferred MAS (without brew in plan) -> NO sudo needed at all
        plan_deferred = {
            "shell": [Change("shell", "~/.bashrc", MISSING)],
            "mas": [Change("mas", "mas", DEFERRED, requires_sudo=True)],
        }
        self.assertEqual(plan_sudo_need(plan_deferred, m, handlers), (False, False))

        # 2. Missing shell link + actionable MAS -> optional-only sudo; failed sudo warns and still applies shell!
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            ctx = Context(repo_root=REPO_ROOT, current_os="macos", arch="arm64", home=home, assume_yes=True)
            applied_shell: list = []

            class FakeShell(ModuleHandler):
                def __init__(self) -> None:
                    self.done = False
                def probe(self, _ctx, spec):
                    return [Change(spec.name, "~/.bashrc", SYNCED if self.done else MISSING)]
                def apply(self, _ctx, spec, changes):
                    self.done = True
                    applied_shell.append(True)
                    return ModuleResult(module=spec.name, ok=True, applied=1)

            class FakeMas(ModuleHandler):
                best_effort = True
                def probe(self, _ctx, spec):
                    return [Change(spec.name, "Amphetamine", MISSING, requires_sudo=True)]
                def apply(self, _ctx, spec, changes):
                    return ModuleResult(module=spec.name, ok=False, errors=["sudo unavailable"])

            fake_handlers = {**handlers, "links": FakeShell(), "mas": FakeMas()}
            with mock.patch("dot.cli.SudoSession.prime", return_value=False):
                rc = _cmd_apply(ctx, m, ["shell", "mas"], fake_handlers)
            self.assertEqual(rc, 0)
            self.assertEqual(applied_shell, [True])

    def test_cleanup_deduplicates_repeated_targets(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            ctx = Context(repo_root=REPO_ROOT, current_os="macos", arch="arm64", home=home, assume_yes=True)
            m = load_manifest(REPO_ROOT, "macos")
            logs = ctx.state_dir / "logs"
            logs.mkdir(parents=True)
            for idx in range(7):
                p = logs / f"2026122{idx}-120000-100.log"
                p.write_text("log\n", encoding="utf-8")
                os.utime(str(p), (1_700_000_000 + idx, 1_700_000_000 + idx))
            self.assertEqual(_cmd_cleanup(ctx, m, ["state", "state"]), 0)
            self.assertEqual(len(list(logs.iterdir())), 5)

    def test_cleanup_refuses_apt_mas_cross_os_brew_and_symlinked_state_dir(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            ctx_mac = Context(repo_root=REPO_ROOT, current_os="macos", arch="arm64", home=home)
            m_mac = load_manifest(REPO_ROOT, "macos")
            self.assertEqual(_cmd_cleanup(ctx_mac, m_mac, ["apt"]), 2)
            self.assertEqual(_cmd_cleanup(ctx_mac, m_mac, ["mas"]), 2)

            ctx_lin = Context(repo_root=REPO_ROOT, current_os="linux", arch="x86_64", home=home)
            m_lin = load_manifest(REPO_ROOT, "linux")
            self.assertEqual(_cmd_cleanup(ctx_lin, m_lin, ["brew"]), 2)

            state = home / "state"
            state.mkdir()
            os.symlink("/tmp", str(state / "backups"))
            with self.assertRaises(RuntimeError):
                collect_cleanup_state_entries(state)

            # VS Code cleanup reports uninstall failure to stderr
            p_bin = mock.patch("dot.cleanup.find_vscode_bin", return_value="/usr/bin/code")
            p_probe = mock.patch.object(
                VscodeExtHandler,
                "probe",
                return_value=[Change("vscode-ext", "evil.ext", UNTRACKED)],
            )
            with p_bin, p_probe:
                act = plan_vscode_cleanup(ctx_mac, m_mac)
            self.assertIsNotNone(act)
            assert act is not None
            with mock.patch(
                "dot.cleanup.run_cmd",
                return_value=subprocess.CompletedProcess([], 1, stdout="", stderr="cannot uninstall"),
            ):
                err_buf = io.StringIO()
                with mock.patch("sys.stderr", err_buf):
                    self.assertEqual(act.run(), 1)
            self.assertIn("cannot uninstall", err_buf.getvalue())

    def test_print_plan_indents_conflict_paths_under_arrow(self) -> None:
        from dot.cli import _print_plan

        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            repo = home / "dotfiles"
            repo.mkdir()
            (repo / ".bashrc").write_text("desired\n", encoding="utf-8")
            (home / ".bashrc").write_text("local\n", encoding="utf-8")
            ctx = Context(repo_root=repo, current_os="macos", arch="arm64", home=home)
            spec = ModuleSpec(
                name="shell",
                os="both",
                kind="links",
                description="shell",
                links=(LinkSpec(src=".bashrc", dst="~/.bashrc"),),
            )
            changes = LinksHandler().probe(ctx, spec)
            buf = io.StringIO()
            with mock.patch("sys.stdout", buf):
                _print_plan({"shell": changes})
            lines = [ln for ln in buf.getvalue().splitlines() if ln.strip()]
            first, second = lines[1], lines[2]
            self.assertIn("existing file -> will be backed up", first)
            self.assertIn("new link      -> ~/dotfiles/.bashrc", second)
            self.assertEqual(first.index("existing file"), second.index("new link"))
            self.assertEqual(first.index("->"), second.index("->"))

    def test_vscode_ext_exempts_managed_local_dot_theme_case_insensitively(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            repo = home / "dotfiles"
            (repo / "vscode").mkdir(parents=True)
            (repo / "vscode" / "Codefile").write_text("ms-python.python\n", encoding="utf-8")
            spec = ModuleSpec(
                name="vscode-ext",
                os="both",
                kind="vscode-ext",
                description="vscode extensions",
                file="vscode/Codefile",
            )
            ctx = Context(repo_root=repo, current_os="macos", arch="arm64", home=home)
            installed_out = "ms-python.python\nDot.Dot-Theme\nevil.ext\n"
            p_bin = mock.patch("dot.packages.find_vscode_bin", return_value="/usr/bin/code")
            p_run = mock.patch(
                "dot.packages.run_cmd",
                return_value=subprocess.CompletedProcess([], 0, stdout=installed_out, stderr=""),
            )
            with p_bin, p_run:
                changes = VscodeExtHandler().probe(ctx, spec)
            by_item = {c.item: c.status for c in changes}
            self.assertEqual(by_item.get("ms-python.python"), SYNCED)
            self.assertNotIn("Dot.Dot-Theme", by_item)
            self.assertNotIn("dot.dot-theme", by_item)
            self.assertEqual(by_item.get("evil.ext"), UNTRACKED)

            # Verify cleanup inherits the exclusion while still flagging evil.ext
            m = load_manifest(REPO_ROOT, "macos")
            with mock.patch("dot.cleanup.find_vscode_bin", return_value="/usr/bin/code"), mock.patch.object(VscodeExtHandler, "probe", return_value=changes):
                act = plan_vscode_cleanup(ctx, m)
            self.assertIsNotNone(act)
            assert act is not None
            self.assertEqual(act.items, ("evil.ext",))

    def test_duti_handler_supports_extensions_and_utis(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            (repo / "Dutifile").write_text(
                "dev.zed.Zed py editor\ncom.sarensx.MacPacker public.zip-archive all\n",
                encoding="utf-8",
            )
            ctx = Context(repo_root=repo, current_os="macos", arch="arm64", home=repo)
            spec = ModuleSpec(name="duti", os="macos", kind="duti", description="duti", file="Dutifile", opt_in=True)

            probe_cmds: list[list[str]] = []
            apply_cmds: list[list[str]] = []

            def fake_probe(cmd, _ctx, **kwargs):
                probe_cmds.append(list(cmd))
                if cmd[1:] == ["-x", "py"]:
                    return subprocess.CompletedProcess(cmd, 0, stdout="Sublime\n/Applications/Sublime.app\ncom.sublimetext.4\n", stderr="")
                if cmd[1:] == ["-d", "public.zip-archive"]:
                    return subprocess.CompletedProcess(cmd, 0, stdout="com.apple.archiveutility\n", stderr="")
                raise AssertionError(f"Unexpected probe cmd: {cmd}")

            def fake_apply(cmd, _ctx, **kwargs):
                apply_cmds.append(list(cmd))
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

            h = DutiHandler()
            with mock.patch.object(ctx, "which_brew_tool", return_value="/opt/homebrew/bin/duti"), mock.patch("dot.macos.scan_installed_bundle_ids", return_value={"dev.zed.zed", "com.sarensx.macpacker"}):
                with mock.patch("dot.macos.run_cmd", side_effect=fake_probe):
                    changes = h.probe(ctx, spec)
                with mock.patch("dot.macos.run_cmd", side_effect=fake_apply):
                    res = h.apply(ctx, spec, [c for c in changes if c.actionable])

            self.assertTrue(res.ok)
            self.assertEqual([c.item for c in changes], [".py", "public.zip-archive"])
            self.assertEqual(probe_cmds, [["/opt/homebrew/bin/duti", "-x", "py"], ["/opt/homebrew/bin/duti", "-d", "public.zip-archive"]])
            self.assertEqual(
                apply_cmds,
                [
                    ["/opt/homebrew/bin/duti", "-s", "dev.zed.Zed", ".py", "editor"],
                    ["/opt/homebrew/bin/duti", "-s", "com.sarensx.MacPacker", "public.zip-archive", "all"],
                ],
            )

    def test_bin_dot_symlink_and_no_arg_help_returns_zero(self) -> None:
        from dot.cli import main as dot_main

        bin_dot = REPO_ROOT / "bin" / "dot"
        self.assertTrue(bin_dot.is_symlink())
        self.assertEqual(os.readlink(str(bin_dot)), "../dot")
        self.assertEqual(bin_dot.resolve(), (REPO_ROOT / "dot").resolve())
        self.assertTrue(os.access(str(bin_dot), os.X_OK))

        buf = io.StringIO()
        with mock.patch("sys.stdout", buf):
            rc = dot_main([])
        self.assertEqual(rc, 0)
        out = buf.getvalue()
        self.assertIn("dot <command> [targets...] [flags]", out)
        self.assertIn("Targets (", out)
        self.assertIn("Quick Health Check:", out)
        self.assertIn("dot doctor", out)
        self.assertNotIn("{list,diff,apply", out)


class BatchBAuditRegressionTests(unittest.TestCase):
    def test_manifest_all_sources_exist_and_match_type_both_oses(self) -> None:
        for os_name in ("macos", "linux"):
            m = load_manifest(REPO_ROOT, os_name)
            for mod in m.modules.values():
                if mod.file:
                    self.assertTrue((REPO_ROOT / mod.file).is_file(), f"{os_name} {mod.name}.file missing: {mod.file}")
                if mod.test_file:
                    self.assertTrue(
                        (REPO_ROOT / mod.test_file).is_file(),
                        f"{os_name} {mod.name}.test_file missing: {mod.test_file}",
                    )
                for lk in mod.links:
                    if lk.mode == "external":
                        continue
                    src = REPO_ROOT / lk.src
                    self.assertTrue(src.exists(), f"{os_name} {mod.name} missing link src: {lk.src}")
                    if lk.mode == "dir":
                        self.assertTrue(src.is_dir(), f"{os_name} {mod.name} expected dir: {lk.src}")
                    else:
                        self.assertTrue(src.is_file(), f"{os_name} {mod.name} expected file: {lk.src}")

    def test_os_scoped_module_link_and_dir_mode_and_type_validation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            (repo / "mac.cfg").write_text("x\n", encoding="utf-8")
            (repo / "manifest.toml").write_text(
                '[modules.maconly]\nos = "macos"\nkind = "links"\n'
                'links = [{ src = "mac.cfg", dst_macos = "~/Library/mac.cfg" }]\n',
                encoding="utf-8",
            )
            # Loading on linux must not fail on macOS-only module's dst_macos
            m_lin = load_manifest(repo, "linux")
            self.assertEqual(m_lin.modules["maconly"].links, ())

            # dir_mode > 0777 rejected
            (repo / "manifest.toml").write_text(
                '[modules.bad]\nos = "both"\nkind = "links"\n'
                'links = [{ src = "mac.cfg", dst = "~/.cfg", dir_mode = "2700" }]\n',
                encoding="utf-8",
            )
            with self.assertRaises(ConfigError):
                load_manifest(repo, "macos")

            # mode="dir" on regular file rejected in LinksHandler.probe
            ctx = Context(repo_root=repo, current_os="macos", arch="arm64", home=repo)
            spec = ModuleSpec(
                name="bad",
                os="both",
                kind="links",
                description="",
                links=(LinkSpec(src="mac.cfg", dst="~/.cfg", mode="dir"),),
            )
            with self.assertRaises(ConfigError):
                LinksHandler().probe(ctx, spec)

    def test_dock_and_defaults_probe_validation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            (home / "App.app").mkdir()
            (home / "Docs").mkdir()
            (home / "dock.toml").write_text(
                f'apps = ["{home / "App.app"}", "{home / "Missing.app"}"]\n'
                f'[[folders]]\npath = "{home / "Docs"}"\nview = "bogus"\n',
                encoding="utf-8",
            )
            ctx = Context(repo_root=home, current_os="macos", arch="arm64", home=home)
            dspec = ModuleSpec(name="dock", os="macos", kind="dock", description="", file="dock.toml")
            with self.assertRaises(ConfigError):
                DockHandler().probe(ctx, dspec)

            # Valid view + missing app discloses SKIPPED instead of silent drop
            (home / "dock.toml").write_text(
                f'apps = ["{home / "App.app"}", "{home / "Missing.app"}"]\n'
                f'[[folders]]\npath = "{home / "Docs"}"\nview = "list"\ndisplay = "folder"\nsort = "name"\n',
                encoding="utf-8",
            )
            p_du = mock.patch.object(ctx, "which_brew_tool", return_value="/opt/homebrew/bin/dockutil")
            p_live = mock.patch("dot.macos._read_live_dock", return_value=([], []))
            with p_du, p_live:
                changes = DockHandler().probe(ctx, dspec)
            by_item = {c.item: c.status for c in changes}
            self.assertEqual(by_item["dock-layout"], DRIFTED)
            self.assertEqual(by_item[f"app:{home / 'Missing.app'}"], SKIPPED)

            # DefaultsHandler rejects unknown top-level scope and nested table values in probe()
            (home / "bad_scope.toml").write_text("[User.NSGlobalDomain]\nFoo = true\n", encoding="utf-8")
            with self.assertRaises(ConfigError):
                DefaultsHandler().probe(
                    ctx, ModuleSpec(name="defaults", os="macos", kind="defaults", description="", file="bad_scope.toml")
                )

            (home / "bad_val.toml").write_text("[user.NSGlobalDomain]\nNested = { a = 1 }\n", encoding="utf-8")
            with mock.patch("dot.macos._export_domain_plist", return_value={}), self.assertRaises(ConfigError):
                DefaultsHandler().probe(
                    ctx, ModuleSpec(name="defaults", os="macos", kind="defaults", description="", file="bad_val.toml")
                )

    def test_plan_sudo_need_and_brew_formula_no_sudo(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            (repo / "Brewfile").write_text("tap 'homebrew/core'\nbrew 'jq'\ncask 'ghostty'\n", encoding="utf-8")
            ctx = Context(repo_root=repo, current_os="macos", arch="arm64", home=repo)
            spec = ModuleSpec(name="brew", os="macos", kind="brew", description="", file="Brewfile")
            p_brew = mock.patch.object(ctx, "which_brew_tool", return_value="/opt/homebrew/bin/brew")
            p_run = mock.patch(
                "dot.packages.run_cmd",
                return_value=subprocess.CompletedProcess([], 0, stdout="", stderr=""),
            )
            with p_brew, p_run:
                changes = BrewHandler().probe(ctx, spec)
            sudo_by_item = {c.item: c.requires_sudo for c in changes}
            self.assertFalse(sudo_by_item["tap:homebrew/core"])
            self.assertFalse(sudo_by_item["brew:jq"])
            self.assertTrue(sudo_by_item["cask:ghostty"])

            # Unresolvable DEFERRED required module without predecessor in plan does not demand sudo
            m = load_manifest(REPO_ROOT, "macos")
            handlers = build_handlers()
            plan = {"login-shell": [Change("login-shell", "login-shell", DEFERRED, requires_sudo=True)]}
            req, opt = plan_sudo_need(plan, m, handlers)
            self.assertFalse(req)
            self.assertFalse(opt)

    def test_linux_repos_key_sha256_and_disabled_flatpak_remote(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            key_bytes = b"binary-gpg-keyring-bytes"
            good_sha = hashlib.sha256(key_bytes).hexdigest()
            kr_path = home / "demo.gpg"
            src_path = home / "demo.sources"
            (home / "packages.toml").write_text(
                "[[deb822_repos]]\n"
                'name = "demo"\n'
                'key_url = "https://example.com/demo.gpg"\n'
                f'key_sha256 = "{good_sha}"\n'
                f'keyring = "{kr_path}"\n'
                f'sources_file = "{src_path}"\n'
                'uris = "https://example.com/deb"\n'
                'suites = "stable"\n'
                'components = "main"\n',
                encoding="utf-8",
            )
            ctx = Context(repo_root=home, current_os="linux", arch="x86_64", home=home)
            spec = ModuleSpec(name="linux-repos", os="linux", kind="linux-repos", description="", file="packages.toml")
            h = LinuxReposHandler()

            # Wrong downloaded key fails SHA-256 verification
            changes = h.probe(ctx, spec)
            with mock.patch("dot.linux.http_get_bytes", return_value=b"tampered"):
                res_bad = h.apply(ctx, spec, [c for c in changes if c.actionable])
            self.assertFalse(res_bad.ok)
            self.assertIn("SHA-256 mismatch", res_bad.errors[0])

            # Disabled flatpak remote triggers `remote-modify --user --enable`
            (home / "desktop.toml").write_text(
                '[flatpak]\nremote_name = "flathub"\nremote_url = "https://dl.flathub.org/repo/flathub.flatpakrepo"\napps = []\n',
                encoding="utf-8",
            )
            dspec = ModuleSpec(name="linux-desktop", os="linux", kind="linux-desktop", description="", file="desktop.toml")
            seen_fp: list[list[str]] = []
            enabled = {"flathub": False}

            def fake_fp(cmd, _ctx, **_kw):
                seen_fp.append(list(cmd))
                if cmd[0] == "dpkg-query":
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
                if cmd[1:3] == ["remotes", "--user"]:
                    return subprocess.CompletedProcess(cmd, 0, stdout="flathub\n" if enabled["flathub"] else "", stderr="")
                if cmd[1:3] == ["list", "--user"]:
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
                if cmd[1] == "remote-add":
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
                if cmd[1] == "remote-modify":
                    enabled["flathub"] = True
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
                raise AssertionError(f"Unexpected cmd: {cmd}")

            p_w = mock.patch.object(ctx, "which", side_effect=lambda b, _d=(): "/usr/bin/flatpak" if b == "flatpak" else None)
            p_r = mock.patch("dot.linux.run_cmd", side_effect=fake_fp)
            with p_w, p_r:
                dh = LinuxDesktopHandler()
                d_changes = dh.probe(ctx, dspec)
                d_res = dh.apply(ctx, dspec, [c for c in d_changes if c.actionable])
            self.assertTrue(d_res.ok)
            self.assertIn(["/usr/bin/flatpak", "remote-modify", "--user", "--enable", "flathub"], seen_fp)

    def test_doctor_ignores_commented_nopasswd_and_flags_icloud_dropbox(self) -> None:
        from dot.cli import _cmd_doctor

        with tempfile.TemporaryDirectory() as td:
            fake_sudoers = Path(td) / "sudoers.d"
            fake_sudoers.mkdir()
            (fake_sudoers / "sample").write_text("# NOPASSWD comment only\n", encoding="utf-8")
            icloud_repo = Path(td) / "Mobile Documents" / "dotfiles"
            icloud_repo.mkdir(parents=True)
            ctx = Context(repo_root=icloud_repo, current_os="linux", arch="x86_64", home=Path(td))

            buf = io.StringIO()
            orig_path = Path

            def fake_path(p, *args):
                if str(p) == "/etc/sudoers.d":
                    return fake_sudoers
                return orig_path(p, *args)

            p_p = mock.patch("dot.cli.Path", side_effect=fake_path)
            p_w = mock.patch.object(ctx, "which", return_value=None)
            p_out = mock.patch("sys.stdout", buf)
            with p_p, p_w, p_out:
                rc = _cmd_doctor(ctx)
            out = buf.getvalue()
            self.assertEqual(rc, 1)
            self.assertIn("No leftover NOPASSWD sudoers drop-ins", out)
            self.assertIn("cloud storage", out)

    def test_gate_b_polish_download_cap_archive_disambiguation_dock_and_doctor_perms(self) -> None:
        from dot.cli import _cmd_doctor
        from dot.releases import _extract_binaries_from_bytes

        # 1. http_get_bytes rejects oversized payloads
        class _BigResp:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return None

            def read(self, n: int = -1):
                return b"x" * (n if n > 0 else 100)

        with mock.patch("dot.releases._HTTPS_OPENER.open", return_value=_BigResp()), self.assertRaises(RuntimeError):
            http_get_bytes("https://example.com/big.bin", max_bytes=16)

        # 2. _extract_binaries_from_bytes disambiguates exec vs multiple non-exec regardless of order
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tf:
            for name, payload, mode in (
                ("completions/tool", b"comp1", 0o644),
                ("docs/tool", b"doc2", 0o644),
                ("bin/tool", b"ELF-BIN", 0o755),
            ):
                ti = tarfile.TarInfo(name=name)
                ti.size = len(payload)
                ti.mode = mode
                tf.addfile(ti, io.BytesIO(payload))
        out_bins = _extract_binaries_from_bytes(buf.getvalue(), "tar.gz", ["tool"], "demo/repo")
        self.assertEqual(out_bins["tool"], b"ELF-BIN")

        # Ambiguous double-executable archive raises RuntimeError
        buf2 = io.BytesIO()
        with tarfile.open(fileobj=buf2, mode="w:gz") as tf:
            for name in ("a/tool", "b/tool"):
                ti = tarfile.TarInfo(name=name)
                ti.size = 3
                ti.mode = 0o755
                tf.addfile(ti, io.BytesIO(b"bin"))
        with self.assertRaises(RuntimeError):
            _extract_binaries_from_bytes(buf2.getvalue(), "tar.gz", ["tool"], "demo/repo")

        # 3. DockHandler.apply ignores SKIPPED items when passed raw probe output
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            ctx = Context(repo_root=home, current_os="macos", arch="arm64", home=home)
            dspec = ModuleSpec(name="dock", os="macos", kind="dock", description="", file="dock.toml")
            with mock.patch.object(ctx, "which_brew_tool", return_value="/opt/homebrew/bin/dockutil"):
                res_noop = DockHandler().apply(ctx, dspec, [Change("dock", "app:/Missing.app", SKIPPED)])
            self.assertTrue(res_noop.ok)
            self.assertEqual(res_noop.applied, 0)

        # 4. _cmd_doctor reports unreadable /etc/sudoers.d as info instead of false green check
        with tempfile.TemporaryDirectory() as td:
            ctx = Context(repo_root=Path(td), current_os="linux", arch="x86_64", home=Path(td))
            fake_dir = mock.MagicMock()
            fake_dir.is_dir.return_value = True
            fake_dir.iterdir.side_effect = PermissionError("denied")
            fake_dir.__str__ = lambda _s: "/etc/sudoers.d"
            orig_path = Path
            out_buf = io.StringIO()
            p_p = mock.patch("dot.cli.Path", side_effect=lambda p, *a: fake_dir if str(p) == "/etc/sudoers.d" else orig_path(p, *a))
            p_w = mock.patch.object(ctx, "which", return_value=None)
            with p_p, p_w, mock.patch("sys.stdout", out_buf):
                rc = _cmd_doctor(ctx)
            self.assertEqual(rc, 0)
            self.assertIn("not readable without sudo", out_buf.getvalue())


if __name__ == "__main__":
    unittest.main()
