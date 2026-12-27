"""Ephemeral localhost Theme Studio server (`theme studio` / `theme index --live`).

Serves the interactive multi-language + Shell workbench on `127.0.0.1` with a per-run
CSRF token (`X-Dot-Token`), strict Host/Origin validation, live 1-click Apply/Pin/Undo
via `bin/theme`'s existing FileLock + history pipeline, and automatic idle shutdown.
"""

from __future__ import annotations

import hmac
import json
import secrets
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from socketserver import TCPServer
from typing import Any, Dict, Optional, Tuple
from urllib.parse import urlparse

from theme.config import (
    APP_GROUPS,
    UNMANAGED_VALUE,
    VALID_APPS,
    VALID_APP_SET,
    ConfigError,
    EffectiveSelection,
    load_state,
    materialize_local,
    peek_history,
    pop_history,
    push_history,
    reset_local_config,
    resolve_effective,
    save_local_config,
    snapshot_to_doc,
    validate_palette_for_save,
    with_updated_selection,
)
from theme.gallery import _open_in_browser, load_gallery_tokens, render_gallery_html
from theme.io_safety import FileLock, ThemeIOError, ThemeLockError
from theme.output import BOLD, CYAN, DIM, GREEN, YELLOW, print_warnings, style
from theme.palettes import PaletteError
from theme.shell_specimen import BALANCED_SCHEME, CALM_SCHEME, load_live_shell_scheme
from theme.targets import TargetContext, apply_effective

DEFAULT_IDLE_TIMEOUT_SECONDS = 900  # 15 minutes
_MAX_BODY_BYTES = 32 * 1024


def _state_payload(ctx: TargetContext, effective: EffectiveSelection) -> Dict[str, Any]:
    return {
        "main": effective.main_palette,
        "exceptions": dict(effective.exceptions),
        "perApp": dict(effective.per_app),
        "perAppSource": dict(effective.per_app_source),
        "historyCount": len(peek_history(ctx.xdg_state_home)),
    }


class StudioHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        ctx: TargetContext,
        *,
        port: int = 0,
        initial_theme: Optional[str] = None,
        public_only: bool = False,
        idle_timeout_s: float = DEFAULT_IDLE_TIMEOUT_SECONDS,
    ) -> None:
        self.ctx = ctx
        self.initial_theme = initial_theme
        self.public_only = public_only
        self.token = secrets.token_urlsafe(24)
        self.idle_timeout_s = idle_timeout_s
        self.last_activity = time.monotonic()
        self._activity_lock = threading.Lock()
        self._shutdown_requested = False
        super().__init__(("127.0.0.1", port), _StudioRequestHandler)

    def server_bind(self) -> None:
        # Avoid HTTPServer's blocking socket.getfqdn() reverse-DNS lookup on loopback
        TCPServer.server_bind(self)
        host, port = self.server_address[:2]
        self.server_name = str(host)
        self.server_port = int(port)

    def request_shutdown(self) -> None:
        with self._activity_lock:
            if self._shutdown_requested:
                return
            self._shutdown_requested = True
        self.shutdown()

    @property
    def url(self) -> str:
        host, port = self.server_address[:2]
        return f"http://{host}:{port}/"

    def touch(self) -> None:
        with self._activity_lock:
            self.last_activity = time.monotonic()

    def is_idle_expired(self) -> bool:
        if self.idle_timeout_s <= 0:
            return False
        with self._activity_lock:
            return (time.monotonic() - self.last_activity) >= self.idle_timeout_s


class _StudioRequestHandler(BaseHTTPRequestHandler):
    server: StudioHTTPServer  # type: ignore[assignment]

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def _allowed_hosts(self) -> Tuple[str, ...]:
        port = self.server.server_address[1]
        return (f"127.0.0.1:{port}", f"localhost:{port}")

    def _check_host_and_origin(self, *, require_token: bool) -> Optional[str]:
        host = (self.headers.get("Host") or "").strip().lower()
        if host not in self._allowed_hosts():
            return "invalid Host header"
        origin = (self.headers.get("Origin") or "").strip()
        if origin:
            parsed = urlparse(origin)
            if parsed.scheme != "http" or (parsed.netloc or "").lower() not in self._allowed_hosts():
                return "cross-origin request denied"
        if require_token:
            tok = self.headers.get("X-Dot-Token") or ""
            if not hmac.compare_digest(tok, self.server.token):
                return "missing or invalid X-Dot-Token"
        return None

    def _send_json(self, status: int, data: Dict[str, Any]) -> None:
        raw = json.dumps(data).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _read_json_body(self) -> Dict[str, Any]:
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError as exc:
            raise ValueError("invalid Content-Length") from exc
        if length < 0 or length > _MAX_BODY_BYTES:
            raise ValueError("request body too large")
        raw = self.rfile.read(length) if length > 0 else b"{}"
        parsed = json.loads(raw.decode("utf-8"))
        if not isinstance(parsed, dict):
            raise ValueError("JSON body must be an object")
        return parsed

    def do_GET(self) -> None:  # noqa: N802
        self.server.touch()
        err = self._check_host_and_origin(require_token=False)
        if err:
            self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": err})
            return

        path = urlparse(self.path).path
        ctx = self.server.ctx

        if path == "/":
            try:
                catalog, _seed, _local, effective = load_state(ctx.repo_root, ctx.xdg_config_home)
                tokens_doc = load_gallery_tokens(ctx.repo_root)
                live_scheme = load_live_shell_scheme(ctx.repo_root)
                studio_cfg = {
                    "live": True,
                    "token": self.server.token,
                    "state": _state_payload(ctx, effective),
                    "apps": list(VALID_APPS),
                }
                page = render_gallery_html(
                    catalog,
                    effective,
                    tokens_doc,
                    initial_theme=self.server.initial_theme,
                    public_only=self.server.public_only,
                    shell_schemes=[live_scheme, CALM_SCHEME, BALANCED_SCHEME],
                    studio_config=studio_cfg,
                )
            except Exception as exc:
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": str(exc)})
                return
            raw = page.encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return

        if path == "/api/state":
            err_tok = self._check_host_and_origin(require_token=True)
            if err_tok:
                self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": err_tok})
                return
            try:
                _cat, _seed, _local, effective = load_state(ctx.repo_root, ctx.xdg_config_home)
                self._send_json(HTTPStatus.OK, {"ok": True, "state": _state_payload(ctx, effective)})
            except Exception as exc:
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": str(exc)})
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "not found"})

    def do_POST(self) -> None:  # noqa: N802
        self.server.touch()
        err = self._check_host_and_origin(require_token=True)
        if err:
            self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": err})
            return

        path = urlparse(self.path).path
        ctx = self.server.ctx

        if path == "/api/shutdown":
            self._send_json(HTTPStatus.OK, {"ok": True, "message": "Studio stopping"})
            threading.Thread(target=self.server.request_shutdown, daemon=True).start()
            return

        if path == "/api/undo":
            try:
                with FileLock(ctx.lock_path, repo_root=ctx.repo_root):
                    entry = pop_history(ctx.xdg_state_home, ctx.repo_root)
                    if entry is None:
                        _c, _s, _l, eff = load_state(ctx.repo_root, ctx.xdg_config_home)
                        self._send_json(
                            HTTPStatus.OK,
                            {"ok": True, "message": "Nothing to undo", "state": _state_payload(ctx, eff)},
                        )
                        return
                    prev_doc, existed = snapshot_to_doc(entry)
                    if existed and not prev_doc.is_empty():
                        save_local_config(ctx.xdg_config_home, ctx.repo_root, prev_doc)
                    else:
                        reset_local_config(ctx.xdg_config_home, ctx.repo_root)
                    catalog, _seed, _local, eff = load_state(ctx.repo_root, ctx.xdg_config_home)
                    results = apply_effective(ctx, eff, catalog)
                    updated = [r.app for r in results if r.status in ("applied", "unmanaged")]
                    msg = f"Undid change → main={eff.main_palette}" + (f" ({', '.join(updated)})" if updated else "")
                    self._send_json(
                        HTTPStatus.OK,
                        {"ok": True, "message": msg, "state": _state_payload(ctx, eff)},
                    )
            except (ConfigError, PaletteError, ThemeIOError, ThemeLockError) as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
            return

        if path == "/api/apply":
            try:
                body = self._read_json_body()
                scope = str(body.get("scope") or "main").strip().lower()
                palette_id = str(body.get("palette") or "").strip()
                if not palette_id:
                    raise ConfigError("missing 'palette'")

                with FileLock(ctx.lock_path, repo_root=ctx.repo_root):
                    catalog, seed, local, cur_eff = load_state(ctx.repo_root, ctx.xdg_config_home)
                    if local.malformed:
                        raise ConfigError("local theme.toml is malformed; run 'theme reset'")

                    if scope == "main":
                        validate_palette_for_save(palette_id, catalog, shared=False)
                        push_history(
                            ctx.xdg_state_home,
                            ctx.repo_root,
                            local,
                            local_existed=cur_eff.local_exists,
                            label=f"studio main={palette_id}",
                        )
                        base_local = materialize_local(seed, local)
                        new_local = with_updated_selection(base_local, palette_id=palette_id)
                        apply_apps = None
                        desc = f"Main → {palette_id}"
                    else:
                        if scope in APP_GROUPS:
                            target_apps = APP_GROUPS[scope]
                        elif scope in VALID_APP_SET:
                            target_apps = (scope,)
                        else:
                            raise ConfigError(f"unknown scope '{scope}'")

                        push_history(
                            ctx.xdg_state_home,
                            ctx.repo_root,
                            local,
                            local_existed=cur_eff.local_exists,
                            label=f"studio {scope}={palette_id}",
                        )
                        base_local = materialize_local(seed, local)
                        if palette_id == "follow":
                            new_local = with_updated_selection(base_local, apps=target_apps, unset=True)
                            desc = f"{', '.join(target_apps)} → follow main"
                        elif palette_id == UNMANAGED_VALUE:
                            new_local = with_updated_selection(base_local, palette_id=UNMANAGED_VALUE, apps=target_apps)
                            desc = f"{', '.join(target_apps)} → App default (unmanaged)"
                        else:
                            validate_palette_for_save(palette_id, catalog, shared=False)
                            new_local = with_updated_selection(base_local, palette_id=palette_id, apps=target_apps)
                            desc = f"{', '.join(target_apps)} → {palette_id}"
                        apply_apps = target_apps

                    save_local_config(ctx.xdg_config_home, ctx.repo_root, new_local)
                    eff = resolve_effective(seed, new_local, catalog, local_exists=True)
                    results = apply_effective(ctx, eff, catalog, apps=apply_apps)
                    updated = [r.app for r in results if r.status in ("applied", "unmanaged")]
                    errs = [f"{r.app}: {r.detail}" for r in results if r.status == "error"]
                    msg = desc + (f" (updated: {', '.join(updated)})" if updated else " (synced)")
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "ok": len(errs) == 0,
                            "message": msg,
                            "errors": errs,
                            "state": _state_payload(ctx, eff),
                        },
                    )
            except (ValueError, ConfigError, PaletteError, ThemeIOError, ThemeLockError) as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "not found"})


def run_studio(
    ctx: TargetContext,
    *,
    port: int = 0,
    theme_id: Optional[str] = None,
    open_browser: bool = True,
    public_only: bool = False,
    idle_timeout_s: float = DEFAULT_IDLE_TIMEOUT_SECONDS,
) -> int:
    """Launch ephemeral localhost Theme Studio server until Ctrl+C, Stop click, or idle timeout."""
    # Pre-validate catalog and initial theme before binding socket
    catalog, _seed, _local, effective = load_state(ctx.repo_root, ctx.xdg_config_home)
    print_warnings(effective.warnings, home=ctx.home)
    if theme_id and theme_id not in catalog.palettes:
        raise PaletteError(f"unknown palette '{theme_id}' (run 'theme list' to see available palettes)")

    server = StudioHTTPServer(
        ctx,
        port=port,
        initial_theme=theme_id,
        public_only=public_only,
        idle_timeout_s=idle_timeout_s,
    )

    stop_watch = threading.Event()

    def _watchdog() -> None:
        while not stop_watch.wait(5.0):
            if server.is_idle_expired():
                server.request_shutdown()
                return

    watcher = threading.Thread(target=_watchdog, daemon=True)
    watcher.start()

    url = server.url
    print(f"{style('◆', CYAN, BOLD)} {style('Theme Studio', BOLD)} listening at {style(url, GREEN, BOLD)}")
    print(f"  {style('Press Ctrl+C or click Stop Studio in the browser to exit (auto-stops after 15m idle).', DIM)}")

    if open_browser:
        warn = _open_in_browser(ctx, url)  # type: ignore[arg-type]
        if warn:
            print(f"{style('!', YELLOW, BOLD)} {warn}")

    try:
        server.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        print(f"\n{style('✓', GREEN)} Theme Studio stopped.")
    finally:
        stop_watch.set()
        server.server_close()
    return 0
