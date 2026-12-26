"""The user's own sign-in at Warcraft Logs, for their private reports.

OAuth authorization code flow with the stored API client: the browser shows
Warcraft Logs' consent page and comes back to a listener on this computer with
a one-time code, which is traded for tokens. The tokens go straight into the
Windows Credential Manager. Only the command line runs this, because it waits
for a browser.
"""
from __future__ import annotations

import queue
import secrets
import socket
import socketserver
import threading
import time
import urllib.parse
import webbrowser
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable

from scryer.modules.logs import client as client_mod

REDIRECT = "http://localhost:47615/callback"    # INSTALL.md names it: it must be registered as it is
SCOPES = "view-user-profile view-private-reports"
WAIT = 300                                      # seconds for the user to answer in the browser
_NO_IPV6 = (10047, 10049)                       # Windows: no such address family, no such address

PAGE = ("<!doctype html><meta charset=utf-8><title>Scryer</title>"
        "<p style='font:16px sans-serif;margin:3em'>{}</p>")


class SignInError(client_mod.ApiError):
    pass


@dataclass(frozen=True)
class Redirect:
    url: str
    hosts: tuple[str, ...]
    port: int
    path: str


def redirect(url: str) -> Redirect:
    """`url` when it leads back to this computer over plain http."""
    try:
        p = urllib.parse.urlsplit(url)
        host, port = p.hostname, 80 if p.port is None else p.port
    except ValueError:
        host = port = None
    hosts = {"localhost": ("127.0.0.1", "::1"), "127.0.0.1": ("127.0.0.1",), "::1": ("::1",)}.get(host)
    if not hosts or not port or p.scheme != "http" or p.query or p.fragment or p.username is not None:
        raise SignInError(f"the redirect URL must be http://localhost with a port and path, such as {REDIRECT}, "
                          "and be registered with the API client exactly as given")
    return Redirect(url, hosts, port, p.path or "/")


def authorize_url(client_id: str, back: Redirect, state: str) -> str:
    return f"https://{client_mod.API_HOST}/oauth/authorize?" + urllib.parse.urlencode({
        "client_id": client_id, "redirect_uri": back.url, "response_type": "code",
        "scope": SCOPES, "state": state})


class _Handler(BaseHTTPRequestHandler):
    timeout = 10

    def do_GET(self):
        url = urllib.parse.urlsplit(self.path)
        if url.path != self.server.back.path:
            return self._page(404, "Nothing is here.")
        q = urllib.parse.parse_qs(url.query)
        state, code = q.get("state", []), q.get("code", [])
        # Any page or program can call this address: only the answer to our own request counts.
        if len(state) != 1 or not secrets.compare_digest(state[0].encode(), self.server.state.encode()):
            return self._page(400, "This is not the answer to Scryer's sign-in.")
        if len(code) == 1 and code[0]:
            self._page(200, "Warcraft Logs has answered. You can close this tab and go back to the terminal.")
            self.server.answers.put(code[0])
        else:
            self._page(200, "The sign-in was not allowed. You can close this tab.")
            self.server.answers.put(None)

    def _page(self, status: int, text: str) -> None:
        body = PAGE.format(text).encode()
        self.send_response(status)
        for k, v in (("Content-Type", "text/html; charset=utf-8"), ("Content-Length", str(len(body))),
                     ("Cache-Control", "no-store"), ("Referrer-Policy", "no-referrer"), ("Connection", "close")):
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):       # the request line holds the code
        pass


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False         # on Windows, reuse would let two programs share the port

    def __init__(self, host: str, back: Redirect, state: str, answers: queue.Queue):
        self.address_family = socket.AF_INET6 if ":" in host else socket.AF_INET
        self.back, self.state, self.answers = back, state, answers
        super().__init__((host, back.port), _Handler)

    def server_bind(self):
        self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        socketserver.TCPServer.server_bind(self)        # without the base class's name lookup
        self.server_name, self.server_port = self.server_address[:2]

    def handle_error(self, request, client_address):
        pass


def wait_for_code(back: Redirect, state: str, start: Callable[[], None], wait: float = WAIT) -> str:
    """Listens, calls `start` and returns the code the browser brings back."""
    answers: queue.Queue = queue.Queue()
    servers: list[_Server] = []
    try:
        for host in back.hosts:
            try:
                servers.append(_Server(host, back, state, answers))
            except OSError as exc:
                if servers and getattr(exc, "winerror", None) in _NO_IPV6:
                    continue
                raise SignInError(f"port {back.port} on this computer cannot be used ({exc.strerror}): close the "
                                  "program that has it, or register another redirect URL and pass --redirect") from None
        for s in servers:
            threading.Thread(target=s.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True).start()
        try:
            start()
            until = time.monotonic() + wait
            while time.monotonic() < until:
                try:
                    code = answers.get(timeout=0.2)     # short: Ctrl+C is not seen during a wait
                except queue.Empty:
                    continue
                if code is None:
                    raise SignInError("the sign-in was not allowed in the browser")
                return code
        finally:
            for s in servers:
                s.shutdown()
        raise SignInError(f"no answer from the browser in {wait:g} seconds. When Warcraft Logs shows an error page "
                          f"instead of a question, check that the API client has the redirect URL {back.url}")
    finally:
        for s in servers:
            s.server_close()


def sign_in(client: client_mod.Client, url: str = REDIRECT, open_page: Callable[[str], bool] = webbrowser.open,
            wait: float = WAIT) -> client_mod.UserToken:
    """Signs the user in and stores the tokens."""
    back, state = redirect(url), secrets.token_urlsafe(32)

    def start() -> None:
        if not open_page(authorize_url(client.client_id, back, state)):
            raise SignInError("no web browser could be opened")

    return client.user_from_code(wait_for_code(back, state, start, wait), back.url)
