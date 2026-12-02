"""Tiny stdlib HTTP layer for the classroom screen / duty console.

The browser page (``web/classroom.html``) is a thin client over the same
``ClassroomStore`` engine used by the CLI and the demo.  There is no server-side
session trust: every read and issuance is re-validated against the file store.
"""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, Optional, Tuple
from urllib.parse import parse_qs, urlparse

from .classroom import ClassroomError, ClassroomStore
from .privacy import safe_json_dumps

WEB_DIR = Path(__file__).resolve().parent / "web"
INDEX_HTML = WEB_DIR / "classroom.html"


def _json_response(handler: BaseHTTPRequestHandler, status: int, value: Any) -> None:
    body = safe_json_dumps(value).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(body)))
    handler.send_header("Cache-Control", "no-store")
    handler.end_headers()
    handler.wfile.write(body)


def _error_response(handler: BaseHTTPRequestHandler, exc: Exception) -> None:
    if isinstance(exc, ClassroomError):
        _json_response(
            handler,
            409 if exc.code in {"version-mismatch", "segment-missing-on-screen", "order-out-of-sequence"} else 400,
            {"ok": False, "error": {"code": exc.code, "message": str(exc), "details": exc.details}},
        )
    elif isinstance(exc, (FileExistsError, FileNotFoundError)):
        _json_response(handler, 404, {"ok": False, "error": {"code": "storage-error", "message": str(exc)}})
    else:  # pragma: no cover - defensive
        _json_response(handler, 500, {"ok": False, "error": {"code": "internal", "message": str(exc)}})


def _read_body(handler: BaseHTTPRequestHandler) -> Dict[str, Any]:
    length = int(handler.headers.get("Content-Length") or 0)
    if length <= 0:
        return {}
    raw = handler.rfile.read(length)
    if not raw:
        return {}
    return json.loads(raw.decode("utf-8"))


def make_handler(store: ClassroomStore):
    class ClassroomHandler(BaseHTTPRequestHandler):
        server_version = "ClassroomGuide/1.0"

        def log_message(self, fmt: str, *args: Any) -> None:  # quiet by default
            if getattr(self.server, "verbose", False):  # type: ignore[attr-defined]
                super().log_message(fmt, *args)

        # ----- routing helpers -----

        def _send_file(self, path: Path, content_type: str) -> None:
            try:
                body = path.read_bytes()
            except FileNotFoundError:
                _json_response(self, 404, {"ok": False, "error": {"code": "not-found", "message": str(path)}})
                return
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _handle_get(self, path: str, query: Dict[str, list]) -> None:
            if path in {"/", "/index.html", "/classroom.html"}:
                self._send_file(INDEX_HTML, "text/html; charset=utf-8")
                return
            if path == "/api/health":
                _json_response(self, 200, {"ok": True, "schema": "classroom-store/v1", "root": str(store.root)})
                return
            if path == "/api/state":
                classes = sorted({v["class_id"] for v in store.list_visitors()})
                _json_response(
                    self,
                    200,
                    {
                        "ok": True,
                        "screens": store.list_screens(),
                        "visitors": store.list_visitors(),
                        "manifests": [
                            {
                                "manifest_id": m["manifest_id"],
                                "revision": m.get("revision"),
                                "signer": m["signer"],
                                "authorized_classes": m["authorized_classes"],
                                "instructions": [i["instruction_id"] for i in m["instructions"]],
                            }
                            for m in store.list_manifests()
                        ],
                        "classes": classes,
                    },
                )
                return
            if path.startswith("/api/audit/"):
                screen_id = path.rsplit("/", 1)[-1]
                _json_response(self, 200, {"ok": True, "report": store.audit_screen(screen_id)})
                return
            if path.startswith("/api/sessions/"):
                session_id = path.rsplit("/", 1)[-1]
                result = store.resume_session(session_id)
                _json_response(self, 200, {"ok": True, "session": result["session"], "reconciliation": result["reconciliation"]})
                return
            if path.startswith("/api/group/"):
                class_id = path.rsplit("/", 1)[-1]
                _json_response(self, 200, {"ok": True, "bundle": store.external_bundle(class_id)})
                return
            if path.startswith("/api/receipts/"):
                receipt_id = path.rsplit("/", 1)[-1]
                _json_response(self, 200, {"ok": True, "receipt": store.get_receipt(receipt_id)})
                return
            _json_response(self, 404, {"ok": False, "error": {"code": "not-found", "path": path}})

        def _handle_post(self, path: str) -> None:
            body = _read_body(self)
            if path == "/api/sessions":
                session = store.start_session(
                    screen_id=body["screen_id"],
                    visit_id=body["visit_id"],
                    instruction_id=body.get("instruction_id"),
                    session_id=body.get("session_id"),
                    at=body.get("at"),
                )
                _json_response(self, 201, {"ok": True, "session": session})
                return
            if path.startswith("/api/sessions/") and path.endswith("/open"):
                session_id = path.split("/")[3]
                view = store.open_segment(session_id, body["segment_id"], page=int(body.get("page", 0)))
                _json_response(self, 200, {"ok": True, "view": view})
                return
            if path.startswith("/api/sessions/") and path.endswith("/read"):
                session_id = path.split("/")[3]
                result = store.confirm_segment_read(
                    session_id,
                    body["segment_id"],
                    pages_seen=body.get("pages_seen"),
                    at=body.get("at"),
                )
                _json_response(self, 200, {"ok": True, **result})
                return
            if path.startswith("/api/sessions/") and path.endswith("/resume"):
                session_id = path.split("/")[3]
                result = store.resume_session(session_id)
                _json_response(self, 200, {"ok": True, "session": result["session"], "reconciliation": result["reconciliation"]})
                return
            if path.startswith("/api/sessions/") and path.endswith("/refresh"):
                session_id = path.split("/")[3]
                session = store.refresh_session(session_id)
                _json_response(self, 200, {"ok": True, "session": session})
                return
            if path.startswith("/api/sessions/") and path.endswith("/complete"):
                session_id = path.split("/")[3]
                result = store.complete_session(session_id, at=body.get("at"))
                status = 200 if result.get("status") == "complete" else 409
                _json_response(self, status, {"ok": result.get("status") == "complete", **result})
                return
            if path == "/api/issue":
                result = store.issue_pass_receipt(
                    credential_id=body.get("credential_id"),
                    session_id=body.get("session_id"),
                    at=body.get("at"),
                    actor=body.get("actor", "teaching-aid"),
                )
                status = 200 if result["status"] in {"issued", "already-issued"} else 422
                _json_response(self, status, {"ok": result["status"] != "withheld", **result})
                return
            _json_response(self, 404, {"ok": False, "error": {"code": "not-found", "path": path}})

        def do_GET(self) -> None:  # noqa: N802
            try:
                parsed = urlparse(self.path)
                self._handle_get(parsed.path, parse_qs(parsed.query))
            except Exception as exc:  # noqa: BLE001
                _error_response(self, exc)

        def do_POST(self) -> None:  # noqa: N802
            try:
                parsed = urlparse(self.path)
                self._handle_post(parsed.path)
            except Exception as exc:  # noqa: BLE001
                _error_response(self, exc)

    return ClassroomHandler


def start_server(
    store: ClassroomStore,
    *,
    host: str = "127.0.0.1",
    port: int = 0,
    verbose: bool = False,
) -> Tuple[ThreadingHTTPServer, threading.Thread]:
    handler = make_handler(store)
    httpd = ThreadingHTTPServer((host, port), handler)
    httpd.verbose = verbose  # type: ignore[attr-defined]
    thread = threading.Thread(target=httpd.serve_forever, name="classroom-http", daemon=True)
    thread.start()
    return httpd, thread


def stop_server(httpd: ThreadingHTTPServer, thread: threading.Thread) -> None:
    httpd.shutdown()
    httpd.server_close()
    thread.join(timeout=5)


def serve_forever(store: ClassroomStore, *, host: str = "127.0.0.1", port: int = 8137) -> None:
    httpd, thread = start_server(store, host=host, port=port, verbose=True)
    actual_port = httpd.server_address[1]
    print(
        safe_json_dumps(
            {
                "status": "serving",
                "url": f"http://{host}:{actual_port}/",
                "root": str(store.root),
                "reader": "segmented-rewind",
            }
        ),
        end="",
        flush=True,
    )
    try:
        thread.join()
    except KeyboardInterrupt:
        stop_server(httpd, thread)
