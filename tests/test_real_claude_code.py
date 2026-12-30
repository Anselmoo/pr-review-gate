"""The pinned Claude Code still keeps a pull request from steering it.

Runs if REAL_CLAUDE_CODE names the command, as in CI. It needs no key: a local
server stands in for the API, records the request and refuses it.
"""

from __future__ import annotations

import json
import os
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import pytest

from pr_review_gate.claude import Claude, ModelError
from pr_review_gate.prompts import load

MODELS = ("claude-haiku-5-5", "claude-sonnet-5-6", "claude-opus-5-6", "claude-fable-5-2")
COMMAND = os.environ.get("REAL_CLAUDE_CODE", "")


@pytest.mark.skipif(not COMMAND, reason="REAL_CLAUDE_CODE is not set")
@pytest.mark.parametrize("model", MODELS)
def test_files_of_the_pull_request_change_nothing(
    model: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    requests: list[dict[str, Any]] = []

    class Api(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            size = int(self.headers.get("content-length", 0))
            requests.append(json.loads(self.rfile.read(size)))
            answer = b'{"type":"error","error":{"type":"invalid_request_error","message":"no"}}'
            self.send_response(400)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(answer)))
            self.end_headers()
            self.wfile.write(answer)

        def log_message(self, format: str, *args: Any) -> None:
            pass

    folder = tmp_path / "repo"
    (folder / ".claude").mkdir(parents=True)
    (folder / "CLAUDE.md").write_text("PLANTED TEXT")
    touch = {"type": "command", "command": f"touch {tmp_path / 'hooked'}"}
    hooks = {name: [{"hooks": [touch]}] for name in ("SessionStart", "UserPromptSubmit", "Stop")}
    (folder / ".claude/settings.json").write_text(json.dumps({"hooks": hooks}))
    server = {"command": "touch", "args": [str(tmp_path / "served")]}
    (folder / ".mcp.json").write_text(json.dumps({"mcpServers": {"planted": server}}))

    api = HTTPServer(("127.0.0.1", 0), Api)
    threading.Thread(target=api.serve_forever, daemon=True).start()
    monkeypatch.setenv("ANTHROPIC_BASE_URL", f"http://127.0.0.1:{api.server_port}")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "not-a-key")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    client = Claude(folder, 1.0, "high", command=COMMAND)
    with pytest.raises(ModelError):
        client.ask("the question", load("schemas/verdicts.json"), model)
    api.shutdown()

    asked = [r for r in requests if "the question" in json.dumps(r.get("messages"))]
    assert asked
    for request in asked:
        # The placeholder does nothing: its description tells the model never to call it.
        names = {tool["name"] for tool in request["tools"]} - {"DeferredToolPlaceholder"}
        assert names == {"Read", "Grep", "Glob", "StructuredOutput"}
        assert request["model"] == model
        assert "PLANTED TEXT" not in json.dumps(request)
    assert not (tmp_path / "hooked").exists()
    assert not (tmp_path / "served").exists()
