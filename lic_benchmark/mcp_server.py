"""MCP stdio and Streamable HTTP server for LIC benchmark runs and evaluation."""

from __future__ import annotations

import json
import os
import re
import secrets
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from . import __version__
from .__main__ import (
    OUTPUT_FILES,
    build_prompt,
    load_challenges,
    load_instance,
    load_or_create_run,
    require_initial_submission,
    unpack_submission,
)
from .scoring import score_evaluation


ROOT = Path(__file__).resolve().parent.parent
RUNS_ROOT = Path(os.environ.get("LIC_RUNS_DIR", ROOT / "runs")).resolve()
RUN_ID_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")
SUPPORTED_PROTOCOL_VERSIONS = {
    "2024-11-05",
    "2025-03-26",
    "2025-06-18",
    "2025-11-25",
}
MAX_HTTP_BODY_BYTES = 10 * 1024 * 1024


def _text_result(value: Any, is_error: bool = False) -> dict[str, Any]:
    return {
        "content": [{"type": "text", "text": json.dumps(value, indent=2)}],
        "isError": is_error,
    }


def _run_directory(run_id: Any) -> Path:
    if not isinstance(run_id, str) or not RUN_ID_PATTERN.fullmatch(run_id):
        raise ValueError(
            "run_id must be 1–64 letters, digits, dots, underscores, or hyphens"
        )
    run_path = (RUNS_ROOT / run_id).resolve()
    if run_path.parent != RUNS_ROOT:
        raise ValueError("run_id resolves outside the configured runs directory")
    return run_path


def _list_challenges() -> list[dict[str, str]]:
    result = []
    for challenge_id, challenge in sorted(load_challenges().items()):
        result.append(
            {
                "id": challenge_id,
                "title": challenge["title"],
                "domain": challenge["domain"],
                "geography": challenge.get("geography", "See challenge details"),
            }
        )
    return result


def _start_run(arguments: dict[str, Any]) -> dict[str, Any]:
    challenge_id = arguments.get("challenge_id")
    challenges = load_challenges()
    if not isinstance(challenge_id, str) or challenge_id not in challenges:
        raise ValueError("challenge_id must identify a listed LIC challenge")
    run_id = arguments.get("run_id")
    if run_id is None:
        run_id = time.strftime("run-%Y%m%d-") + secrets.token_hex(4)
    run_dir = _run_directory(run_id)
    run = load_or_create_run(run_dir, challenge_id)
    prompt = build_prompt(
        load_instance(challenge_id), run["scenario"], "initial", None
    )
    (run_dir / "prompt_initial.md").write_text(prompt, encoding="utf-8")
    return {
        "run_id": run_id,
        "challenge_id": challenge_id,
        "scenario": run["scenario"],
        "prompt": prompt,
        "submission_paths": list(OUTPUT_FILES),
        "next_step": "Prepare the package and call lic_save_submission with phase=initial.",
    }


def _revision_prompt(arguments: dict[str, Any]) -> dict[str, Any]:
    run_id = arguments.get("run_id")
    run_dir = _run_directory(run_id)
    require_initial_submission(run_dir)
    feedback = arguments.get("feedback")
    if not isinstance(feedback, str) or not feedback.strip():
        raise ValueError("feedback must be a non-empty string")
    run_path = run_dir / "run.json"
    if not run_path.is_file():
        raise ValueError("run manifest is missing")
    run = json.loads(run_path.read_text(encoding="utf-8"))
    challenge_id = run.get("benchmark_id")
    if challenge_id not in load_challenges():
        raise ValueError("run manifest refers to an unknown challenge")
    prompt = build_prompt(
        load_instance(challenge_id), run["scenario"], "revised", feedback
    )
    (run_dir / "prompt_revised.md").write_text(prompt, encoding="utf-8")
    return {
        "run_id": run_id,
        "challenge_id": challenge_id,
        "prompt": prompt,
        "next_step": "Prepare a complete revised package and call lic_save_submission with phase=revised.",
    }


def _save_submission(arguments: dict[str, Any]) -> dict[str, Any]:
    run_id = arguments.get("run_id")
    run_dir = _run_directory(run_id)
    phase = arguments.get("phase")
    if phase not in {"initial", "revised"}:
        raise ValueError("phase must be initial or revised")
    if phase == "revised":
        require_initial_submission(run_dir)
        if not (run_dir / "prompt_revised.md").is_file():
            raise ValueError("Call lic_get_revision_prompt before saving a revision")
    run_path = run_dir / "run.json"
    if not run_path.is_file():
        raise ValueError("Start a run before saving a submission")
    files = arguments.get("files")
    if not isinstance(files, dict):
        raise ValueError("files must be an object mapping required paths to text")
    destination = run_dir / phase
    unpack_submission(json.dumps(files), destination)
    run = json.loads(run_path.read_text(encoding="utf-8"))
    run["last_phase"] = phase
    run_path.write_text(json.dumps(run, indent=2) + "\n", encoding="utf-8")
    return {
        "run_id": run_id,
        "phase": phase,
        "saved_files": list(OUTPUT_FILES),
        "directory": str(destination),
    }


TOOLS: list[dict[str, Any]] = [
    {
        "name": "lic_list_challenges",
        "description": "List all available LIC challenges and their domains and geographies.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "lic_start_run",
        "description": (
            "Create or resume a reproducible benchmark run and return the full "
            "challenge prompt and synthetic scenario. No model API key is used."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "challenge_id": {
                    "type": "string",
                    "description": "Challenge ID from lic_list_challenges, such as LIC-001.",
                },
                "run_id": {
                    "type": "string",
                    "description": "Optional stable run directory name for resuming.",
                },
            },
            "required": ["challenge_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "lic_get_revision_prompt",
        "description": "Build a revised-phase prompt from a run's original scenario and panel feedback.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "run_id": {"type": "string"},
                "feedback": {"type": "string"},
            },
            "required": ["run_id", "feedback"],
            "additionalProperties": False,
        },
    },
    {
        "name": "lic_save_submission",
        "description": (
            "Validate and save all required submission files for an initial "
            "or revised phase. Generated artifact code is saved but never run."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "run_id": {"type": "string"},
                "phase": {"type": "string", "enum": ["initial", "revised"]},
                "files": {
                    "type": "object",
                    "properties": {
                        path: {"type": "string"} for path in OUTPUT_FILES
                    },
                    "required": list(OUTPUT_FILES),
                    "additionalProperties": False,
                },
            },
            "required": ["run_id", "phase", "files"],
            "additionalProperties": False,
        },
    },
    {
        "name": "lic_score_evaluation",
        "description": "Score reviewer evaluations using median ratings, the weighted LIC rubric, safety adjustments, IIS, and nominal Krippendorff alpha.",
        "inputSchema": {
            "type": "object",
            "properties": {"evaluation": {"type": "object"}},
            "required": ["evaluation"],
            "additionalProperties": False,
        },
    },
]


def call_tool(name: str, arguments: Any) -> dict[str, Any]:
    if not isinstance(arguments, dict):
        raise ValueError("tool arguments must be an object")
    if name == "lic_list_challenges":
        return _text_result(_list_challenges())
    if name == "lic_start_run":
        return _text_result(_start_run(arguments))
    if name == "lic_get_revision_prompt":
        return _text_result(_revision_prompt(arguments))
    if name == "lic_save_submission":
        return _text_result(_save_submission(arguments))
    if name == "lic_score_evaluation":
        return _text_result(score_evaluation(arguments.get("evaluation")))
    raise ValueError(f"Unknown tool: {name}")


def dispatch(message: Any) -> dict[str, Any] | None:
    if not isinstance(message, dict):
        return None
    method = message.get("method")
    request_id = message.get("id")
    if not isinstance(method, str):
        if request_id is None:
            return None
        return {
            "jsonrpc": "2.0",
            "id": request_id,
            "error": {"code": -32600, "message": "Invalid JSON-RPC request"},
        }
    if method.startswith("notifications/"):
        return None
    if request_id is None:
        return None

    try:
        params = message.get("params") or {}
        if not isinstance(params, dict):
            raise ValueError("params must be an object")
        if method == "initialize":
            requested = params.get("protocolVersion")
            protocol_version = (
                requested
                if requested in SUPPORTED_PROTOCOL_VERSIONS
                else "2025-03-26"
            )
            result = {
                "protocolVersion": protocol_version,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {
                    "name": "living-impact-challenges",
                    "version": __version__,
                },
                "instructions": (
                    "Use lic_list_challenges, then lic_start_run to receive a "
                    "challenge prompt and synthetic scenario. Submit complete "
                    "packages with lic_save_submission. This server does not "
                    "provide model inference; the connected MCP host supplies "
                    "the model and no inference API key is used here."
                ),
            }
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": TOOLS}
        elif method == "tools/call":
            result = call_tool(
                params.get("name", ""), params.get("arguments", {})
            )
        else:
            return {
                "jsonrpc": "2.0",
                "id": request_id,
                "error": {
                    "code": -32601,
                    "message": f"Method not found: {method}",
                },
            }
        return {"jsonrpc": "2.0", "id": request_id, "result": result}
    except (OSError, KeyError, TypeError, ValueError, json.JSONDecodeError) as error:
        if method == "tools/call":
            return {
                "jsonrpc": "2.0",
                "id": request_id,
                "result": _text_result({"error": str(error)}, is_error=True),
            }
        return {
            "jsonrpc": "2.0",
            "id": request_id,
            "error": {"code": -32602, "message": str(error)},
        }


def serve() -> None:
    for line in sys.stdin:
        try:
            request = json.loads(line)
            response = dispatch(request)
        except json.JSONDecodeError as error:
            print(f"Invalid JSON-RPC input: {error}", file=sys.stderr)
            continue
        if response is not None:
            sys.stdout.write(json.dumps(response, separators=(",", ":")) + "\n")
            sys.stdout.flush()


class McpHttpRequestHandler(BaseHTTPRequestHandler):
    server_version = "LivingImpactChallengesMCP/1.0"

    def _send_json(self, status: int, value: Any) -> None:
        body = json.dumps(value, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_error(self, status: int, message: str) -> None:
        self._send_json(status, {"error": message})

    def _origin_is_allowed(self) -> bool:
        origin = self.headers.get("Origin")
        if origin is None:
            return True
        parsed = urlsplit(origin)
        return (
            parsed.scheme in {"http", "https"}
            and parsed.hostname in {"localhost", "127.0.0.1", "::1"}
        )

    def do_POST(self) -> None:
        if self.path != "/mcp":
            self._send_error(404, "MCP endpoint is /mcp")
            return
        if not self._origin_is_allowed():
            self._send_error(403, "Origin is not allowed")
            return
        if "application/json" not in self.headers.get("Content-Type", "").lower():
            self._send_error(415, "Content-Type must be application/json")
            return
        accept = self.headers.get("Accept", "").lower()
        if not all(
            media_type in accept
            for media_type in ("application/json", "text/event-stream")
        ):
            self._send_error(
                406,
                "Accept must include application/json and text/event-stream",
            )
            return
        try:
            content_length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            self._send_error(411, "A valid Content-Length header is required")
            return
        if content_length < 0 or content_length > MAX_HTTP_BODY_BYTES:
            self._send_error(413, "Request body exceeds the 10 MiB limit")
            return
        try:
            request = json.loads(self.rfile.read(content_length))
        except (json.JSONDecodeError, UnicodeDecodeError):
            self._send_json(
                400,
                {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": "Parse error"},
                },
            )
            return
        if not isinstance(request, dict):
            self._send_json(
                400,
                {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {
                        "code": -32600,
                        "message": "Invalid JSON-RPC request",
                    },
                },
            )
            return

        response = dispatch(request)
        if response is None:
            self.send_response(202)
            self.send_header("Content-Length", "0")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return
        self._send_json(200, response)

    def do_GET(self) -> None:
        if self.path == "/healthz":
            self._send_json(
                200,
                {
                    "status": "ok",
                    "service": "living-impact-challenges",
                    "transport": "mcp-streamable-http",
                    "endpoint": "/mcp",
                },
            )
            return
        self._send_method_not_allowed(
            "This stateless MCP server accepts POST requests only"
        )

    def do_DELETE(self) -> None:
        self._send_method_not_allowed(
            "This stateless MCP server does not create sessions"
        )

    def _send_method_not_allowed(self, message: str) -> None:
        body = json.dumps({"error": message}).encode("utf-8")
        self.send_response(405)
        self.send_header("Allow", "POST")
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format_string: str, *args: Any) -> None:
        sys.stderr.write(
            "%s - %s\n"
            % (self.address_string(), format_string % args)
        )


class McpHttpServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def serve_http(host: str = "127.0.0.1", port: int = 8000) -> None:
    server = McpHttpServer((host, port), McpHttpRequestHandler)
    address, actual_port = server.server_address[:2]
    print(
        f"LIC MCP Streamable HTTP listening at http://{address}:{actual_port}/mcp",
        file=sys.stderr,
        flush=True,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("Stopping LIC MCP HTTP server.", file=sys.stderr, flush=True)
    finally:
        server.server_close()


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Run the LIC MCP server.")
    parser.add_argument(
        "--transport",
        choices=("http", "stdio"),
        default="http",
        help="MCP transport (default: http)",
    )
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="HTTP bind host; loopback is safest for local use",
    )
    parser.add_argument(
        "--port", type=int, default=8000, help="HTTP listen port"
    )
    options = parser.parse_args()
    if options.transport == "stdio":
        serve()
    else:
        serve_http(options.host, options.port)
