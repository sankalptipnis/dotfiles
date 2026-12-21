"""Stdlib unittest suite for ./dot (runs under Python 3.9 and Homebrew Python 3.13+)."""

from __future__ import annotations

import base64
import errno
import hashlib
import io
import os
import stat
import subprocess
import sys
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
LIB_DIR = REPO_ROOT / "lib"
if str(LIB_DIR) not in sys.path:
    sys.path.insert(0, str(LIB_DIR))

from dot.cleanup import collect_cleanup_state_entries, plan_brew_cleanup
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
    resolve_targets,
)
from dot.files import LinksHandler, _restore_backup, backup_destination, execute_unlink, plan_unlink
from dot.linux import LinuxDesktopHandler, dearmor_pgp_key, format_deb822_sources
from dot.macos import (
    DefaultsHandler,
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
    _swap_staged_directory,
    install_github_binary_entry,
    safe_extract_tar,
    safe_extract_zip,
    update_all_linux_binaries,
    verify_sha256_bytes,
)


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
        self.assertEqual(len(m_mac.modules["t3"].links), 5)

    def test_dag_ordering_macos(self) -> None:
        m = load_manifest(REPO_ROOT, "macos")
        order, doms = resolve_targets(m, ["all"], "macos")
        self.assertEqual(doms, set())
        self.assertLess(order.index("shell"), order.index("brew"))
        self.assertLess(order.index("brew"), order.index("mas"))
        self.assertLess(order.index("brew"), order.index("dock"))
        self.assertLess(order.index("defaults"), order.index("dock"))
        self.assertLess(order.index("mas"), order.index("dock"))
        self.assertLess(order.index("brew"), order.index("duti"))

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

    def test_wrong_os_module_rejected(self) -> None:
        m = load_manifest(REPO_ROOT, "linux")
        with self.assertRaises(ConfigError):
            resolve_targets(m, ["brew"], "linux")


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

    def test_file_dir_external_drifted_toctou_and_safe_unlink(self) -> None:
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

        # Atomic replacement of DRIFTED symlink
        dst = self.home / ".config" / "foo.conf"
        os.unlink(str(dst))
        os.symlink(str(self.repo / "bar.conf"), str(dst))
        plan3 = h.probe(ctx, spec)
        self.assertEqual(plan3[0].status, DRIFTED)
        res3 = h.apply(ctx, spec, [plan3[0]])
        self.assertTrue(res3.ok)
        self.assertEqual(os.readlink(str(dst)), str((self.repo / "foo.conf").resolve()))

        # TOCTOU regression: DRIFTED symlink replaced by a regular file before apply must NOT be overwritten
        os.unlink(str(dst))
        os.symlink(str(self.repo / "bar.conf"), str(dst))
        drifted_plan = h.probe(ctx, spec)
        self.assertEqual(drifted_plan[0].status, DRIFTED)
        os.unlink(str(dst))
        dst.write_text("user-saved-file\n", encoding="utf-8")
        res_toctou = h.apply(ctx, spec, [drifted_plan[0]])
        self.assertFalse(res_toctou.ok)
        self.assertEqual(dst.read_text(encoding="utf-8"), "user-saved-file\n")

        # Restore link for unlink TOCTOU check
        os.unlink(str(dst))
        os.symlink(str(self.repo / "foo.conf"), str(dst))
        removable = plan_unlink(ctx, [spec])
        self.assertEqual(len(removable), 3)
        os.unlink(str(removable[0].dst))
        removable[0].dst.write_text("user created file!\n", encoding="utf-8")
        with self.assertRaises(OSError):
            execute_unlink(removable[0])
        self.assertTrue(removable[0].dst.is_file())
        execute_unlink(removable[1])
        execute_unlink(removable[2])
        self.assertFalse(removable[1].dst.is_symlink())
        self.assertFalse(removable[2].dst.is_symlink())

    def test_conflict_backup_collision_symlinked_root_exdev_and_rollback(self) -> None:
        dst = self.home / ".foo.conf"
        dst.write_text("old = false\n", encoding="utf-8")
        spec = ModuleSpec(
            name="demo",
            os="both",
            kind="links",
            description="demo",
            links=(LinkSpec(src="foo.conf", dst="~/.foo.conf"),),
        )
        ctx = self._ctx(patch=True)
        h = LinksHandler()

        plan = h.probe(ctx, spec)
        self.assertEqual(plan[0].status, CONFLICT)
        self.assertIn("-old = false", plan[0].patch)
        self.assertIn("+desired = true", plan[0].patch)

        with mock.patch("dot.files.os.rename", side_effect=OSError(errno.EXDEV, "Cross-device link")):
            res = h.apply(ctx, spec, plan)
        self.assertTrue(res.ok)
        self.assertEqual(os.stat(str(ctx.state_dir / "backups")).st_mode & 0o777, 0o700)

        os.unlink(str(dst))
        dst.write_text("second = true\n", encoding="utf-8")
        b2 = backup_destination(ctx, dst)
        self.assertTrue(b2.name.endswith(".1"))

        dst.write_text("newly-created\n", encoding="utf-8")
        _restore_backup(b2, dst)
        self.assertEqual(dst.read_text(encoding="utf-8"), "newly-created\n")
        self.assertTrue(b2.exists())

        # Symlinked backups root must be rejected
        ctx2 = Context(repo_root=self.repo, current_os="macos", arch="arm64", home=self.root / "home2")
        (self.root / "home2").mkdir()
        ctx2.state_dir.mkdir(parents=True)
        os.symlink("/tmp", str(ctx2.state_dir / "backups"))
        victim = self.root / "home2" / "x"
        victim.write_text("data\n", encoding="utf-8")
        with self.assertRaises(OSError):
            backup_destination(ctx2, victim)

    def test_file_lock_blocks_second_holder(self) -> None:
        lock_path = self.root / "dot.lock"
        with FileLock(lock_path):
            with self.assertRaises(RuntimeError):
                with FileLock(lock_path):
                    pass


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

            with mock.patch.object(ctx, "which_brew_tool", return_value="/opt/homebrew/bin/brew"):
                with mock.patch("dot.packages.run_cmd", side_effect=fake_run):
                    changes = BrewHandler().probe(ctx, spec)

            by_item = {c.item: c.status for c in changes}
            self.assertEqual(by_item["brew:xz"], SYNCED)
            self.assertEqual(by_item["cask:nikitabobko/tap/aerospace"], SYNCED)
            self.assertEqual(by_item["tap:nikitabobko/tap"], SYNCED)
            self.assertEqual(by_item["brew:extra-cli"], UNTRACKED)
            self.assertEqual(by_item["cask:extra-app"], UNTRACKED)

    def test_brew_cleanup_preview_parser_and_rc1_empty_stdout_error(self) -> None:
        parsed = parse_brew_cleanup_preview("Would uninstall formulae:\nack\nRun `brew bundle cleanup --force` to make these changes.\n")
        self.assertEqual(parsed, ["ack"])

        ctx = Context(repo_root=REPO_ROOT, current_os="macos", arch="arm64", home=REPO_ROOT)
        m = load_manifest(REPO_ROOT, "macos")
        with mock.patch.object(ctx, "which_brew_tool", return_value="/opt/homebrew/bin/brew"):
            with mock.patch(
                "dot.cleanup.run_cmd",
                return_value=subprocess.CompletedProcess([], 1, stdout="", stderr="Syntax error in Brewfile"),
            ):
                with self.assertRaises(RuntimeError):
                    plan_brew_cleanup(ctx, m)

    def test_test_mode_skips_absent_mas_and_code(self) -> None:
        ctx = Context(repo_root=REPO_ROOT, current_os="macos", arch="arm64", home=REPO_ROOT, test_mode=True)
        m = load_manifest(REPO_ROOT, "macos")
        with mock.patch.object(ctx, "which", return_value=None):
            mas_ch = MasHandler().probe(ctx, m.modules["mas"])
            code_ch = VscodeExtHandler().probe(ctx, m.modules["vscode-ext"])
        self.assertEqual(mas_ch[0].status, SKIPPED)
        self.assertEqual(code_ch[0].status, SKIPPED)


class MacOSHelpersTests(_IsolatedEnvTestCase):
    def test_defaults_equal_tolerances(self) -> None:
        home = Path("/Users/alice")
        self.assertTrue(defaults_equal(0, False, home=home))
        self.assertTrue(defaults_equal(1, True, home=home))
        self.assertFalse(defaults_equal(2, True, home=home))
        self.assertTrue(defaults_equal(46.0, 46, home=home))
        self.assertTrue(defaults_equal(0.3000001, 0.3, home=home))
        self.assertTrue(defaults_equal("/Users/alice/Desktop", "~/Desktop", home=home))
        self.assertTrue(defaults_equal(["4"], ["4"], home=home))

    def test_defaults_write_args_types(self) -> None:
        self.assertEqual(_defaults_write_args(True), ["-bool", "true"])
        self.assertEqual(_defaults_write_args(15), ["-int", "15"])
        self.assertEqual(_defaults_write_args(0.3), ["-float", "0.3"])
        self.assertEqual(_defaults_write_args("~/Desktop"), ["-string", "~/Desktop"])
        self.assertEqual(_defaults_write_args([4]), ["-array", "-int", "4"])
        self.assertEqual(_defaults_write_args(["en-GB", "en"]), ["-array", "-string", "en-GB", "-string", "en"])

    def test_export_domain_plist_propagates_real_errors(self) -> None:
        ctx = Context(repo_root=REPO_ROOT, current_os="macos", arch="arm64", home=REPO_ROOT)
        with mock.patch(
            "dot.macos.run_cmd",
            return_value=subprocess.CompletedProcess([], 1, stdout=b"", stderr=b"Permission denied"),
        ):
            with self.assertRaises(RuntimeError):
                _export_domain_plist(ctx, "system", "com.apple.SoftwareUpdate")

        with mock.patch(
            "dot.macos.run_cmd",
            return_value=subprocess.CompletedProcess([], 1, stdout=b"", stderr=b"Domain foo does not exist"),
        ):
            self.assertEqual(_export_domain_plist(ctx, "user", "foo"), {})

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
        with mock.patch("dot.macos.run_cmd", side_effect=RuntimeError("Command failed (rc=1)")):
            with self.assertRaises(RuntimeError):
                SystemHandler().probe(ctx, spec)

    def test_render_sudo_local_all_three_modes(self) -> None:
        from_existing = render_sudo_local("auth optional custom.so\n", None)
        self.assertIn("auth optional custom.so", from_existing)
        self.assertTrue(has_active_pam_tid(from_existing))

        from_tmpl = render_sudo_local(None, "# sudo_local\n#auth       sufficient     pam_tid.so\n")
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


class LinuxPackagesAndArchiveSecurityTests(_IsolatedEnvTestCase):
    def test_real_linux_packages_toml_structure(self) -> None:
        cfg = load_toml(REPO_ROOT / "linux" / "packages.toml")
        self.assertEqual(cfg["modules_load"], ["uinput"])
        self.assertNotIn("modules_load", cfg["local_bin_symlinks"])
        self.assertIn("ripgrep", cfg["apt"])
        self.assertNotIn("ghostty", cfg["apt"])
        self.assertIn("ghostty", cfg["apt_desktop"])
        sublime_repo = next(r for r in cfg["deb822_repos"] if r["name"] == "sublime-text")
        sources_txt = format_deb822_sources(sublime_repo)
        self.assertNotIn("Components:", sources_txt)
        self.assertIn("Suites: apt/stable/", sources_txt)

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

            # 1. Symlink
            buf = io.BytesIO()
            with tarfile.open(fileobj=buf, mode="w:gz") as tf:
                ti = tarfile.TarInfo("sub")
                ti.type = tarfile.SYMTYPE
                ti.linkname = "/tmp"
                tf.addfile(ti)
            buf.seek(0)
            with tarfile.open(fileobj=buf, mode="r:gz") as tf:
                with self.assertRaises(RuntimeError):
                    safe_extract_tar(tf, dest)

            # 2. Hardlink
            buf_hl = io.BytesIO()
            with tarfile.open(fileobj=buf_hl, mode="w:gz") as tf:
                ti = tarfile.TarInfo("hard")
                ti.type = tarfile.LNKTYPE
                ti.linkname = "/etc/passwd"
                tf.addfile(ti)
            buf_hl.seek(0)
            with tarfile.open(fileobj=buf_hl, mode="r:gz") as tf:
                with self.assertRaises(RuntimeError):
                    safe_extract_tar(tf, dest)

            # 3. Path traversal `../escape`
            buf2 = io.BytesIO()
            with tarfile.open(fileobj=buf2, mode="w:gz") as tf:
                data = b"pwn"
                ti = tarfile.TarInfo("../escape")
                ti.size = len(data)
                tf.addfile(ti, io.BytesIO(data))
            buf2.seek(0)
            with tarfile.open(fileobj=buf2, mode="r:gz") as tf:
                with self.assertRaises(RuntimeError):
                    safe_extract_tar(tf, dest)

    def test_safe_extract_zip_rejects_symlink_and_traversal(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            dest = Path(td) / "out"
            dest.mkdir()

            # 1. Symlink
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as zf:
                zi = zipfile.ZipInfo("evil_link")
                zi.external_attr = (stat.S_IFLNK | 0o777) << 16
                zf.writestr(zi, "/etc/passwd")
            buf.seek(0)
            with zipfile.ZipFile(buf, "r") as zf:
                with self.assertRaises(RuntimeError):
                    safe_extract_zip(zf, dest)

            # 2. Traversal `../escape.txt`
            buf2 = io.BytesIO()
            with zipfile.ZipFile(buf2, "w") as zf:
                zf.writestr("../escape.txt", b"pwn")
            buf2.seek(0)
            with zipfile.ZipFile(buf2, "r") as zf:
                with self.assertRaises(RuntimeError):
                    safe_extract_zip(zf, dest)

    def test_swap_staged_directory_rolls_back_on_rename_failure(self) -> None:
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

            with mock.patch("dot.releases.os.rename", side_effect=flaky_rename):
                with self.assertRaises(OSError):
                    _swap_staged_directory(stage, target)

            # Previous installation must be restored intact!
            self.assertTrue((target / "old.ttf").is_file())
            self.assertEqual((target / "old.ttf").read_text(encoding="utf-8"), "old-font")

    def test_update_linux_binaries_macos_noop_and_arm64_skips_gh_bins_in_probe(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            mac_ctx = Context(repo_root=REPO_ROOT, current_os="macos", arch="arm64", home=home)
            self.assertEqual(update_all_linux_binaries(mac_ctx, REPO_ROOT / "linux" / "packages.toml"), 0)

            arm_lin_ctx = Context(repo_root=REPO_ROOT, current_os="linux", arch="arm64", home=home)
            self.assertEqual(update_all_linux_binaries(arm_lin_ctx, REPO_ROOT / "linux" / "packages.toml"), 1)

            # On ARM64 Linux, probe skips x86_64-only gh-bin items while keeping installers/fonts actionable
            m = load_manifest(REPO_ROOT, "linux")
            ch = LinuxBinsHandler().probe(arm_lin_ctx, m.modules["linux-bins"])
            gh_statuses = [c.status for c in ch if c.item.startswith("gh-bin:")]
            inst_statuses = [c.status for c in ch if c.item.startswith("installer:")]
            self.assertTrue(all(s == SKIPPED for s in gh_statuses))
            self.assertTrue(all(s == MISSING for s in inst_statuses))

    def test_linux_desktop_fresh_flatpak_converges_single_pass_and_apt_sudo_env(self) -> None:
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
                if "apt-get install" in joined:
                    state["apt_installed"] = True
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
                if "apt-get update" in joined:
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
                if "remotes --user" in joined:
                    return subprocess.CompletedProcess(cmd, 0, stdout="flathub\n" if state["remote_added"] else "", stderr="")
                if "remote-add --user" in joined:
                    state["remote_added"] = True
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
                if "list --app" in joined:
                    return subprocess.CompletedProcess(cmd, 0, stdout="md.obsidian.Obsidian\n" if state["app_installed"] else "", stderr="")
                if "install --user" in joined:
                    state["app_installed"] = True
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

            h = LinuxDesktopHandler()
            with mock.patch.object(ctx, "which", side_effect=fake_which):
                with mock.patch("dot.linux.run_cmd", side_effect=fake_run):
                    initial = h.probe(ctx, spec)
                    actionable = [c for c in initial if c.actionable]
                    res = h.apply(ctx, spec, actionable)
                    post = [c for c in h.probe(ctx, spec) if c.actionable]

            self.assertTrue(res.ok)
            self.assertEqual(post, [])
            apt_install_cmd = next(c for c in seen_cmds if "install" in c and "apt-get" in c)
            self.assertEqual(apt_install_cmd[:5], ["sudo", "-n", "env", "DEBIAN_FRONTEND=noninteractive", "apt-get"])
            self.assertIn("Dpkg::Options::=--force-confdef", " ".join(apt_install_cmd))
            self.assertTrue(any("remotes" in c and "--user" in c for c in seen_cmds))

    def test_installer_pipefail_and_missing_check_bin_independently(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            # 1. Pipeline fails even though binary IS created -> proves pipefail caught it!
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

            # 2. Command succeeds (rc=0) but never produces check_bin -> proves check_bin verification caught it!
            (home / "p2.toml").write_text(
                '[[installers]]\nname = "missingbin"\ncheck_bin = "nevercreated"\ncommand = "true"\n',
                encoding="utf-8",
            )
            spec2 = ModuleSpec(name="linux-bins", os="linux", kind="linux-bins", description="", file="p2.toml")
            res2 = h.apply(ctx1, spec2, [c for c in h.probe(ctx1, spec2) if c.actionable])
            self.assertFalse(res2.ok)
            self.assertIn("missing/not executable", res2.errors[0])

    def test_github_binary_zip_extract_and_install(self) -> None:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("yazi-dir/yazi", b"#!/bin/sh\necho yazi\n")
            zf.writestr("yazi-dir/ya", b"#!/bin/sh\necho ya\n")
        payload = buf.getvalue()
        digest = "sha256:" + hashlib.sha256(payload).hexdigest()

        fake_release = {
            "tag_name": "v26.9.1",
            "assets": [
                {
                    "name": "yazi-x86_64-unknown-linux-gnu.zip",
                    "browser_download_url": "https://example.invalid/yazi.zip",
                    "digest": digest,
                }
            ],
        }
        entry = {
            "name": "yazi",
            "repo": "sxyazi/yazi",
            "asset_pattern": "yazi-x86_64-unknown-linux-gnu.zip",
            "format": "zip",
            "binaries": ["yazi", "ya"],
        }

        with tempfile.TemporaryDirectory() as td:
            local_bin = Path(td)
            with mock.patch("dot.releases._github_latest_release", return_value=fake_release):
                with mock.patch("dot.releases.http_get_bytes", return_value=payload):
                    tag = install_github_binary_entry(entry, local_bin)
            self.assertEqual(tag, "v26.9.1")
            self.assertTrue((local_bin / "yazi").is_file())
            self.assertTrue((local_bin / "ya").is_file())
            self.assertTrue(os.access(str(local_bin / "yazi"), os.X_OK))


class EngineAndCLISafetyTests(_IsolatedEnvTestCase):
    def test_mid_run_reprobe_exception_dependency_skip_and_best_effort_deferred(self) -> None:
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
        self.assertTrue(by_mod["d"].best_effort)

    def test_deferred_only_apply_fails_fast_before_confirm(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            ctx = Context(repo_root=REPO_ROOT, current_os="macos", arch="arm64", home=home, assume_yes=False)
            m = load_manifest(REPO_ROOT, "macos")

            class OnlyDeferred(ModuleHandler):
                def probe(self, _ctx, spec):
                    return [Change(spec.name, "tool", DEFERRED, detail="run brew first", requires_sudo=True)]
                def apply(self, _ctx, spec, changes):
                    raise AssertionError("apply should not run")

            handlers = {"duti": OnlyDeferred()}
            with mock.patch("dot.cli._confirm", side_effect=AssertionError("must not prompt")):
                rc = _cmd_apply(ctx, m, ["duti"], handlers)
            self.assertEqual(rc, 1)

    def test_cleanup_refuses_apt_mas_and_symlinked_state_dir(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            ctx = Context(repo_root=REPO_ROOT, current_os="macos", arch="arm64", home=home)
            m = load_manifest(REPO_ROOT, "macos")
            self.assertEqual(_cmd_cleanup(ctx, m, ["apt"]), 2)
            self.assertEqual(_cmd_cleanup(ctx, m, ["mas"]), 2)

            ctx.state_dir.mkdir(parents=True)
            victim = home / "victim"
            victim.mkdir()
            os.symlink(str(victim), str(ctx.state_dir / "backups"))
            with self.assertRaises(RuntimeError):
                collect_cleanup_state_entries(ctx.state_dir)


if __name__ == "__main__":
    unittest.main()
