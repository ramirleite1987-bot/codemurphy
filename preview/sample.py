"""Throwaway preview of the panel page with sample data. Nothing here is real and nothing is sent anywhere.

Usage: python3 sample.py PANEL_WEB_DIR PORT
"""
import json
import mimetypes
import re
import sys
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

WEB, PORT = Path(sys.argv[1]).resolve(), int(sys.argv[2])
CSP = "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self' data:"
NOW = datetime.now(timezone.utc)
MADE = datetime(2026, 12, 23, 17, 5, tzinfo=timezone.utc)  # the "now" the sample was written for
MARK = '<p class="muted">Prévia com dados de exemplo, não são os seus</p>'


def shift(match):
    moment = datetime.fromisoformat(match.group().replace("Z", "+00:00"))
    return (moment + (NOW - MADE)).strftime("%Y-%m-%dT%H:%M:%SZ")


TEXT = Path(__file__).with_name("sample.json").read_text(encoding="utf-8")
DATA = json.loads(re.sub(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d+Z", shift, TEXT))


def answer(path, query):
    data = DATA.get(path)
    if path not in ("/api/runs", "/api/errors"):
        return data
    since = (NOW - timedelta(days=int(query.get("days", ["30"])[0]))).strftime("%Y-%m-%dT%H:%M:%SZ")
    repo = query.get("repo", [""])[0]
    if path == "/api/runs":
        kept = [run for run in data["runs"] if run["at"] >= since and repo in ("", run["repo"])]
        return {**data, "runs": kept}
    return {**data, "errors": [e for e in data["errors"] if e["last"] >= since and repo in ("", e["repo"])]}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, status, kind, body):
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.headers.get("Host") not in (f"localhost:{PORT}", f"127.0.0.1:{PORT}"):
            return self.reply(421, "text/plain", b"")
        url = urlsplit(self.path)
        if url.path.startswith("/api/"):
            data = answer(url.path, parse_qs(url.query))
            if data is None:
                data = {"error": "Esta prévia não tem essa função."}
                return self.reply(404, "application/json", json.dumps(data).encode())
            return self.reply(200, "application/json", json.dumps(data).encode())
        file = WEB / (url.path.strip("/") or "index.html")
        if file.parent != WEB or not file.is_file():
            return self.reply(404, "text/plain", b"")
        body = file.read_bytes()
        if file.name == "index.html":
            body = body.replace(b"</h1>", b"</h1>" + MARK.encode(), 1)
        self.reply(200, mimetypes.guess_type(file.name)[0] or "application/octet-stream", body)

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.do_GET()

    do_PUT = do_POST


ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
