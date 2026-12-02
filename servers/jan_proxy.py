"""Jan's door to oMLX: passes every request straight through, except chat titles.

Jan names a new chat by asking the chat model for a short title, with room for 128 tokens.
Qwen3.6 thinks first, so all 128 tokens go on "Here's a thinking process..." and that
becomes the title. Jan only switches thinking off for its own built-in engine, not for an
OpenAI-compatible server like oMLX.

This proxy sits between Jan and oMLX (Jan's base URL: http://127.0.0.1:8001/v1). When a
request is Jan's title prompt, it adds `chat_template_kwargs.enable_thinking = false`, so
the model answers with the title straight away. Every other request, including normal
chats with their reasoning, streams through unchanged.

Safety: listens on 127.0.0.1 only and answers only requests addressed to 127.0.0.1 or
localhost. It never reads or stores the oMLX key; Jan's own Authorization header is
passed through. It logs only that a title request was seen, never message text.

  python jan_proxy.py              run it (launchd keeps it running)
"""
from __future__ import annotations

import http.client
import json
import os
import re
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

LISTEN_PORT = int(os.environ.get("JAN_PROXY_PORT", "8001"))
UPSTREAM = urlsplit(os.environ.get("OMLX_URL", "http://127.0.0.1:8000"))
ALLOWED_HOSTS = {"127.0.0.1", "localhost"}
# Hop-by-hop headers are per connection, never forwarded.
HOP = {"connection", "keep-alive", "proxy-connection", "transfer-encoding", "te", "trailer", "upgrade"}

# Jan's title prompt (web-app/src/lib/thread-title-summarizer.ts):
#   "Summarize the following conversation into a concise title of at most 10 words. ..."
# Matched loosely so small wording changes in a Jan update still count, but it must be the
# only message and carry the "Conversation:" block, so a chat you start yourself never matches.
TITLE_RE = re.compile(r"^\s*summari[sz]e\b.{0,120}\btitle\b.*\bconversation:", re.IGNORECASE | re.DOTALL)


def _text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):  # [{"type": "text", "text": "..."}]
        return " ".join(p.get("text", "") for p in content if isinstance(p, dict))
    return ""


def is_title_request(body: dict) -> bool:
    msgs = body.get("messages")
    if not isinstance(msgs, list) or not msgs:
        return False
    # Jan sends the title prompt as one user message on its own, never inside a real chat.
    if len(msgs) != 1 or not isinstance(msgs[0], dict) or msgs[0].get("role") != "user":
        return False
    return bool(TITLE_RE.match(_text(msgs[0].get("content"))))


def rewrite(path: str, raw: bytes) -> tuple[bytes, bool]:
    """Return the body to send upstream, and whether it was a title request."""
    if not path.rstrip("/").endswith("/chat/completions") or not raw:
        return raw, False
    try:
        body = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        return raw, False
    if not isinstance(body, dict) or not is_title_request(body):
        return raw, False
    kwargs = body.get("chat_template_kwargs")
    kwargs = dict(kwargs) if isinstance(kwargs, dict) else {}
    kwargs["enable_thinking"] = False
    body["chat_template_kwargs"] = kwargs
    body.pop("enable_thinking", None)  # oMLX rejects it if it disagrees with the kwargs
    return json.dumps(body).encode(), True


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"  # one request per connection; streams end when we close
    server_version = "local-ai-jan-proxy"

    def log_message(self, fmt, *args):  # quiet: no per-request lines
        pass

    def _host_ok(self) -> bool:
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]")
        return host in ALLOWED_HOSTS

    def _proxy(self):
        if not self._host_ok():
            self.send_error(403)
            return
        if self.path == "/proxy-ping":
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(b"ok\n")
            return
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        body, titled = rewrite(self.path, raw) if self.command == "POST" else (raw, False)
        if titled:
            print("title request: thinking off", file=sys.stderr, flush=True)
        headers = {k: v for k, v in self.headers.items() if k.lower() not in HOP | {"host", "content-length"}}
        headers["Host"] = UPSTREAM.netloc
        if body or self.command in ("POST", "PUT", "PATCH"):
            headers["Content-Length"] = str(len(body))
        conn = http.client.HTTPConnection(UPSTREAM.hostname, UPSTREAM.port or 80, timeout=600)
        try:
            conn.request(self.command, self.path, body=body or None, headers=headers)
            resp = conn.getresponse()
        except OSError as e:
            self.send_error(502, f"oMLX not reachable: {e}")
            conn.close()
            return
        try:
            self.send_response(resp.status, resp.reason)
            for k, v in resp.getheaders():
                if k.lower() not in HOP:
                    self.send_header(k, v)
            self.end_headers()
            # stream as it arrives, so chat replies appear token by token
            while True:
                chunk = resp.read1(65536)
                if not chunk:
                    break
                self.wfile.write(chunk)
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass  # Jan stopped the reply; nothing to do
        finally:
            conn.close()

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = do_HEAD = _proxy


def main():
    srv = ThreadingHTTPServer(("127.0.0.1", LISTEN_PORT), Handler)
    srv.daemon_threads = True
    print(f"Jan proxy on http://127.0.0.1:{LISTEN_PORT} -> {UPSTREAM.geturl()}", file=sys.stderr, flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
