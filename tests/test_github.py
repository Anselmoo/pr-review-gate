from __future__ import annotations

import threading
import urllib.request
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from conftest import SHA, FakeGitHub, comment

from pr_review_gate.github import GitHubError, PullRequest, send
from pr_review_gate.render import MARKER


@pytest.fixture
def server() -> Iterator[str]:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(200 if self.path == "/ok" else 403)
            self.end_headers()
            self.wfile.write(b"hi")

        def log_message(self, format: str, *args: object) -> None:
            pass

    httpd = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_port}"
    httpd.shutdown()
    httpd.server_close()


def test_send(server: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    assert send(urllib.request.Request(f"{server}/ok")) == b"hi"
    with pytest.raises(GitHubError, match="403: hi") as error:
        send(urllib.request.Request(f"{server}/no"))
    assert error.value.status == 403


def test_summary_ignores_forged_markers_and_reads_every_page(
    hub: FakeGitHub, pr: PullRequest
) -> None:
    hub.issue_comments = [comment(n, MARKER, "mallory") for n in range(1, 101)]
    assert pr.summary() is None
    hub.issue_comments += [{**comment(101, "x"), "user": None}, comment(102, MARKER)]
    found = pr.summary()
    assert found is not None
    assert found["id"] == 102


def test_line_outside_the_diff_is_not_an_error(hub: FakeGitHub, pr: PullRequest) -> None:
    hub.refuse_line_comments = 422
    assert pr.comment_on_lines(SHA, "a.py", 1, 1, "b") is None
    hub.refuse_line_comments = 500
    with pytest.raises(GitHubError):
        pr.comment_on_lines(SHA, "a.py", 1, 1, "b")


def test_can_write(pr: PullRequest) -> None:
    assert [pr.can_write(who) for who in ("dev", "guest", "stranger")] == [True, False, False]
    with pytest.raises(GitHubError):
        pr.can_write("broken")
