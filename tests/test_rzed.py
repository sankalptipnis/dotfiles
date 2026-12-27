"""Stdlib unit tests for bin/rzed and bin/rzed-daemon (Python 3.9+ compatible)."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import os
import socket
import subprocess
import tempfile
import threading
import unittest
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
            cwd="/home/stipnis/olympus",
        )
        self.assertEqual(
            resolved,
            [
                "/home/stipnis/olympus/foo.py:42:7",
                "/home/stipnis/olympus/dir/my notes.md:10",
                "/home/stipnis/bar",
            ],
        )

    def test_resolve_remote_paths_defaults_to_cwd(self) -> None:
        self.assertEqual(
            rzed.resolve_remote_paths([], cwd="/home/stipnis/olympus"),
            ["/home/stipnis/olympus"],
        )

    def test_daemon_builds_encoded_ssh_uris_and_flags(self) -> None:
        flags, uris = rzed_daemon.build_ssh_uris(
            {
                "host": "atlas",
                "paths": ["/home/stipnis/My Notes/test.py:42:5", "/home/stipnis/olympus"],
                "new_window": True,
            }
        )
        self.assertEqual(flags, ["-n"])
        self.assertEqual(
            uris,
            [
                "ssh://atlas/home/stipnis/My%20Notes/test.py:42:5",
                "ssh://atlas/home/stipnis/olympus",
            ],
        )

    def test_daemon_rejects_malicious_inputs(self) -> None:
        bad_payloads = [
            {"host": "-oProxyCommand=evil", "paths": ["/tmp/a"]},
            {"host": "atlas/evil", "paths": ["/tmp/a"]},
            {"host": "atlas", "paths": ["relative/path"]},
            {"host": "atlas", "paths": ["/tmp/bad\npath"]},
            {"host": "atlas", "paths": []},
            {"host": "atlas", "paths": [f"/tmp/{i}" for i in range(25)]},
        ]
        for payload in bad_payloads:
            with self.assertRaises(ValueError, msg=f"Should reject {payload!r}"):
                rzed_daemon.build_ssh_uris(payload)

    def test_end_to_end_unix_socket_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sock_path = os.path.join(td, "rzed.sock")
            srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            srv.bind(sock_path)
            srv.listen(1)
            called = []

            def fake_run(cmd, **_kw):
                called.append(cmd)
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

            def serve_once() -> None:
                conn, _ = srv.accept()
                try:
                    data = conn.recv(8192)
                    with mock.patch.object(rzed_daemon.subprocess, "run", side_effect=fake_run):
                        reply = rzed_daemon.handle_stream(data, zed_cli="/opt/homebrew/bin/zed")
                    conn.sendall((reply + "\n").encode("utf-8"))
                finally:
                    conn.close()
                    srv.close()

            t = threading.Thread(target=serve_once, daemon=True)
            t.start()

            reply = rzed.send_request(
                {"host": "atlas", "paths": ["/home/stipnis/olympus/README.md:12"], "add": True},
                sock_path=sock_path,
                port=52699,
            )
            t.join(timeout=3)
            self.assertEqual(reply, "OK")
            self.assertEqual(
                called,
                [["/opt/homebrew/bin/zed", "-a", "ssh://atlas/home/stipnis/olympus/README.md:12"]],
            )


if __name__ == "__main__":
    unittest.main()
