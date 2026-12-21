"""Stdlib unittest suite for ./dot (runs under Python 3.9 and Homebrew Python 3.13+)."""

from __future__ import annotations

import base64
import errno
import hashlib
import io
import os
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

from dot.config import ConfigError, Context, LinkSpec, ModuleSpec, load_manifest, load_toml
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
    plan_needs_sudo,
    resolve_targets,
)
from dot.files import LinksHandler, plan_unlink
from dot.macos import (
    _defaults_write_args,
    defaults_equal,
    has_active_pam_tid,
    normalize_dock_path,
    parse_dutifile,
)
from dot.packages import (
    BrewHandler,
    LinuxAptHandler,
    LinuxBinsHandler,
    LinuxReposHandler,
    MasHandler,
    VscodeExtHandler,
    _verify_sha256_bytes,
    dearmor_pgp_key,
    format_deb822_sources,
    install_github_binary_entry,
    parse_brewfile,
    parse_codefile,
    parse_masfile,
    short_brew_name,
)


class ManifestAndDAGTests(unittest.TestCase):
    def test_real_manifest_loads_for_both_oses(self) -> None:
        m_mac = load_manifest(REPO_ROOT, "macos")
        m_lin = load_manifest(REPO_ROOT, "linux")
        self.assertIn("shell", m_mac.modules)
        self.assertIn("brew", m_mac.modules)
        self.assertIn("linux-apt", m_lin.modules)
        # macOS shell has 4 links (.hushlogin, .bashrc, .inputrc, .bash_profile)
        self.assertEqual(len(m_mac.modules["shell"].links), 4)
        # Linux shell omits .bash_profile (3 links)
        self.assertEqual(len(m_lin.modules["shell"].links), 3)
        # t3 fans council out to all 4 harness skill dirs + theme
        self.assertEqual(len(m_mac.modules["t3"].links), 5)

    def test_dag_ordering_macos(self) -> None:
        m = load_manifest(REPO_ROOT, "macos")
        order, dom = resolve_targets(m, ["all"], "macos")
        self.assertIsNone(dom)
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

    def test_defaults_domain_subtarget(self) -> None:
        m = load_manifest(REPO_ROOT, "macos")
        order, dom = resolve_targets(m, ["defaults.com.apple.dock"], "macos")
        self.assertEqual(order, ["defaults"])
        self.assertEqual(dom, "com.apple.dock")

    def test_wrong_os_module_rejected(self) -> None:
        m = load_manifest(REPO_ROOT, "linux")
        with self.assertRaises(ConfigError):
            resolve_targets(m, ["brew"], "linux")


class SymlinkAndBackupTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.repo = self.root / "repo"
        self.home = self.root / "home"
        self.repo.mkdir()
        self.home.mkdir()
        (self.repo / "foo.conf").write_text("desired = true\n", encoding="utf-8")
        (self.repo / "mydir").mkdir()
        (self.repo / "mydir" / "a.txt").write_text("hi\n", encoding="utf-8")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _ctx(self, patch: bool = False) -> Context:
        return Context(repo_root=self.repo, current_os="macos", arch="arm64", home=self.home, patch=patch)

    def test_file_dir_external_and_idempotency(self) -> None:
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

        # Second probe must be 100% SYNCED (including dangling external socket!)
        plan2 = h.probe(ctx, spec)
        self.assertTrue(all(c.status == SYNCED for c in plan2), plan2)
        self.assertEqual(os.stat(str(self.home / ".1password")).st_mode & 0o777, 0o700)

        # Unlink removes all 3 repo/authorized-external links and ignores foreign symlinks
        foreign = self.home / ".foreign"
        os.symlink("/tmp/someone-else", str(foreign))
        removable = plan_unlink(ctx, [spec])
        self.assertEqual(len(removable), 3)
        for _, p, _ in removable:
            os.unlink(str(p))
        self.assertTrue(os.path.islink(str(foreign)))

    def test_conflict_backup_patch_exdev_and_rollback(self) -> None:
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

        # Simulate EXDEV on os.rename -> falls back to shutil.move
        real_rename = os.rename
        with mock.patch("dot.files.os.rename", side_effect=OSError(errno.EXDEV, "Cross-device link")):
            res = h.apply(ctx, spec, plan)
        self.assertTrue(res.ok)
        self.assertTrue(os.path.islink(str(dst)))
        backups = list((ctx.state_dir / "backups").rglob(".foo.conf"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_text(encoding="utf-8"), "old = false\n")

        # Simulate symlink failure -> restores backup
        os.unlink(str(dst))
        dst.write_text("precious\n", encoding="utf-8")
        plan2 = h.probe(ctx, spec)
        with mock.patch("dot.files.os.symlink", side_effect=OSError(errno.EACCES, "denied")):
            res2 = h.apply(ctx, spec, plan2)
        self.assertFalse(res2.ok)
        self.assertFalse(os.path.islink(str(dst)))
        self.assertEqual(dst.read_text(encoding="utf-8"), "precious\n")
        _ = real_rename

    def test_file_lock_blocks_second_holder(self) -> None:
        lock_path = self.root / "dot.lock"
        with FileLock(lock_path):
            with self.assertRaises(RuntimeError):
                with FileLock(lock_path):
                    pass


class PackageParserAndLogicTests(unittest.TestCase):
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
        """Formula installed as dependency (in `list --formula`, absent from `leaves`) must be SYNCED."""
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            (repo / "Brewfile").write_text("tap 'nikitabobko/tap'\nbrew 'xz'\ncask 'nikitabobko/tap/aerospace', trusted: true\n", encoding="utf-8")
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
                    # xz intentionally absent from leaves!
                    return subprocess.CompletedProcess(cmd, 0, stdout="extra-cli\n", stderr="")
                raise AssertionError(f"Unexpected cmd: {cmd}")

            with mock.patch("dot.packages._find_brew", return_value="/opt/homebrew/bin/brew"):
                with mock.patch("dot.packages.run_cmd", side_effect=fake_run):
                    changes = BrewHandler().probe(ctx, spec)

            by_item = {c.item: c.status for c in changes}
            self.assertEqual(by_item["brew:xz"], SYNCED)
            self.assertEqual(by_item["cask:nikitabobko/tap/aerospace"], SYNCED)
            self.assertEqual(by_item["tap:nikitabobko/tap"], SYNCED)
            self.assertEqual(by_item["brew:extra-cli"], UNTRACKED)
            self.assertEqual(by_item["cask:extra-app"], UNTRACKED)

    def test_test_mode_skips_absent_mas_and_code(self) -> None:
        ctx = Context(repo_root=REPO_ROOT, current_os="macos", arch="arm64", home=REPO_ROOT, test_mode=True)
        m = load_manifest(REPO_ROOT, "macos")
        with mock.patch.object(ctx, "which", return_value=None):
            mas_ch = MasHandler().probe(ctx, m.modules["mas"])
            code_ch = VscodeExtHandler().probe(ctx, m.modules["vscode-ext"])
        self.assertEqual(mas_ch[0].status, SKIPPED)
        self.assertEqual(code_ch[0].status, SKIPPED)


class MacOSHelpersTests(unittest.TestCase):
    def test_defaults_equal_tolerances(self) -> None:
        home = Path("/Users/alice")
        self.assertTrue(defaults_equal(0, False, home=home))
        self.assertTrue(defaults_equal(1, True, home=home))
        self.assertFalse(defaults_equal(2, True, home=home))
        self.assertTrue(defaults_equal(46.0, 46, home=home))
        self.assertTrue(defaults_equal(0.3000001, 0.3, home=home))
        self.assertTrue(defaults_equal("/Users/alice/Desktop", "~/Desktop", home=home))
        self.assertTrue(defaults_equal([4], [4], home=home))

    def test_defaults_write_args_types(self) -> None:
        self.assertEqual(_defaults_write_args(True), ["-bool", "true"])
        self.assertEqual(_defaults_write_args(15), ["-int", "15"])
        self.assertEqual(_defaults_write_args(0.3), ["-float", "0.3"])
        self.assertEqual(_defaults_write_args("~/Desktop"), ["-string", "~/Desktop"])
        self.assertEqual(_defaults_write_args([4]), ["-array", "-int", "4"])
        self.assertEqual(_defaults_write_args(["en-GB", "en"]), ["-array", "-string", "en-GB", "-string", "en"])

    def test_dock_cryptex_and_url_normalization(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            real_app = root / "Cryptex" / "Safari.app"
            real_app.mkdir(parents=True)
            link_app = root / "Safari.app"
            os.symlink(str(real_app), str(link_app))
            a = normalize_dock_path(f"file://{real_app}/")
            b = normalize_dock_path(str(link_app))
            self.assertEqual(a, b)

        url = "file:///Applications/T3%20Code%20(Nightly).app/"
        self.assertEqual(normalize_dock_path(url), "/Applications/T3 Code (Nightly).app")

    def test_pam_tid_detection(self) -> None:
        self.assertFalse(has_active_pam_tid("# auth sufficient pam_tid.so\n"))
        self.assertTrue(has_active_pam_tid("# comment\nauth       sufficient     pam_tid.so\n"))


class LinuxPackagesTests(unittest.TestCase):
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

    def test_pgp_dearmor_stdlib_base64(self) -> None:
        raw = b"\x99\x01\x02fake-pgp-packet"
        b64 = base64.b64encode(raw).decode("ascii")
        armored = (
            "-----BEGIN PGP PUBLIC KEY BLOCK-----\n"
            "Version: Test\n"
            "\n"
            f"{b64}\n"
            "=abcd\n"
            "-----END PGP PUBLIC KEY BLOCK-----\n"
        )
        self.assertEqual(dearmor_pgp_key(armored), raw)

    def test_sha256_tamper_fails_closed(self) -> None:
        good = b"binary-bytes"
        good_sha = hashlib.sha256(good).hexdigest()
        _verify_sha256_bytes(good, f"sha256:{good_sha}", "test")
        with self.assertRaises(RuntimeError):
            _verify_sha256_bytes(b"tampered!", f"sha256:{good_sha}", "test")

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

        class FakeResp:
            def __init__(self, data: bytes) -> None:
                self._data = data
            def read(self) -> bytes:
                return self._data
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False

        with tempfile.TemporaryDirectory() as td:
            local_bin = Path(td)
            with mock.patch("dot.packages._github_latest_release", return_value=fake_release):
                with mock.patch("urllib.request.urlopen", return_value=FakeResp(payload)):
                    tag = install_github_binary_entry(entry, local_bin)
            self.assertEqual(tag, "v26.9.1")
            self.assertTrue((local_bin / "yazi").is_file())
            self.assertTrue((local_bin / "ya").is_file())
            self.assertTrue(os.access(str(local_bin / "yazi"), os.X_OK))


class EngineFlowTests(unittest.TestCase):
    def test_mid_run_reprobe_and_dependency_skip(self) -> None:
        m = load_manifest(REPO_ROOT, "macos")
        ctx = Context(repo_root=REPO_ROOT, current_os="macos", arch="arm64", home=REPO_ROOT)

        state = {"brew_ran": False, "dock_probed": 0, "dock_applied": False}

        class FakeBrew(ModuleHandler):
            def probe(self, _ctx, spec):
                st = SYNCED if state["brew_ran"] else MISSING
                return [Change(module=spec.name, item="homebrew", status=st, requires_sudo=True)]
            def apply(self, _ctx, spec, changes):
                state["brew_ran"] = True
                return ModuleResult(module=spec.name, ok=True, applied=1, reprobe_downstream=True)

        class FakeDock(ModuleHandler):
            def probe(self, _ctx, spec):
                state["dock_probed"] += 1
                if not state["brew_ran"]:
                    return [Change(module=spec.name, item="dockutil", status=DEFERRED)]
                st = SYNCED if state["dock_applied"] else DRIFTED
                return [Change(module=spec.name, item="dock-layout", status=st)]
            def apply(self, _ctx, spec, changes):
                state["dock_applied"] = True
                return ModuleResult(module=spec.name, ok=True, applied=1)

        handlers: dict = {"brew": FakeBrew(), "dock": FakeDock()}
        mods = ["brew", "dock"]
        initial = {name: handlers[m.modules[name].kind].probe(ctx, m.modules[name]) for name in mods}
        self.assertTrue(plan_needs_sudo(ctx, m, mods, initial, handlers))

        results, post_drift = execute_apply(ctx, m, mods, initial, handlers)
        self.assertTrue(all(r.ok for r in results))
        self.assertEqual(post_drift, {})
        self.assertTrue(state["dock_applied"])
        self.assertGreaterEqual(state["dock_probed"], 3)


if __name__ == "__main__":
    unittest.main()
