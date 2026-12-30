"""Stdlib unit tests for bin/rzed and bin/rzed-daemon (Python 3.9+ compatible)."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import io
import json
import os
import socket
import subprocess
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]


def _load_script(name: str, rel_path: str):
    path = REPO_ROOT / rel_path
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    assert spec is not None
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


rzed = _load_script("rzed_cli", "bin/rzed")
rzed_daemon = _load_script("rzed_daemon", "bin/rzed-daemon")


class RzedTests(unittest.TestCase):
    def test_resolve_remote_paths_preserves_line_col_and_spaces(self) -> None:
        resolved = rzed.resolve_remote_paths(
            ["foo.py:42:7", "dir/my notes.md:10", "../bar"],
            cwd="/home/dev/project",
        )
        self.assertEqual(
            resolved,
            [
                "/home/dev/project/foo.py:42:7",
                "/home/dev/project/dir/my notes.md:10",
                "/home/dev/bar",
            ],
        )

    def test_resolve_remote_paths_defaults_to_cwd(self) -> None:
        self.assertEqual(
            rzed.resolve_remote_paths([], cwd="/home/dev/project"),
            ["/home/dev/project"],
        )

    def test_literal_colon_digits_filename_survives_structured_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            literal = Path(td) / "log:2026"
            literal.write_text("hi\n", encoding="utf-8")
            entries = rzed.resolve_remote_path_entries(["log:2026"], cwd=td)
            self.assertEqual(entries, [{"path": str(literal), "pos": ""}])

            flags, uris = rzed_daemon.build_ssh_uris({"host": "my-server", "paths": entries})
            self.assertEqual(flags, [])
            self.assertEqual(uris, [f"ssh://my-server{td}/log%3A2026"])

    def test_daemon_builds_encoded_ssh_uris_and_flags(self) -> None:
        flags, uris = rzed_daemon.build_ssh_uris(
            {
                "host": "my-server",
                "paths": ["/home/dev/My Notes/test.py:42:5", "/home/dev/project"],
                "new_window": True,
            }
        )
        self.assertEqual(flags, ["-n"])
        self.assertEqual(
            uris,
            [
                "ssh://my-server/home/dev/My%20Notes/test.py:42:5",
                "ssh://my-server/home/dev/project",
            ],
        )

    def test_daemon_rejects_malicious_inputs_and_enforces_allowlist(self) -> None:
        bad_payloads = [
            {"host": "-oProxyCommand=evil", "paths": ["/tmp/a"]},
            {"host": "x@-Jattacker.com", "paths": ["/tmp/a"]},
            {"host": "a@b@c", "paths": ["/tmp/a"]},
            {"host": "a@", "paths": ["/tmp/a"]},
            {"host": "my-server\n", "paths": ["/tmp/a"]},
            {"host": "my-server/evil", "paths": ["/tmp/a"]},
            {"host": "my-server:22", "paths": ["/tmp/a"]},
            {"host": "my-server", "paths": ["relative/path"]},
            {"host": "my-server", "paths": ["/tmp/bad\npath"]},
            {"host": "my-server", "paths": [{"path": "/tmp/a", "pos": ":not-digits"}]},
            {"host": "my-server", "paths": [{"path": "/tmp/a", "pos": ":10\n"}]},
            {"host": "my-server", "paths": [{"path": "/tmp/a", "pos": "\n"}]},
            {"host": "my-server", "paths": []},
            {"host": "my-server", "paths": [f"/tmp/{i}" for i in range(25)]},
        ]
        for payload in bad_payloads:
            with self.assertRaises(ValueError, msg=f"Should reject {payload!r}"):
                rzed_daemon.build_ssh_uris(payload)

        with self.assertRaises(TypeError):
            rzed_daemon.build_ssh_uris(["not", "a", "dict"])

        # Host allowlist enforcement
        with self.assertRaises(ValueError):
            rzed_daemon.build_ssh_uris(
                {"host": "untrusted-box", "paths": ["/tmp/a"]},
                allowed_hosts=frozenset({"my-server"}),
            )
        _flags, uris = rzed_daemon.build_ssh_uris(
            {"host": "dev@my-server", "paths": ["/tmp/a"]},
            allowed_hosts=frozenset({"my-server"}),
        )
        self.assertEqual(uris, ["ssh://dev@my-server/tmp/a"])

    def test_daemon_handles_oversized_empty_malformed_and_timeout(self) -> None:
        self.assertEqual(rzed_daemon.handle_stream(b"", allowed_hosts=None), "ERR empty request")
        self.assertEqual(
            rzed_daemon.handle_stream(b"x" * (rzed_daemon.MAX_REQUEST_BYTES + 1), allowed_hosts=None),
            "ERR request too large",
        )
        self.assertTrue(rzed_daemon.handle_stream(b"\xff\xfe", allowed_hosts=None).startswith("ERR "))
        self.assertTrue(rzed_daemon.handle_stream(b"{bad json", allowed_hosts=None).startswith("ERR "))

        raw = json.dumps({"host": "my-server", "paths": ["/tmp/a"]}).encode("utf-8")
        with mock.patch.object(
            rzed_daemon.subprocess,
            "run",
            side_effect=subprocess.TimeoutExpired(cmd=["zed"], timeout=10),
        ):
            reply = rzed_daemon.handle_stream(raw, zed_cli="/opt/homebrew/bin/zed", allowed_hosts=())
        self.assertIn("not in allowed_hosts", reply)

        with mock.patch.object(
            rzed_daemon.subprocess,
            "run",
            side_effect=subprocess.TimeoutExpired(cmd=["zed"], timeout=10),
        ):
            reply = rzed_daemon.handle_stream(
                raw,
                zed_cli="/opt/homebrew/bin/zed",
                allowed_hosts=frozenset({"my-server"}),
            )
        self.assertEqual(reply, "ERR zed CLI timed out")

        # Whitespace-only stderr on failure does not raise IndexError
        with mock.patch.object(
            rzed_daemon.subprocess,
            "run",
            return_value=subprocess.CompletedProcess(["zed"], 1, stdout="   ", stderr="\n"),
        ):
            reply_ws = rzed_daemon.handle_stream(
                raw,
                zed_cli="/opt/homebrew/bin/zed",
                allowed_hosts=frozenset({"my-server"}),
            )
        self.assertEqual(reply_ws, "ERR zed failed: rc=1")

        # _read_request_line times out cleanly on idle pipe
        r_fd, w_fd = os.pipe()
        try:
            with os.fdopen(r_fd, "rb") as rf, self.assertRaises(TimeoutError):
                rzed_daemon._read_request_line(rf, timeout=0.05)
        finally:
            os.close(w_fd)

    def test_explicit_missing_sock_fails_without_tcp_fallback_and_bad_port_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            missing = os.path.join(td, "does-not-exist.sock")
            with self.assertRaises(ConnectionError):
                rzed.send_request({"host": "my-server", "paths": ["/tmp/a"]}, sock_path=missing, port=52699)

            regular = Path(td) / "not-a-sock"
            regular.write_text("nope", encoding="utf-8")
            with self.assertRaises(ConnectionError):
                rzed.send_request({"host": "my-server", "paths": ["/tmp/a"]}, sock_path=str(regular), port=52699)

        # Invalid RZED_PORT returns rc=2 cleanly instead of traceback
        err = io.StringIO()
        with mock.patch.dict(os.environ, {"RZED_PORT": "notanint"}, clear=False), mock.patch("sys.stderr", err):
            rc = rzed.main(["--remote", "/tmp/a"])
        self.assertEqual(rc, 2)
        self.assertIn("RZED_PORT", err.getvalue())

        # copy_to_remote rejects colon & leading-dash hosts
        err2 = io.StringIO()
        with mock.patch("sys.stderr", err2):
            self.assertEqual(rzed.copy_to_remote("my-server:22"), 2)
            self.assertEqual(rzed.copy_to_remote("x@-Jevil"), 2)

    def test_local_fallback_inserts_option_terminator(self) -> None:
        captured: list[tuple[str, list[str]]] = []

        def fake_execvp(file: str, args: list[str]) -> None:
            captured.append((file, args))
            raise SystemExit(0)

        clean_env = {k: v for k, v in os.environ.items() if not k.startswith("SSH_")}
        p_env = mock.patch.dict(os.environ, clean_env, clear=True)
        p_exec = mock.patch.object(rzed.os, "execvp", side_effect=fake_execvp)
        with p_env, p_exec, self.assertRaises(SystemExit):
            rzed.main(["-n", "--", "-weird-file"])
        self.assertEqual(captured, [("zed", ["zed", "-n", "--", "-weird-file"])])

    def test_end_to_end_unix_socket_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sock_path = os.path.join(td, "rzed.sock")
            srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            srv.bind(sock_path)
            srv.listen(1)
            called: list[list[str]] = []

            def fake_run(cmd, **_kw):
                called.append(cmd)
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

            def serve_once() -> None:
                conn, _ = srv.accept()
                try:
                    data = conn.recv(8192)
                    with mock.patch.object(rzed_daemon.subprocess, "run", side_effect=fake_run):
                        reply = rzed_daemon.handle_stream(
                            data,
                            zed_cli="/opt/homebrew/bin/zed",
                            allowed_hosts=frozenset({"my-server"}),
                        )
                    conn.sendall((reply + "\n").encode("utf-8"))
                finally:
                    conn.close()
                    srv.close()

            t = threading.Thread(target=serve_once, daemon=True)
            t.start()

            reply = rzed.send_request(
                {"host": "my-server", "paths": [{"path": "/home/dev/project/README.md", "pos": ":12"}], "add": True},
                sock_path=sock_path,
                port=52699,
            )
            t.join(timeout=3)
            self.assertEqual(reply, "OK")
            self.assertEqual(
                called,
                [["/opt/homebrew/bin/zed", "-a", "ssh://my-server/home/dev/project/README.md:12"]],
            )

    def test_help_flag_returns_clean_usage(self) -> None:
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = rzed.main(["--help"])
        self.assertEqual(rc, 0)
        out = buf.getvalue()
        self.assertIn("Usage:", out)
        self.assertIn("rzed [flags]", out)
        self.assertIn("Examples:", out)


if __name__ == "__main__":
    unittest.main()
