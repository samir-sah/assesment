"""Minimal stdlib HTTP server for the Alcovia tool layer."""

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
from urllib.parse import unquote, urlparse

from .errors import ToolError
from .service import AlcoviaService


_MAX_BODY_BYTES = 1024 * 1024
_DEFAULT_ROOT = Path(__file__).resolve().parents[1]


class AlcoviaHTTPServer(ThreadingHTTPServer):
    # Let quick restarts rebind the same port without hitting TIME_WAIT errors.
    allow_reuse_address = True

    def __init__(self, server_address, service: AlcoviaService, *, quiet: bool = False):
        self.service = service
        self.quiet = quiet
        super().__init__(server_address, _Handler)


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args) -> None:  # noqa: A002
        if not self.server.quiet:
            super().log_message(format, *args)

    def _send_json(self, status_code: int, body) -> None:
        encoded = json.dumps(body, ensure_ascii=False, allow_nan=False).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def _read_json(self):
        raw_length = self.headers.get("Content-Length", "0")
        try:
            length = int(raw_length)
        except ValueError as exc:
            raise ToolError("invalid_request", "Invalid Content-Length header.") from exc
        if length < 0:
            raise ToolError("invalid_request", "Invalid Content-Length header.")
        if length > _MAX_BODY_BYTES:
            raise ToolError("invalid_request", "Request body is too large.")
        raw = self.rfile.read(length)
        if not raw:
            raise ToolError("invalid_request", "Request body must be valid JSON.")
        try:
            return json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ToolError("invalid_request", "Request body must be valid JSON.") from exc

    def _handle_error(self, error: ToolError) -> None:
        self._send_json(error.status_code, error.to_response())

    def do_GET(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        if path == "/tools":
            self._send_json(200, self.server.service.list_tools())
            return
        self._handle_error(ToolError("not_found", f"Unknown endpoint: GET {path}"))

    def do_POST(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        try:
            if path == "/reset":
                result = self.server.service.reset()
                self._send_json(200, result)
                return
            if path.startswith("/tools/"):
                raw_tool = path[len("/tools/"):]
                if not raw_tool or "/" in raw_tool:
                    raise ToolError("not_found", f"Unknown endpoint: POST {path}")
                tool_name = unquote(raw_tool)
                payload = self._read_json()
                result = self.server.service.call_tool(tool_name, payload)
                self._send_json(200, result)
                return
            raise ToolError("not_found", f"Unknown endpoint: POST {path}")
        except ToolError as error:
            self._handle_error(error)
        except Exception:
            # Avoid leaking stack traces or internal file paths in HTTP responses.
            self._send_json(
                500,
                {
                    "ok": False,
                    "error": {
                        "code": "invalid_request",
                        "message": "Internal server error.",
                    },
                },
            )


def build_server(
    host: str = "127.0.0.1",
    port: int = 8000,
    *,
    data_dir: Path | None = None,
    state_dir: Path | None = None,
    actions_log_path: Path | None = None,
    quiet: bool = False,
) -> AlcoviaHTTPServer:
    resolved_data = Path(data_dir) if data_dir is not None else _DEFAULT_ROOT / "data"
    resolved_state = Path(state_dir) if state_dir is not None else _DEFAULT_ROOT / ".state"
    resolved_log = (
        Path(actions_log_path)
        if actions_log_path is not None
        else _DEFAULT_ROOT / "actions_log.jsonl"
    )
    service = AlcoviaService(resolved_data, resolved_state, resolved_log)
    return AlcoviaHTTPServer((host, port), service, quiet=quiet)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Run the Alcovia tool HTTP service.")
    parser.add_argument("--host", default=os.environ.get("HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8000")))
    parser.add_argument("--data-dir", type=Path, default=Path(os.environ.get("ALCOVIA_DATA_DIR", str(_DEFAULT_ROOT / "data"))))
    parser.add_argument("--state-dir", type=Path, default=Path(os.environ.get("ALCOVIA_STATE_DIR", str(_DEFAULT_ROOT / ".state"))))
    parser.add_argument("--actions-log", type=Path, default=Path(os.environ.get("ALCOVIA_ACTIONS_LOG", str(_DEFAULT_ROOT / "actions_log.jsonl"))))
    args = parser.parse_args(argv)

    server = build_server(
        args.host,
        args.port,
        data_dir=args.data_dir,
        state_dir=args.state_dir,
        actions_log_path=args.actions_log,
    )
    host, port = server.server_address
    print(f"Alcovia tool service listening on http://{host}:{port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
