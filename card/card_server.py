"""Read-only HTTP server for the chat card's two files.

Serves exactly ``GET|HEAD /static/bc-<32 lowercase hex>/state.json`` and ``.../frame.jpg`` from one cards directory, on 127.0.0.1 only.
No directory listing, no other file names, no symlinks, no query strings, no other methods. ``tailscale serve --https=<card port>``
publishes it on the tailnet; it runs in the Hermes process, so it outlives every browser window and the card can still read ``closed``.

Who can read a card: anyone on the tailnet who knows the folder name (128 random bits, only ever written into the chat).
"""
from __future__ import annotations

import os
import re
import socket
import stat
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PATH_RE = re.compile(r"^/static/(bc-[0-9a-f]{32})/(state\.json|frame\.jpg)$")
TYPES = {"state.json": "application/json", "frame.jpg": "image/jpeg"}
MAX_BYTES = 4 * 1024 * 1024


def resolve(cards_dir: str, raw_path: str) -> str | None:
    """The file to serve for a request path, or None. Pure apart from lstat calls; never follows a link."""
    m = PATH_RE.match(raw_path)
    if not m:
        return None
    folder = os.path.join(cards_dir, m.group(1))
    path = os.path.join(folder, m.group(2))
    try:
        if not stat.S_ISDIR(os.lstat(folder).st_mode):        # a link named bc-... is not a folder
            return None
        st = os.lstat(path)
    except OSError:
        return None
    if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_BYTES:
        return None
    return path


def make_handler(cards_dir: str, allowed_hosts: frozenset[str]):
    class Handler(BaseHTTPRequestHandler):
        server_version = "card"
        sys_version = ""

        def log_message(self, *_args):            # nothing about requests is logged (folder names are capabilities)
            return

        def _deny(self, code: int) -> None:
            body = b"not found" if code == 404 else b"no"
            self.send_response(code)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _serve(self) -> None:
            host = (self.headers.get("Host") or "").strip().lower()
            if host not in allowed_hosts:              # blocks DNS rebinding against the loopback port
                return self._deny(421)
            path = resolve(cards_dir, self.path)
            if path is None:
                return self._deny(404)
            try:
                flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
                fd = os.open(path, flags)
                with os.fdopen(fd, "rb") as f:
                    data = f.read(MAX_BYTES + 1)
            except OSError:
                return self._deny(404)                 # replaced or deleted between the check and the read
            if len(data) > MAX_BYTES:
                return self._deny(404)
            self.send_response(200)
            self.send_header("Content-Type", TYPES[path.rsplit(os.sep, 1)[-1]])
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)

        def do_GET(self):                              # noqa: N802 (http.server naming)
            self._serve()

        def do_HEAD(self):                             # noqa: N802
            self._serve()

        def _method(self):
            self._deny(405)

        do_POST = do_PUT = do_DELETE = do_PATCH = do_OPTIONS = _method

    return Handler


class CardServer:
    """One loopback server in a daemon thread. ``start`` raises OSError when the port is taken."""

    def __init__(self, cards_dir: str, port: int, public_hosts: tuple[str, ...] = ()):
        self.cards_dir = cards_dir
        self.port = port
        hosts = {f"127.0.0.1:{port}", f"localhost:{port}"} | {h.lower() for h in public_hosts if h}
        self.allowed_hosts = frozenset(hosts)
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def running(self) -> bool:
        return self._httpd is not None

    def start(self) -> None:
        if self._httpd is not None:
            return
        os.makedirs(self.cards_dir, exist_ok=True)
        class Server(ThreadingHTTPServer):
            allow_reuse_address = os.name != "nt"     # POSIX: SO_REUSEADDR rebinds over TIME_WAIT leftovers, never over an active listener

            def server_bind(self):
                if os.name == "nt":
                    # Windows: SO_REUSEADDR alone would let a second server take a port that is in use; paired
                    # with SO_EXCLUSIVEADDRUSE it only lets us rebind over our own TIME_WAIT leftovers
                    self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                    exclusive = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)
                    if exclusive is not None:
                        self.socket.setsockopt(socket.SOL_SOCKET, exclusive, 1)
                super().server_bind()

        httpd = Server(("127.0.0.1", self.port), make_handler(self.cards_dir, self.allowed_hosts))
        httpd.daemon_threads = True
        self._httpd = httpd
        self._thread = threading.Thread(target=httpd.serve_forever, name="agentry-card-server", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        httpd, self._httpd = self._httpd, None
        if httpd is not None:
            httpd.shutdown()
            httpd.server_close()
