"""HTTP + SSE server for `labmem-print-ops` using Python 3 stdlib only."""

from __future__ import annotations

import argparse
import gzip
import hashlib
import hmac
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
from pathlib import Path
import queue
import sys
import threading
import time
from typing import Any
import urllib.parse

_TOOL_ROOT = Path(__file__).resolve().parent
if str(_TOOL_ROOT) not in sys.path:
    sys.path.insert(0, str(_TOOL_ROOT))

from print_ops_lib import (  # noqa: E402
    ConflictError,
    NotFoundError,
    PermissionDeniedError,
    PrintOpsError,
    ValidationError,
    utc_iso,
)
from print_ops_lib.db import PrintOpsDB, load_config  # noqa: E402
from print_ops_lib.feishu_cards import broadcast_card, build_card  # noqa: E402
from print_ops_lib.rbac import can_manage_consumables, can_manage_dispatch, require  # noqa: E402
from print_ops_lib.telemetry import demo_tick, ingest_telemetry, poll_bambu  # noqa: E402

WEB_DIR = _TOOL_ROOT / "web"

_STATIC_MIME_OVERRIDES: dict[str, str] = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".ico": "image/x-icon",
}

SESSION_COOKIE_NAME = "labmem_print_session"
_COMPRESSIBLE_MIME_PREFIXES: tuple[str, ...] = (
    "text/",
    "application/json",
    "application/javascript",
    "image/svg+xml",
)
_LOGIN_RATE_LIMIT = 10
_LOGIN_RATE_WINDOW = 300.0


class SSEBroker:
    """Bounded in-memory pub/sub broker for Server-Sent Events (`maxsize=64`)."""

    def __init__(self, max_queue_size: int = 64) -> None:
        self._max_queue_size = max(1, int(max_queue_size))
        self._lock = threading.Lock()
        self._clients: set[queue.Queue[tuple[str, dict[str, Any]] | None]] = set()

    def register(self) -> queue.Queue[tuple[str, dict[str, Any]] | None]:
        """Register a new SSE subscriber queue."""
        client_queue: queue.Queue[tuple[str, dict[str, Any]] | None] = queue.Queue(
            maxsize=self._max_queue_size
        )
        with self._lock:
            self._clients.add(client_queue)
        return client_queue

    def unregister(self, client_queue: queue.Queue[tuple[str, dict[str, Any]] | None]) -> None:
        """Remove an SSE subscriber queue."""
        with self._lock:
            self._clients.discard(client_queue)

    def client_count(self) -> int:
        """Return active SSE client count."""
        with self._lock:
            return len(self._clients)

    def broadcast(self, event_name: str, payload: dict[str, Any]) -> None:
        """Broadcast an event to all connected SSE clients without blocking."""
        with self._lock:
            clients = list(self._clients)
        for client_queue in clients:
            try:
                client_queue.put_nowait((event_name, payload))
            except queue.Full:
                try:
                    client_queue.get_nowait()
                except queue.Empty:
                    pass
                try:
                    client_queue.put_nowait((event_name, payload))
                except queue.Full:
                    pass

    def close_all(self) -> None:
        """Signal all connected SSE handlers to terminate cleanly."""
        with self._lock:
            clients = list(self._clients)
        for client_queue in clients:
            try:
                client_queue.put_nowait(None)
            except queue.Full:
                try:
                    client_queue.get_nowait()
                except queue.Empty:
                    pass
                try:
                    client_queue.put_nowait(None)
                except queue.Full:
                    pass


class PrintOpsHTTPServer(ThreadingHTTPServer):
    """Threaded HTTP server carrying shared `PrintOpsDB`, `SSEBroker`, and poller lifecycle."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        db: PrintOpsDB,
        *,
        web_dir: Path = WEB_DIR,
        keepalive_interval: float = 15.0,
        poll_interval: float = 0.0,
    ) -> None:
        self.db = db
        self.web_dir = web_dir
        self.broker = SSEBroker(max_queue_size=64)
        self.keepalive_interval = max(0.5, float(keepalive_interval))
        self.poll_interval = max(0.0, float(poll_interval))
        self.stop_event = threading.Event()
        self._poller_thread: threading.Thread | None = None
        auth_cfg = db.config.get("auth") if isinstance(db.config.get("auth"), dict) else {}
        self._auth_enabled = bool(auth_cfg.get("enabled", False))
        self._passcode = str(auth_cfg.get("passcode") or "")
        self._api_token = str(db.config.get("api_token") or auth_cfg.get("api_token") or "").strip()
        self._session_secret = str(auth_cfg.get("session_secret") or "")
        self._session_ttl = max(60, int(auth_cfg.get("session_ttl_seconds") or 2592000))
        self._login_lock = threading.Lock()
        self._login_failures: dict[str, list[float]] = {}
        self._rev_lock = threading.Lock()
        self._state_rev = 1
        super().__init__(server_address, PrintOpsRequestHandler)
        if self.poll_interval > 0:
            self._poller_thread = threading.Thread(
                target=self._poll_loop,
                name="labmem-print-ops-bambu-poller",
                daemon=True,
            )
            self._poller_thread.start()

    def make_session_token(self) -> str:
        """Create an HMAC-SHA256 signed expiry token for the session cookie."""
        exp = int(time.time()) + self._session_ttl
        sig = hmac.new(
            self._session_secret.encode("utf-8"),
            f"labmem-v1:{exp}".encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        return f"{exp}.{sig}"

    def verify_session_token(self, token: str) -> bool:
        """Verify HMAC signature and expiration of a session cookie token."""
        if not token or not self._session_secret or "." not in token:
            return False
        exp_str, sig = token.split(".", 1)
        try:
            exp = int(exp_str)
        except ValueError:
            return False
        if exp <= int(time.time()):
            return False
        expected = hmac.new(
            self._session_secret.encode("utf-8"),
            f"labmem-v1:{exp}".encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        return hmac.compare_digest(sig, expected)

    def _prune_login_failures(self, client_ip: str, now_ts: float) -> list[float]:
        cutoff = now_ts - _LOGIN_RATE_WINDOW
        recent = [t for t in self._login_failures.get(client_ip, []) if t > cutoff]
        if recent:
            self._login_failures[client_ip] = recent
        else:
            self._login_failures.pop(client_ip, None)
        return recent

    def check_rate_limited(self, client_ip: str) -> bool:
        """Return True if client IP exceeded max failed login attempts in window."""
        with self._login_lock:
            return len(self._prune_login_failures(client_ip, time.time())) >= _LOGIN_RATE_LIMIT

    def record_login_failure(self, client_ip: str) -> None:
        with self._login_lock:
            now_ts = time.time()
            recent = self._prune_login_failures(client_ip, now_ts)
            recent.append(now_ts)
            self._login_failures[client_ip] = recent

    def clear_login_failures(self, client_ip: str) -> None:
        with self._login_lock:
            self._login_failures.pop(client_ip, None)

    def current_state_rev(self) -> int:
        """Return the current monotonically increasing state revision number."""
        with self._rev_lock:
            return self._state_rev

    def next_state_rev(self) -> int:
        """Increment and return the next monotonically increasing state revision number."""
        with self._rev_lock:
            self._state_rev += 1
            return self._state_rev

    def _poll_loop(self) -> None:
        while not self.stop_event.wait(self.poll_interval):
            has_source = bool(
                self.db.config.get("bambu_fleet_path")
                or self.db.config.get("bambu_status_path")
            )
            if not has_source:
                continue
            try:
                res = poll_bambu(self.db, self.db.config)
                updated_printers = res.get("printers") or []
                if res.get("updated_count"):
                    self.emit_state_update(
                        "bambu_poll",
                        extra={"printers": [_compact_printer_snapshot(p) for p in updated_printers]},
                    )
            except Exception:
                # Never crash background poller thread
                continue

    def emit_state_update(self, reason: str, *, extra: dict[str, Any] | None = None) -> int:
        """Broadcast an SSE `state_update` event with revision counter and optional delta payload."""
        rev = self.next_state_rev()
        payload: dict[str, Any] = {
            "reason": reason,
            "rev": rev,
            "updated_at": utc_iso(),
        }
        if extra:
            payload.update(extra)
        self.broker.broadcast("state_update", payload)
        return rev

    def handle_error(self, request: Any, client_address: Any) -> None:
        """Suppress benign client-disconnect socket errors; report unexpected ones."""
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionResetError, ConnectionAbortedError, BrokenPipeError)):
            return
        super().handle_error(request, client_address)

    def shutdown(self) -> None:
        """Stop poller and SSE streams before shutting down HTTP accept loop."""
        self.stop_event.set()
        self.broker.close_all()
        super().shutdown()

    def server_close(self) -> None:
        """Ensure background threads stop and sockets close cleanly."""
        self.stop_event.set()
        self.broker.close_all()
        super().server_close()
        if self._poller_thread and self._poller_thread.is_alive():
            self._poller_thread.join(timeout=2.0)


def _pick_fields(source: dict[str, Any], allowed_keys: tuple[str, ...]) -> dict[str, Any]:
    return {key: source[key] for key in allowed_keys if key in source}


_COMPACT_PRINTER_KEYS: tuple[str, ...] = (
    "printer_id",
    "state",
    "plate_status",
    "active_material",
    "active_filament_subtype",
    "active_color",
    "active_color_hex",
    "active_filament_source",
    "ams_trays",
    "telemetry",
    "telemetry_history",
    "active_job_id",
    "active_job",
    "updated_at",
)


def _compact_printer_snapshot(printer: dict[str, Any]) -> dict[str, Any]:
    return _pick_fields(printer, _COMPACT_PRINTER_KEYS)


class PrintOpsRequestHandler(BaseHTTPRequestHandler):
    """HTTP/1.1 request handler for static dashboard assets, JSON APIs, and SSE."""

    server: PrintOpsHTTPServer
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:
        # Keep stdout clean for CLI / test runner; optionally silence noisy HTTP access logs
        return

    def _actor_id(self, query: dict[str, list[str]]) -> str:
        header_val = self.headers.get("X-LabMem-Actor")
        if header_val is not None and header_val.strip():
            return header_val.strip()
        q_vals = query.get("actor")
        if q_vals and q_vals[0].strip():
            return q_vals[0].strip()
        return ""

    def _client_ip(self) -> str:
        real_ip = (self.headers.get("X-Real-IP") or "").strip()
        if real_ip:
            return real_ip.split(",")[0].strip()
        return str(self.client_address[0]) if self.client_address else "unknown"

    def _is_https(self) -> bool:
        proto = (self.headers.get("X-Forwarded-Proto") or "").split(",")[0].strip().lower()
        return proto == "https"

    def _bearer_token(self) -> str:
        auth_hdr = (self.headers.get("Authorization") or "").strip()
        if auth_hdr.lower().startswith("bearer "):
            return auth_hdr[7:].strip()
        return (self.headers.get("X-LabMem-Token") or "").strip()

    def _session_cookie(self) -> str:
        raw_cookie = self.headers.get("Cookie") or ""
        if not raw_cookie:
            return ""
        jar = SimpleCookie()
        try:
            jar.load(raw_cookie)
        except Exception:
            return ""
        morsel = jar.get(SESSION_COOKIE_NAME)
        return morsel.value if morsel else ""

    def _is_authenticated(self) -> bool:
        if not self.server._auth_enabled:
            return True
        tok = self._bearer_token()
        if tok and self.server._api_token and hmac.compare_digest(tok, self.server._api_token):
            return True
        cookie_tok = self._session_cookie()
        if cookie_tok and self.server.verify_session_token(cookie_tok):
            return True
        return False

    def _require_auth(self) -> bool:
        if self._is_authenticated():
            return True
        self._send_json(
            401,
            {"ok": False, "auth_required": True, "error": "需要队内访问口令"},
        )
        return False

    def _make_cookie_header(self, value: str, max_age: int) -> str:
        parts = [
            f"{SESSION_COOKIE_NAME}={value}",
            "Path=/",
            "HttpOnly",
            "SameSite=Lax",
            f"Max-Age={max_age}",
        ]
        if self._is_https():
            parts.append("Secure")
        return "; ".join(parts)

    def _accepts_gzip(self) -> bool:
        return "gzip" in (self.headers.get("Accept-Encoding") or "").lower()

    def _send_security_headers(self) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "same-origin")

    def _read_json_body(self, *, allow_empty: bool = False) -> dict[str, Any]:
        length_hdr = self.headers.get("Content-Length")
        if not length_hdr:
            if allow_empty:
                return {}
            raise ValidationError("请求体不能为空")
        try:
            length = int(length_hdr)
        except ValueError as exc:
            raise ValidationError("无效的 Content-Length") from exc
        if length == 0:
            if allow_empty:
                return {}
            raise ValidationError("请求体不能为空")
        if length > 10 * 1024 * 1024:
            raise ValidationError("请求体超过 10MB 限制")
        raw = self.rfile.read(length)
        if not raw.strip():
            if allow_empty:
                return {}
            raise ValidationError("请求体不能为空")
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValidationError(f"JSON 请求体解析失败：{exc}") from exc
        if not isinstance(parsed, dict):
            raise ValidationError("JSON 请求体必须为对象")
        return parsed

    def _send_json(
        self,
        status_code: int,
        payload: dict[str, Any],
        extra_headers: list[tuple[str, str]] | None = None,
        *,
        head_only: bool = False,
    ) -> None:
        encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        use_gzip = len(encoded) >= 512 and self._accepts_gzip()
        body = gzip.compress(encoded, compresslevel=6) if use_gzip else encoded
        has_etag = bool(extra_headers and any(k.lower() == "etag" for k, _ in extra_headers))
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        if use_gzip:
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Vary", "Accept-Encoding")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache" if has_etag else "no-store")
        self._send_security_headers()
        if extra_headers:
            for k, v in extra_headers:
                self.send_header(k, v)
        self.end_headers()
        if not head_only:
            self.wfile.write(body)

    def _send_error_json(self, exc: Exception) -> None:
        if isinstance(exc, PermissionDeniedError) or isinstance(exc, PermissionError):
            status = 403
        elif isinstance(exc, NotFoundError) or isinstance(exc, LookupError):
            status = 404
        elif isinstance(exc, ConflictError):
            status = 409
        elif isinstance(exc, ValidationError) or isinstance(exc, ValueError):
            status = 400
        elif isinstance(exc, PrintOpsError):
            status = int(exc.status_code or 400)
        else:
            status = 500
        self._send_json(status, {"ok": False, "error": str(exc)})

    def _send_file(self, file_path: Path, *, content_type: str | None = None, head_only: bool = False) -> None:
        stat = file_path.stat()
        etag = f'W/"{stat.st_size}-{stat.st_mtime_ns}"'
        if (self.headers.get("If-None-Match") or "").strip() == etag:
            self.send_response(HTTPStatus.NOT_MODIFIED)
            self.send_header("ETag", etag)
            self.send_header("Cache-Control", "no-cache")
            self._send_security_headers()
            self.end_headers()
            return
        data = file_path.read_bytes()
        mime = content_type
        if not mime:
            suffix = file_path.suffix.lower()
            mime = _STATIC_MIME_OVERRIDES.get(suffix) or (
                mimetypes.guess_type(str(file_path))[0] or "application/octet-stream"
            )
        compressible = any(mime.startswith(prefix) for prefix in _COMPRESSIBLE_MIME_PREFIXES)
        use_gzip = compressible and len(data) >= 512 and self._accepts_gzip()
        body = gzip.compress(data, compresslevel=6) if use_gzip else data
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", mime)
        self.send_header("ETag", etag)
        if use_gzip:
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Vary", "Accept-Encoding")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self._send_security_headers()
        self.end_headers()
        if not head_only:
            self.wfile.write(body)

    def _serve_static(self, rel_path: str, *, head_only: bool = False) -> None:
        web_root = self.server.web_dir.resolve(strict=False)
        target_rel = "index.html" if rel_path in ("", "/") else rel_path.lstrip("/")
        candidate = (web_root / target_rel).resolve(strict=False)
        if not candidate.is_relative_to(web_root) or not candidate.is_file():
            self._send_json(404, {"ok": False, "error": "静态资源不存在"}, head_only=head_only)
            return
        self._send_file(candidate, head_only=head_only)

    def _handle_sse(self) -> None:
        client_queue = self.server.broker.register()
        try:
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.send_header("X-Accel-Buffering", "no")
            self.end_headers()

            hello_payload = json.dumps(
                {"ok": True, "reason": "connected", "updated_at": utc_iso()},
                ensure_ascii=False,
            )
            self.wfile.write(f"event: hello\ndata: {hello_payload}\n\n".encode("utf-8"))
            self.wfile.flush()

            while not self.server.stop_event.is_set():
                try:
                    msg = client_queue.get(timeout=self.server.keepalive_interval)
                except queue.Empty:
                    self.wfile.write(b": keepalive\n\n")
                    self.wfile.flush()
                    continue
                if msg is None:
                    break
                event_name, payload = msg
                encoded_data = json.dumps(payload, ensure_ascii=False)
                chunk = f"event: {event_name}\ndata: {encoded_data}\n\n".encode("utf-8")
                self.wfile.write(chunk)
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            return
        finally:
            self.server.broker.unregister(client_queue)

    def do_HEAD(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = urllib.parse.unquote(parsed.path)
        if not path.startswith("/api/"):
            self._serve_static(path, head_only=True)
            return
        if path == "/api/health":
            summary = self.server.db.health_summary(
                sse_clients=self.server.broker.client_count()
            )
            if self.server._auth_enabled and not self._is_authenticated():
                public_summary = {
                    "status": summary["status"],
                    "printers_count": summary["printers_count"],
                    "sse_clients": summary["sse_clients"],
                }
                self._send_json(200, {"ok": True, **public_summary, "data": public_summary}, head_only=True)
            else:
                self._send_json(200, {"ok": True, **summary, "data": summary}, head_only=True)
            return
        self._send_json(405, {"ok": False, "error": "Method Not Allowed"}, head_only=True)

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = urllib.parse.unquote(parsed.path)
        query = urllib.parse.parse_qs(parsed.query)
        actor_id = self._actor_id(query)

        if not path.startswith("/api/"):
            self._serve_static(path)
            return

        if path == "/api/health":
            summary = self.server.db.health_summary(
                sse_clients=self.server.broker.client_count()
            )
            if self.server._auth_enabled and not self._is_authenticated():
                public_summary = {
                    "status": summary["status"],
                    "printers_count": summary["printers_count"],
                    "sse_clients": summary["sse_clients"],
                }
                self._send_json(200, {"ok": True, **public_summary, "data": public_summary})
            else:
                self._send_json(200, {"ok": True, **summary, "data": summary})
            return

        if path == "/api/auth/status":
            self._send_json(
                200,
                {
                    "ok": True,
                    "data": {
                        "enabled": self.server._auth_enabled,
                        "authenticated": self._is_authenticated(),
                    },
                },
            )
            return

        if not self._require_auth():
            return

        if path == "/api/stream":
            self._handle_sse()
            return

        try:
            if path == "/api/bootstrap":
                rev = self.server.current_state_rev()
                actor_tag = urllib.parse.quote(actor_id, safe="") if actor_id else "anon"
                etag = f'W/"boot-{rev}-{actor_tag}"'
                if (self.headers.get("If-None-Match") or "").strip() == etag:
                    self.send_response(HTTPStatus.NOT_MODIFIED)
                    self.send_header("ETag", etag)
                    self.send_header("Cache-Control", "no-cache")
                    self._send_security_headers()
                    self.end_headers()
                    return
                payload = self.server.db.bootstrap_payload(actor_id)
                payload["state_rev"] = rev
                self._send_json(
                    200,
                    {"ok": True, "data": payload},
                    extra_headers=[("ETag", etag)],
                )
                return

            if path == "/api/fleet":
                self._send_json(200, {"ok": True, "data": self.server.db.fleet_status()})
                return

            if path == "/api/printers":
                self._send_json(200, {"ok": True, "data": self.server.db.list_printers()})
                return

            if path == "/api/jobs":
                printer_filter = query.get("printer_id", [None])[0]
                status_filter = query.get("status", [None])[0]
                jobs = self.server.db.list_jobs(
                    printer_id=printer_filter, status=status_filter
                )
                self._send_json(200, {"ok": True, "data": jobs})
                return

            if path.startswith("/api/jobs/") and path.endswith("/preview"):
                parts = [p for p in path.split("/") if p]
                # ["api", "jobs", "<job_id>", "preview"]
                if len(parts) == 4:
                    job_id = parts[2]
                    preview_path = self.server.db.resolve_safe_job_preview_path(job_id)
                    self._send_file(preview_path)
                    return

            if path == "/api/spools":
                self._send_json(200, {"ok": True, "data": self.server.db.list_spools()})
                return

            if path == "/api/work-orders":
                status_filter = query.get("status", [None])[0]
                printer_filter = query.get("printer_id", [None])[0]
                tickets = self.server.db.list_work_orders(
                    status=status_filter, printer_id=printer_filter
                )
                self._send_json(200, {"ok": True, "data": tickets})
                return

            if path == "/api/members":
                self._send_json(200, {"ok": True, "data": self.server.db.list_members()})
                return

            if path == "/api/feishu/card":
                kind = query.get("kind", ["fleet"])[0]
                entity_id = query.get("id", [None])[0]
                card_data = build_card(self.server.db, kind, entity_id)
                self._send_json(200, {"ok": True, "data": card_data})
                return

            self._send_json(404, {"ok": False, "error": f"未知接口：{path}"})
        except Exception as exc:
            self._send_error_json(exc)

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = urllib.parse.unquote(parsed.path)
        query = urllib.parse.parse_qs(parsed.query)
        parts = [p for p in path.split("/") if p]

        if path == "/api/auth/login":
            try:
                if not self.server._auth_enabled:
                    self._send_json(200, {"ok": True, "data": {"enabled": False, "authenticated": True}})
                    return
                ip = self._client_ip()
                if self.server.check_rate_limited(ip):
                    self._send_json(429, {"ok": False, "error": "尝试次数过多，请 5 分钟后再试"})
                    return
                body = self._read_json_body(allow_empty=True)
                passcode = str(body.get("passcode") or "")
                expected = self.server._passcode
                if not expected or not hmac.compare_digest(passcode.encode("utf-8"), expected.encode("utf-8")):
                    self.server.record_login_failure(ip)
                    self._send_json(401, {"ok": False, "auth_required": True, "error": "访问口令错误"})
                    return
                self.server.clear_login_failures(ip)
                token = self.server.make_session_token()
                cookie_hdr = self._make_cookie_header(token, self.server._session_ttl)
                self._send_json(
                    200,
                    {"ok": True, "data": {"enabled": True, "authenticated": True}},
                    extra_headers=[("Set-Cookie", cookie_hdr)],
                )
            except Exception as exc:
                self._send_error_json(exc)
            return

        if path == "/api/auth/logout":
            cookie_hdr = self._make_cookie_header("", 0)
            self._send_json(
                200,
                {"ok": True, "data": {"enabled": self.server._auth_enabled, "authenticated": not self.server._auth_enabled}},
                extra_headers=[("Set-Cookie", cookie_hdr)],
            )
            return

        if not self._require_auth():
            return

        actor = self.server.db.resolve_actor(self._actor_id(query))

        try:
            # /api/callback
            if path == "/api/callback":
                body = self._read_json_body()
                raw_action = str(body.get("action") or "").strip()
                entity_id = str(body.get("entity_id") or "").strip()
                idem_key = str(body.get("idempotency_key") or "").strip()
                if not raw_action or not entity_id or not idem_key or "version" not in body:
                    raise ValidationError("callback 缺少 action / entity_id / version / idempotency_key")
                try:
                    version = int(body["version"])
                except (TypeError, ValueError) as exc:
                    raise ValidationError("callback version 必须为整数") from exc
                cb_actor = self._actor_id(query) or str(body.get("actor_feishu_id") or "").strip()
                res = self.server.db.handle_callback(
                    action=raw_action,
                    entity_id=entity_id,
                    version=version,
                    idempotency_key=idem_key,
                    actor_feishu_id=cb_actor,
                    conversation_id=body.get("conversation_id"),
                )
                self.server.emit_state_update(f"callback:{raw_action}")
                self._send_json(200, {"ok": True, "data": res})
                return

            # /api/printers/<printer_id>/plate
            if len(parts) == 4 and parts[:2] == ["api", "printers"] and parts[3] == "plate":
                body = self._read_json_body()
                result = self.server.db.mark_plate_swap(
                    parts[2],
                    plate_status=body.get("plate_status") or "",
                    note=body.get("note") or "",
                    notify_captain_mech_lead=bool(body.get("notify_captain_mech_lead", False)),
                    actor=actor,
                )
                if body.get("notify_feishu"):
                    cfg = self.server.db.config
                    can_deliver = bool(
                        cfg.get("feishu_webhook_url") or self.server.db.has_openclaw_credentials()
                    )
                    try:
                        result["feishu_delivery"] = broadcast_card(
                            self.server.db,
                            cfg,
                            kind="fleet",
                            entity_id=result["printer"]["printer_id"],
                            dry_run=not can_deliver,
                        )
                    except Exception as feishu_exc:
                        result["feishu_delivery"] = {"delivered": False, "error": str(feishu_exc)}
                self.server.emit_state_update("plate_swap")
                self._send_json(200, {"ok": True, "data": result})
                return

            # /api/printers/<printer_id>/filament
            if len(parts) == 4 and parts[:2] == ["api", "printers"] and parts[3] == "filament":
                body = self._read_json_body()
                result = self.server.db.set_printer_filament(
                    parts[2],
                    material_type=str(body.get("material_type") or ""),
                    filament_subtype=str(body.get("filament_subtype") or ""),
                    color=str(body.get("color") or ""),
                    color_hex=str(body.get("color_hex") or ""),
                    spool_id=body.get("spool_id"),
                    ams_trays=body.get("ams_trays"),
                    source=str(body.get("source") or "manual"),
                    actor=actor,
                )
                self.server.emit_state_update("printer_filament_updated")
                self._send_json(200, {"ok": True, "data": result})
                return

            # /api/alerts/spaghetti
            if path == "/api/alerts/spaghetti":
                require(
                    can_manage_dispatch(actor) or can_manage_consumables(actor),
                    "当前角色无权上报炒面告警",
                )
                body = self._read_json_body()
                target_pid = str(body.get("printer_id") or body.get("dev_id") or self.server.db.bambu_default_printer_id)
                result = self.server.db.record_spaghetti_alert(
                    target_pid,
                    confidence=float(body.get("confidence") or 0.0),
                    consecutive=int(body.get("consecutive") or 0),
                    label=str(body.get("label") or "spaghetti"),
                    note=str(body.get("note") or ""),
                    evidence_path=str(body.get("evidence_path") or ""),
                    auto_pause_state=bool(body.get("auto_pause_state", False)),
                )
                self.server.emit_state_update("spaghetti_alert")
                self._send_json(200, {"ok": True, "data": result})
                return

            # /api/telemetry/ingest
            if path == "/api/telemetry/ingest":
                require(can_manage_dispatch(actor), "当前角色无权上报遥测数据")
                body = self._read_json_body()
                result = ingest_telemetry(self.server.db, body)
                updated_list = result.get("printers") if isinstance(result, dict) and result.get("fleet") else [result]
                self.server.emit_state_update(
                    "telemetry_ingest",
                    extra={"printers": [_compact_printer_snapshot(p) for p in (updated_list or []) if isinstance(p, dict)]},
                )
                self._send_json(200, {"ok": True, "data": result})
                return

            # /api/telemetry/poll-bambu
            if path == "/api/telemetry/poll-bambu":
                require(can_manage_dispatch(actor), "当前角色无权触发 Bambu 遥测轮询")
                self._read_json_body(allow_empty=True)
                result = poll_bambu(self.server.db, self.server.db.config)
                if result.get("updated_count"):
                    self.server.emit_state_update(
                        "telemetry_poll",
                        extra={"printers": [_compact_printer_snapshot(p) for p in (result.get("printers") or []) if isinstance(p, dict)]},
                    )
                self._send_json(200, {"ok": True, "data": result})
                return

            # /api/telemetry/demo-tick
            if path == "/api/telemetry/demo-tick":
                require(can_manage_dispatch(actor), "当前角色无权触发演示遥测心跳")
                self._read_json_body(allow_empty=True)
                result = demo_tick(self.server.db)
                self.server.emit_state_update(
                    "telemetry_demo_tick",
                    extra={"printers": [_compact_printer_snapshot(p) for p in (result.get("printers") or []) if isinstance(p, dict)]},
                )
                self._send_json(200, {"ok": True, "data": result})
                return

            # /api/jobs/import-manifest
            if path == "/api/jobs/import-manifest":
                body = self._read_json_body()
                result = self.server.db.import_manifest(
                    manifest=body.get("manifest"),
                    manifest_path=body.get("manifest_path"),
                    csv_text=body.get("csv_text"),
                    batch_id=str(body.get("batch_id") or ""),
                    actor=actor,
                )
                if result.get("imported_count"):
                    self.server.emit_state_update("manifest_imported")
                self._send_json(200, {"ok": True, "data": result})
                return

            # /api/jobs
            if path == "/api/jobs":
                body = self._read_json_body()
                allowed = (
                    "title",
                    "part_code",
                    "printer_id",
                    "priority",
                    "queue_order",
                    "material_type",
                    "filament_subtype",
                    "spool_id",
                    "estimated_grams",
                    "estimated_min",
                    "plate_name",
                    "plate_index",
                    "plate_total",
                    "batch_id",
                    "threemf_path",
                    "preview_image_path",
                    "vehicle",
                    "subsystem",
                    "revision",
                    "parts",
                    "qa_checklist",
                    "blockers",
                    "assigned_to",
                    "rework_of_job_id",
                    "rework_count",
                    "rework_reason",
                    "qa_note",
                    "notes",
                )
                kwargs = _pick_fields(body, allowed)
                if "title" not in kwargs or "printer_id" not in kwargs:
                    raise ValidationError("创建打印任务必须提供 title 和 printer_id")
                job = self.server.db.create_job(**kwargs, actor=actor)
                self.server.emit_state_update("job_created")
                self._send_json(200, {"ok": True, "data": job})
                return

            # /api/jobs/<job_id>/move
            if len(parts) == 4 and parts[:2] == ["api", "jobs"] and parts[3] == "move":
                body = self._read_json_body()
                job = self.server.db.move_job(
                    parts[2],
                    direction=body.get("direction"),
                    queue_order=body.get("queue_order"),
                    actor=actor,
                )
                self.server.emit_state_update("job_moved")
                self._send_json(200, {"ok": True, "data": job})
                return

            # /api/jobs/<job_id>/status
            if len(parts) == 4 and parts[:2] == ["api", "jobs"] and parts[3] == "status":
                body = self._read_json_body()
                if "status" not in body:
                    raise ValidationError("缺少 status 字段")
                result = self.server.db.transition_job_status(
                    parts[2],
                    body["status"],
                    actual_grams=body.get("actual_grams"),
                    rework_reason=body.get("rework_reason"),
                    qa_note=body.get("qa_note"),
                    verified_by=body.get("verified_by"),
                    create_rework_job=bool(body.get("create_rework_job", False)),
                    notify_captain_mech_lead=body.get("notify_captain_mech_lead"),
                    actor=actor,
                )
                self.server.emit_state_update("job_status_changed")
                self._send_json(200, {"ok": True, "data": result})
                return

            # /api/spools
            if path == "/api/spools":
                body = self._read_json_body()
                allowed = (
                    "spool_id",
                    "material_type",
                    "filament_subtype",
                    "brand",
                    "color",
                    "color_hex",
                    "initial_grams",
                    "remaining_grams",
                    "low_threshold_grams",
                    "status",
                    "mounted_printer_id",
                    "location",
                )
                kwargs = _pick_fields(body, allowed)
                if "material_type" not in kwargs:
                    raise ValidationError("添加料盘必须提供 material_type")
                spool = self.server.db.add_spool(**kwargs, actor=actor)
                self.server.emit_state_update("spool_added")
                self._send_json(200, {"ok": True, "data": spool})
                return

            # /api/spools/<spool_id>/adjust
            if len(parts) == 4 and parts[:2] == ["api", "spools"] and parts[3] == "adjust":
                body = self._read_json_body()
                result = self.server.db.adjust_spool(
                    parts[2],
                    delta_grams=body.get("delta_grams"),
                    remaining_grams=body.get("remaining_grams"),
                    reason=str(body.get("reason") or "manual_adjust"),
                    actor=actor,
                )
                self.server.emit_state_update("spool_adjusted")
                self._send_json(200, {"ok": True, "data": result})
                return

            # /api/work-orders
            if path == "/api/work-orders":
                body = self._read_json_body()
                allowed = (
                    "kind",
                    "severity",
                    "printer_id",
                    "job_id",
                    "title",
                    "description",
                    "to_member_ids",
                )
                kwargs = _pick_fields(body, allowed)
                if "title" not in kwargs:
                    raise ValidationError("创建工单必须提供 title")
                ticket = self.server.db.create_work_order(**kwargs, actor=actor)
                self.server.emit_state_update("work_order_created")
                self._send_json(200, {"ok": True, "data": ticket})
                return

            # /api/members
            if path == "/api/members":
                body = self._read_json_body()
                allowed = ("feishu_id", "display_name", "roles", "tags", "active")
                kwargs = _pick_fields(body, allowed)
                if "feishu_id" not in kwargs or "display_name" not in kwargs:
                    raise ValidationError("成员操作必须提供 feishu_id 和 display_name")
                member = self.server.db.upsert_member(**kwargs, actor=actor)
                self.server.emit_state_update("member_upserted")
                self._send_json(200, {"ok": True, "data": member})
                return

            # /api/feishu/broadcast
            if path == "/api/feishu/broadcast":
                require(can_manage_dispatch(actor), "当前角色无权向飞书推送卡片")
                body = self._read_json_body()
                kind = body.get("kind") or "fleet"
                entity_id = body.get("id")
                dry_run = True if "dry_run" not in body else bool(body["dry_run"])
                result = broadcast_card(
                    self.server.db,
                    self.server.db.config,
                    kind=kind,
                    entity_id=entity_id,
                    dry_run=dry_run,
                )
                self._send_json(200, {"ok": True, "data": result})
                return

            self._send_json(404, {"ok": False, "error": f"未知接口：{path}"})
        except Exception as exc:
            self._send_error_json(exc)

    def do_PATCH(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = urllib.parse.unquote(parsed.path)
        query = urllib.parse.parse_qs(parsed.query)
        if not self._require_auth():
            return
        actor = self.server.db.resolve_actor(self._actor_id(query))
        parts = [p for p in path.split("/") if p]

        try:
            # /api/printers/<printer_id>
            if len(parts) == 3 and parts[:2] == ["api", "printers"]:
                body = self._read_json_body()
                allowed = (
                    "name",
                    "model",
                    "default_material",
                    "active_material",
                    "active_filament_subtype",
                    "active_color",
                    "active_color_hex",
                    "active_filament_source",
                    "filament_subtype",
                    "nozzle_mm",
                    "build_volume_mm",
                    "exclusion_zone",
                    "bambu_device_id",
                    "lan_ip",
                    "ams_slots",
                    "ams_trays",
                    "state",
                    "plate_status",
                    "plate_note",
                    "mounted_spool_id",
                )
                printer = self.server.db.update_printer(
                    parts[2], actor=actor, **_pick_fields(body, allowed)
                )
                self.server.emit_state_update("printer_updated")
                self._send_json(200, {"ok": True, "data": printer})
                return

            # /api/jobs/<job_id>
            if len(parts) == 3 and parts[:2] == ["api", "jobs"]:
                body = self._read_json_body()
                allowed = (
                    "title",
                    "part_code",
                    "printer_id",
                    "priority",
                    "material_type",
                    "filament_subtype",
                    "spool_id",
                    "estimated_grams",
                    "actual_grams",
                    "estimated_min",
                    "plate_name",
                    "plate_index",
                    "plate_total",
                    "batch_id",
                    "threemf_path",
                    "preview_image_path",
                    "vehicle",
                    "subsystem",
                    "revision",
                    "parts",
                    "qa_checklist",
                    "blockers",
                    "assigned_to",
                    "verified_by",
                    "qa_note",
                    "notes",
                )
                job = self.server.db.update_job(
                    parts[2], actor=actor, **_pick_fields(body, allowed)
                )
                self.server.emit_state_update("job_updated")
                self._send_json(200, {"ok": True, "data": job})
                return

            # /api/spools/<spool_id>
            if len(parts) == 3 and parts[:2] == ["api", "spools"]:
                body = self._read_json_body()
                allowed = (
                    "material_type",
                    "filament_subtype",
                    "brand",
                    "color",
                    "color_hex",
                    "initial_grams",
                    "remaining_grams",
                    "low_threshold_grams",
                    "status",
                    "mounted_printer_id",
                    "location",
                )
                spool = self.server.db.update_spool(
                    parts[2], actor=actor, **_pick_fields(body, allowed)
                )
                self.server.emit_state_update("spool_updated")
                self._send_json(200, {"ok": True, "data": spool})
                return

            # /api/work-orders/<ticket_id>
            if len(parts) == 3 and parts[:2] == ["api", "work-orders"]:
                body = self._read_json_body()
                allowed = ("status", "severity", "resolution_note", "description", "title")
                ticket = self.server.db.update_work_order(
                    parts[2], actor=actor, **_pick_fields(body, allowed)
                )
                self.server.emit_state_update("work_order_updated")
                self._send_json(200, {"ok": True, "data": ticket})
                return

            # /api/members/<feishu_id>/roles
            if len(parts) == 4 and parts[:2] == ["api", "members"] and parts[3] == "roles":
                body = self._read_json_body()
                if "roles" not in body or not isinstance(body["roles"], list):
                    raise ValidationError("必须提供 roles 数组")
                member = self.server.db.set_member_roles(
                    parts[2], body["roles"], actor=actor
                )
                self.server.emit_state_update("member_roles_updated")
                self._send_json(200, {"ok": True, "data": member})
                return

            self._send_json(404, {"ok": False, "error": f"未知接口：{path}"})
        except Exception as exc:
            self._send_error_json(exc)


def create_server(
    config: dict[str, Any],
    *,
    host: str = "127.0.0.1",
    port: int = 18792,
    poll_interval: float = 3.0,
    keepalive_interval: float = 15.0,
    web_dir: Path = WEB_DIR,
) -> PrintOpsHTTPServer:
    """Instantiate a configured `PrintOpsHTTPServer` backed by SQLite WAL."""
    db = PrintOpsDB(config)
    return PrintOpsHTTPServer(
        (host, int(port)),
        db,
        web_dir=web_dir,
        keepalive_interval=keepalive_interval,
        poll_interval=poll_interval,
    )


def serve_forever(
    *,
    config_path: str | Path | None = None,
    host: str = "127.0.0.1",
    port: int = 18792,
    poll_interval: float = 3.0,
) -> None:
    """Start the HTTP + SSE server and block until interrupted."""
    cfg = load_config(config_path)
    srv = create_server(cfg, host=host, port=port, poll_interval=poll_interval)
    print(f"labmem-print-ops listening on http://{host}:{srv.server_address[1]}")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
        srv.db.close()


def _resolve_default_config() -> Path | None:
    for name in ("config.local.json", "config.json", "config.example.json"):
        candidate = _TOOL_ROOT / name
        if candidate.is_file():
            return candidate
    return None


def main(argv: list[str] | None = None) -> int:
    """CLI entry point for launching `server.py` directly."""
    parser = argparse.ArgumentParser(description="LabMem 3D Print Ops HTTP + SSE Server")
    parser.add_argument("--config", type=Path, default=_resolve_default_config())
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=18792)
    parser.add_argument("--poll-interval", type=float, default=3.0)
    args = parser.parse_args(argv)
    serve_forever(
        config_path=args.config,
        host=args.host,
        port=args.port,
        poll_interval=args.poll_interval,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
