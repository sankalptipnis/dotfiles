"""Ephemeral localhost Theme Studio server (`theme studio` / `theme index --live`).

Serves the interactive Theme Studio on `127.0.0.1` with a per-run CSRF token
(`X-Dot-Token`), strict Host/Origin validation, serialized mutation handling,
active-write draining on shutdown, client heartbeat (`/api/ping`), public-mode
state redaction, and shared `theme.actions` transaction safety.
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
from typing import Any
from urllib.parse import urlparse

from theme.actions import (
    ActionOutcome,
    apply_terminal_action,
    build_state_payload,
    delete_look_action,
    follow_theme_action,
    resolve_scope_apps,
    retry_targets_action,
    save_look_action,
    set_dircolors_action,
    set_prompt_action,
    set_terminal_bg_action,
    set_theme_action,
    undo_theme_action,
)
from theme.config import VALID_APPS, ConfigError, load_state
from theme.gallery import _open_in_browser, load_gallery_tokens, render_gallery_html
from theme.io_safety import ThemeIOError, ThemeLockError
from theme.looks import slugify_look_name
from theme.output import BOLD, CYAN, DIM, GREEN, YELLOW, print_warnings, style
from theme.palettes import PaletteError
from theme.shell_specimen import BALANCED_SCHEME, CALM_SCHEME, load_live_shell_scheme
from theme.targets import TargetContext

DEFAULT_IDLE_TIMEOUT_SECONDS = 900  # 15 minutes
_MAX_BODY_BYTES = 32 * 1024


class StudioHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        ctx: TargetContext,
        *,
        port: int = 0,
        initial_theme: str | None = None,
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
        self._mutation_lock = threading.Lock()
        self._shutdown_requested = False
        super().__init__(("127.0.0.1", port), _StudioRequestHandler)

    def server_bind(self) -> None:
        # Avoid HTTPServer's blocking socket.getfqdn() reverse-DNS lookup on loopback
        TCPServer.server_bind(self)
        host, port = self.server_address[:2]
        self.server_name = str(host)
        self.server_port = int(port)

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

    def request_shutdown(self) -> None:
        with self._mutation_lock:
            if self._shutdown_requested:
                return
            self._shutdown_requested = True
        self.shutdown()

    def drain_mutations(self) -> None:
        with self._mutation_lock:
            self._shutdown_requested = True


def _outcome_json(ctx: TargetContext, outcome: ActionOutcome, *, public_only: bool) -> dict[str, Any]:
    return {
        "ok": outcome.ok,
        "message": outcome.message,
        "errors": list(outcome.errors),
        "warnings": list(outcome.warnings),
        "hints": list(outcome.hints),
        "attention": list(outcome.attention),
        "failedApps": list(outcome.failed_apps),
        "state": build_state_payload(ctx, outcome.effective, outcome.catalog, public_only=public_only),
    }


class _StudioRequestHandler(BaseHTTPRequestHandler):
    server: StudioHTTPServer  # type: ignore[assignment]
    timeout = 10

    def log_message(self, format: str, *args: Any) -> None:
        return

    def _allowed_hosts(self) -> tuple[str, ...]:
        port = self.server.server_address[1]
        return (f"127.0.0.1:{port}", f"localhost:{port}")

    def _check_host_and_origin(self, *, require_token: bool) -> str | None:
        host = (self.headers.get("Host") or "").strip().lower()
        if host not in self._allowed_hosts():
            return "invalid Host header"
        origin = (self.headers.get("Origin") or "").strip()
        if origin:
            parsed = urlparse(origin)
            if parsed.scheme != "http" or (parsed.netloc or "").lower() not in self._allowed_hosts():
                return "cross-origin request denied"
        if require_token:
            sec_site = (self.headers.get("Sec-Fetch-Site") or "").strip().lower()
            if sec_site == "cross-site":
                return "cross-site request denied"
            tok = self.headers.get("X-Dot-Token") or ""
            if not hmac.compare_digest(tok, self.server.token):
                return "missing or invalid X-Dot-Token"
        return None

    def _safe_error(self, exc: BaseException) -> str:
        msg = str(exc)
        if not self.server.public_only:
            return msg
        from theme.actions import _redact_text

        try:
            catalog, _seed, _local, _eff = load_state(
                self.server.ctx.repo_root, self.server.ctx.xdg_config_home
            )
            msg = _redact_text(msg, catalog, public_only=True)
        except (OSError, ValueError):
            pass
        home_s = str(self.server.ctx.home)
        if home_s and home_s in msg:
            msg = msg.replace(home_s, "~")
        return msg

    def _send_security_headers(self) -> None:
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy", "frame-ancestors 'none'")
        self.send_header("X-Content-Type-Options", "nosniff")

    def _send_json(self, status: int, data: dict[str, Any]) -> None:
        raw = json.dumps(data).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self._send_security_headers()
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _read_json_body(self) -> dict[str, Any]:
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError as exc:
            raise ValueError("invalid Content-Length") from exc
        if length < 0 or length > _MAX_BODY_BYTES:
            raise ValueError("request body too large")
        raw = self.rfile.read(length) if length > 0 else b"{}"
        parsed = json.loads(raw.decode("utf-8"))
        if not isinstance(parsed, dict):
            raise TypeError("JSON body must be an object")
        return parsed

    def do_GET(self) -> None:
        err = self._check_host_and_origin(require_token=False)
        if err:
            self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": err})
            return
        self.server.touch()

        path = urlparse(self.path).path
        ctx = self.server.ctx

        if path == "/":
            with self.server._mutation_lock:
                try:
                    catalog, _seed, _local, effective = load_state(ctx.repo_root, ctx.xdg_config_home)
                    tokens_doc = load_gallery_tokens(ctx.repo_root)
                    live_scheme = load_live_shell_scheme(ctx.repo_root)
                    studio_cfg = {
                        "live": True,
                        "token": self.server.token,
                        "publicOnly": self.server.public_only,
                        "state": build_state_payload(
                            ctx,
                            effective,
                            catalog,
                            public_only=self.server.public_only,
                        ),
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
                except (OSError, ValueError, RuntimeError, LookupError) as exc:
                    self._send_json(
                        HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": self._safe_error(exc)}
                    )
                    return
            raw = page.encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self._send_security_headers()
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return

        if path == "/api/state":
            err_tok = self._check_host_and_origin(require_token=True)
            if err_tok:
                self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": err_tok})
                return
            with self.server._mutation_lock:
                try:
                    catalog, _seed, _local, effective = load_state(ctx.repo_root, ctx.xdg_config_home)
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "ok": True,
                            "state": build_state_payload(
                                ctx,
                                effective,
                                catalog,
                                public_only=self.server.public_only,
                            ),
                        },
                    )
                except (OSError, ValueError, RuntimeError, LookupError) as exc:
                    self._send_json(
                        HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": self._safe_error(exc)}
                    )
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "not found"})

    def do_POST(self) -> None:
        err = self._check_host_and_origin(require_token=True)
        if err:
            self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": err})
            return
        self.server.touch()

        path = urlparse(self.path).path
        ctx = self.server.ctx

        if path == "/api/ping":
            self._send_json(HTTPStatus.OK, {"ok": True})
            return

        if path == "/api/shutdown":
            self._send_json(HTTPStatus.OK, {"ok": True, "message": "Theme Studio closed"})
            threading.Thread(target=self.server.request_shutdown, daemon=True).start()
            return

        if path == "/api/undo":
            with self.server._mutation_lock:
                if self.server._shutdown_requested:
                    self._send_json(HTTPStatus.SERVICE_UNAVAILABLE, {"ok": False, "error": "Theme Studio is closing"})
                    return
                try:
                    outcome = undo_theme_action(ctx, public_only=self.server.public_only)
                    self._send_json(
                        HTTPStatus.OK,
                        _outcome_json(ctx, outcome, public_only=self.server.public_only),
                    )
                except (ConfigError, PaletteError, ThemeIOError, ThemeLockError) as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": self._safe_error(exc)})
            return

        if path == "/api/retry":
            with self.server._mutation_lock:
                if self.server._shutdown_requested:
                    self._send_json(HTTPStatus.SERVICE_UNAVAILABLE, {"ok": False, "error": "Theme Studio is closing"})
                    return
                try:
                    body = self._read_json_body()
                    raw_apps = body.get("apps")
                    if not isinstance(raw_apps, list) or not raw_apps or not all(isinstance(a, str) for a in raw_apps):
                        raise ConfigError("'apps' must be a non-empty list of app names")
                    apps_list = [a.strip().lower() for a in raw_apps]
                    outcome = retry_targets_action(ctx, apps_list, public_only=self.server.public_only)
                    self._send_json(
                        HTTPStatus.OK,
                        _outcome_json(ctx, outcome, public_only=self.server.public_only),
                    )
                except (ValueError, TypeError, ConfigError, PaletteError, ThemeIOError, ThemeLockError) as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": self._safe_error(exc)})
            return

        if path == "/api/prompt":
            with self.server._mutation_lock:
                if self.server._shutdown_requested:
                    self._send_json(HTTPStatus.SERVICE_UNAVAILABLE, {"ok": False, "error": "Theme Studio is closing"})
                    return
                try:
                    body = self._read_json_body()
                    if body.get("reset") is True:
                        outcome = set_prompt_action(
                            ctx,
                            reset=True,
                            label_prefix="studio prompt",
                            public_only=self.server.public_only,
                        )
                    elif isinstance(body.get("preset"), str) and body["preset"].strip():
                        outcome = set_prompt_action(
                            ctx,
                            preset=body["preset"],
                            label_prefix="studio prompt",
                            public_only=self.server.public_only,
                        )
                    else:
                        roles_raw = body.get("roles")
                        if not isinstance(roles_raw, dict) or not roles_raw:
                            raise ConfigError("provide 'roles' object, 'preset' name, or 'reset': true")
                        if not all(isinstance(k, str) and isinstance(v, str) for k, v in roles_raw.items()):
                            raise ConfigError("'roles' keys and values must be strings")
                        outcome = set_prompt_action(
                            ctx,
                            roles_raw,
                            label_prefix="studio prompt",
                            public_only=self.server.public_only,
                        )
                    self._send_json(
                        HTTPStatus.OK,
                        _outcome_json(ctx, outcome, public_only=self.server.public_only),
                    )
                except (ValueError, TypeError, ConfigError, PaletteError, ThemeIOError, ThemeLockError) as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": self._safe_error(exc)})
            return

        if path == "/api/dircolors":
            with self.server._mutation_lock:
                if self.server._shutdown_requested:
                    self._send_json(HTTPStatus.SERVICE_UNAVAILABLE, {"ok": False, "error": "Theme Studio is closing"})
                    return
                try:
                    body = self._read_json_body()
                    if body.get("reset") is True:
                        outcome = set_dircolors_action(
                            ctx,
                            reset=True,
                            label_prefix="studio dircolors",
                            public_only=self.server.public_only,
                        )
                    elif isinstance(body.get("preset"), str) and body["preset"].strip():
                        outcome = set_dircolors_action(
                            ctx,
                            preset=body["preset"],
                            label_prefix="studio dircolors",
                            public_only=self.server.public_only,
                        )
                    else:
                        roles_raw = body.get("roles")
                        if not isinstance(roles_raw, dict) or not roles_raw:
                            raise ConfigError("provide 'roles' object, 'preset' name, or 'reset': true")
                        if not all(isinstance(k, str) and isinstance(v, str) for k, v in roles_raw.items()):
                            raise ConfigError("'roles' keys and values must be strings")
                        outcome = set_dircolors_action(
                            ctx,
                            roles_raw,
                            label_prefix="studio dircolors",
                            public_only=self.server.public_only,
                        )
                    self._send_json(
                        HTTPStatus.OK,
                        _outcome_json(ctx, outcome, public_only=self.server.public_only),
                    )
                except (ValueError, TypeError, ConfigError, PaletteError, ThemeIOError, ThemeLockError) as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": self._safe_error(exc)})
            return

        if path == "/api/terminal-bg":
            with self.server._mutation_lock:
                if self.server._shutdown_requested:
                    self._send_json(HTTPStatus.SERVICE_UNAVAILABLE, {"ok": False, "error": "Theme Studio is closing"})
                    return
                try:
                    body = self._read_json_body()
                    if body.get("reset") is True:
                        shift_val = 0
                    else:
                        if "shift" not in body:
                            raise ConfigError("provide integer 'shift' (-100..100) or 'reset': true")
                        shift_val = body["shift"]
                    outcome = set_terminal_bg_action(
                        ctx,
                        shift_val,
                        label_prefix="studio terminal-bg",
                        public_only=self.server.public_only,
                    )
                    self._send_json(
                        HTTPStatus.OK,
                        _outcome_json(ctx, outcome, public_only=self.server.public_only),
                    )
                except (ValueError, TypeError, ConfigError, PaletteError, ThemeIOError, ThemeLockError) as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": self._safe_error(exc)})
            return

        if path == "/api/terminal":
            with self.server._mutation_lock:
                if self.server._shutdown_requested:
                    self._send_json(HTTPStatus.SERVICE_UNAVAILABLE, {"ok": False, "error": "Theme Studio is closing"})
                    return
                try:
                    body = self._read_json_body()
                    follow_main = bool(body.get("followMain"))
                    pal_raw = body.get("palette")
                    look_raw = body.get("lookId")
                    bg_raw = body.get("bgShift")
                    sf_raw = body.get("surface")
                    pr_raw = body.get("prompt")
                    dc_raw = body.get("dircolors")
                    if sf_raw is not None and (not isinstance(sf_raw, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in sf_raw.items())):
                        raise ConfigError("'surface' must be an object mapping slot to color token")
                    if pr_raw is not None and (not isinstance(pr_raw, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in pr_raw.items())):
                        raise ConfigError("'prompt' must be an object mapping segment to style string")
                    if dc_raw is not None and (not isinstance(dc_raw, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in dc_raw.items())):
                        raise ConfigError("'dircolors' must be an object mapping category to style string")
                    outcome = apply_terminal_action(
                        ctx,
                        palette_id=str(pal_raw).strip() if isinstance(pal_raw, str) and pal_raw.strip() else None,
                        bg_shift=bg_raw if bg_raw is not None else None,
                        surface_roles=sf_raw,
                        prompt_roles=pr_raw,
                        dircolor_roles=dc_raw,
                        look_id=str(look_raw).strip() if isinstance(look_raw, str) and look_raw.strip() else None,
                        follow_main=follow_main,
                        label_prefix="studio terminal",
                        public_only=self.server.public_only,
                    )
                    self._send_json(
                        HTTPStatus.OK,
                        _outcome_json(ctx, outcome, public_only=self.server.public_only),
                    )
                except (ValueError, TypeError, ConfigError, PaletteError, ThemeIOError, ThemeLockError) as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": self._safe_error(exc)})
            return

        if path == "/api/looks/save":
            if self.server.public_only:
                self._send_json(
                    HTTPStatus.FORBIDDEN,
                    {"ok": False, "error": "saving private looks is disabled in --public mode"},
                )
                return
            with self.server._mutation_lock:
                if self.server._shutdown_requested:
                    self._send_json(HTTPStatus.SERVICE_UNAVAILABLE, {"ok": False, "error": "Theme Studio is closing"})
                    return
                try:
                    body = self._read_json_body()
                    name = body.get("name")
                    if not isinstance(name, str) or not name.strip():
                        raise ConfigError("missing look 'name'")
                    pal_raw = body.get("palette")
                    sf_raw = body.get("surface")
                    pr_raw = body.get("prompt")
                    dc_raw = body.get("dircolors")
                    if sf_raw is not None and (not isinstance(sf_raw, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in sf_raw.items())):
                        raise ConfigError("'surface' must be an object of strings")
                    if pr_raw is not None and (not isinstance(pr_raw, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in pr_raw.items())):
                        raise ConfigError("'prompt' must be an object of strings")
                    if dc_raw is not None and (not isinstance(dc_raw, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in dc_raw.items())):
                        raise ConfigError("'dircolors' must be an object of strings")
                    raw_id = body.get("id") if isinstance(body.get("id"), str) and body.get("id").strip() else None
                    saved_id = raw_id.strip().lower() if raw_id else slugify_look_name(name)
                    outcome = save_look_action(
                        ctx,
                        name=name,
                        look_id=raw_id,
                        palette_id=str(pal_raw).strip() if isinstance(pal_raw, str) and pal_raw.strip() else None,
                        bg_shift=body.get("bgShift") if body.get("bgShift") is not None else None,
                        surface_roles=sf_raw,
                        prompt_roles=pr_raw,
                        dircolor_roles=dc_raw,
                        description=str(body.get("description") or ""),
                        apply_now=body.get("apply", True) is not False,
                        public_only=self.server.public_only,
                    )
                    resp_payload = _outcome_json(ctx, outcome, public_only=self.server.public_only)
                    if not self.server.public_only:
                        resp_payload["savedLookId"] = saved_id
                    self._send_json(HTTPStatus.OK, resp_payload)
                except (ValueError, TypeError, ConfigError, PaletteError, ThemeIOError, ThemeLockError) as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": self._safe_error(exc)})
            return

        if path == "/api/looks/delete":
            if self.server.public_only:
                self._send_json(
                    HTTPStatus.FORBIDDEN,
                    {"ok": False, "error": "deleting private looks is disabled in --public mode"},
                )
                return
            with self.server._mutation_lock:
                if self.server._shutdown_requested:
                    self._send_json(HTTPStatus.SERVICE_UNAVAILABLE, {"ok": False, "error": "Theme Studio is closing"})
                    return
                try:
                    body = self._read_json_body()
                    lid = body.get("id")
                    if not isinstance(lid, str) or not lid.strip():
                        raise ConfigError("missing look 'id'")
                    outcome = delete_look_action(ctx, lid.strip(), public_only=self.server.public_only)
                    self._send_json(
                        HTTPStatus.OK,
                        _outcome_json(ctx, outcome, public_only=self.server.public_only),
                    )
                except (ValueError, TypeError, ConfigError, PaletteError, ThemeIOError, ThemeLockError) as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": self._safe_error(exc)})
            return

        if path == "/api/apply":
            with self.server._mutation_lock:
                if self.server._shutdown_requested:
                    self._send_json(HTTPStatus.SERVICE_UNAVAILABLE, {"ok": False, "error": "Theme Studio is closing"})
                    return
                try:
                    body = self._read_json_body()
                    scope = str(body.get("scope") or "main").strip().lower()
                    palette_id = str(body.get("palette") or "").strip()
                    if not palette_id:
                        raise ConfigError("missing 'palette'")

                    target_apps = resolve_scope_apps(scope)
                    if palette_id == "follow":
                        if target_apps is None:
                            outcome = follow_theme_action(
                                ctx,
                                follow_all=True,
                                label_prefix="studio follow",
                                public_only=self.server.public_only,
                            )
                        else:
                            outcome = follow_theme_action(
                                ctx,
                                apps=target_apps,
                                label_prefix=f"studio follow {scope}",
                                public_only=self.server.public_only,
                            )
                    else:
                        outcome = set_theme_action(
                            ctx,
                            palette_id,
                            apps=target_apps,
                            label_prefix=f"studio {scope}",
                            public_only=self.server.public_only,
                        )
                    self._send_json(
                        HTTPStatus.OK,
                        _outcome_json(ctx, outcome, public_only=self.server.public_only),
                    )
                except (ValueError, TypeError, ConfigError, PaletteError, ThemeIOError, ThemeLockError) as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": self._safe_error(exc)})
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "not found"})


def run_studio(
    ctx: TargetContext,
    *,
    port: int = 0,
    theme_id: str | None = None,
    open_browser: bool = True,
    public_only: bool = False,
    idle_timeout_s: float = DEFAULT_IDLE_TIMEOUT_SECONDS,
) -> int:
    """Launch ephemeral localhost Theme Studio server until Ctrl+C, Done click, or idle timeout."""
    catalog, _seed, _local, effective = load_state(ctx.repo_root, ctx.xdg_config_home)
    print_warnings(effective.warnings, home=ctx.home)
    if theme_id:
        if theme_id not in catalog.palettes:
            raise PaletteError(f"unknown palette '{theme_id}' (run 'theme list' to see available palettes)")
        if public_only and catalog.palettes[theme_id].source != "repo":
            raise PaletteError(
                f"palette '{theme_id}' is private and excluded under --public (choose a repo palette)"
            )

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
    idle_mins = max(1, round(idle_timeout_s / 60)) if idle_timeout_s > 0 else 0
    idle_note = f" (auto-stops after {idle_mins}m idle)" if idle_mins else ""
    print(f"{style('◆', CYAN, BOLD)} {style('Theme Studio', BOLD)} listening at {style(url, GREEN, BOLD)}")
    print(f"  {style(f'Press Ctrl+C or click Done in the browser to exit{idle_note}.', DIM)}")

    if open_browser:
        warn = _open_in_browser(ctx, url)
        if warn:
            print(f"{style('!', YELLOW, BOLD)} {warn}")

    try:
        server.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        print(f"\n{style('✓', GREEN)} Theme Studio closed.")
    finally:
        stop_watch.set()
        server.drain_mutations()
        server.server_close()
    return 0
