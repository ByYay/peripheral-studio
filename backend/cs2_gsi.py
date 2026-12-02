"""Steam library discovery and a bounded, loopback-only GSI endpoint."""
from collections import deque
import hmac
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import re
import socket
from socketserver import ThreadingMixIn
import threading
import tempfile
import time

from .cs2_events import snapshot

PORT = 38273
NAME = "gamestate_integration_peripheral_studio.cfg"


def _steam_text(path):
    try:
        return path.read_text(encoding="utf-8-sig")
    except UnicodeError as exc:
        raise OSError("Steam installation metadata could not be decoded.") from exc


def game_dir():
    import winreg
    roots = []
    for hive, key, value in ((winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam", "SteamPath"),
                             (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam", "InstallPath")):
        try:
            with winreg.OpenKey(hive, key) as reg:
                roots.append(Path(winreg.QueryValueEx(reg, value)[0]))
        except OSError:
            pass
    libraries = roots.copy()
    for root in roots:
        vdf = root / "steamapps/libraryfolders.vdf"
        if vdf.is_file():
            libraries.extend(Path(p.replace("\\\\", "\\")) for p in
                             re.findall(r'"path"\s*"([^"]+)"', _steam_text(vdf)))
    for root in dict.fromkeys(libraries):
        manifest = root / "steamapps/appmanifest_730.acf"
        if manifest.is_file():
            match = re.search(r'"installdir"\s*"([^"\\/:\r\n]+)"', _steam_text(manifest))
            if match and match[1] not in (".", ".."):
                directory = root / "steamapps/common" / match[1] / "game/csgo/cfg"
                if directory.is_dir():
                    return directory.resolve()
    raise OSError("Steam could not locate the CS2 configuration directory.")


def cfg(token, port, legacy=False):
    components = ("provider", "map", "round", "player_id", "player_state")
    if not legacy:
        components += ("player_weapons","player_match_stats","allplayers_id","allplayers_state","bomb","phase_countdowns")
    fields = "\n".join(f'        "{key}" "1"' for key in components)
    return (f'"Peripheral Studio"\n{{\n    "uri" "http://127.0.0.1:{port}/gsi"\n'
            f'    "timeout" "2.0"\n    "buffer" "0.1"\n    "throttle" "0.15"\n'
            f'    "heartbeat" "2.0"\n    "auth" {{ "token" "{token}" }}\n'
            f'    "data"\n    {{\n{fields}\n    }}\n}}\n').encode("ascii")


def manage_cfg(path, content, install, previous=None):
    if path.is_symlink():
        raise OSError("The GSI configuration path is a symbolic link.")
    replace = False
    if path.exists():
        existing = path.read_bytes() if path.stat().st_size <= 4096 else b""
        if existing != content and (previous is None or existing != previous):
            raise OSError("The Peripheral Studio GSI file was changed or belongs to another installation.")
        if not install:
            path.unlink()
        elif existing == content:
            return
        else:
            replace = True
    if install:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
            temporary = Path(f.name)
        try:
            with temporary.open("wb") as stream:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            # Both operations fail if the destination already exists.
            if replace:
                os.replace(temporary,path)
            elif os.name == "nt":
                os.rename(temporary, path)
            else:
                os.link(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


class Listener(ThreadingMixIn, HTTPServer):
    allow_reuse_address = False
    request_queue_size = 4

    def __init__(self, token, receive, port=PORT):
        self.token = token
        self.receive = receive
        self.requests = deque()
        self.peers = {}
        self.guard = threading.Lock()
        super().__init__(("127.0.0.1", port), Handler)
        self.timeout = 0.1

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def process_request(self, request, address):
        with self.guard:
            if len(self.peers) >= 1 or not self.allowed():
                self.shutdown_request(request)
                return
            self.peers[request] = time.monotonic() + 1.5
        try:
            super().process_request(request, address)
        except BaseException:
            with self.guard:
                self.peers.pop(request, None)
            raise

    def process_request_thread(self, request, address):
        try:
            super().process_request_thread(request, address)
        finally:
            with self.guard:
                self.peers.pop(request, None)

    def expire_peers(self, closing=False):
        with self.guard:
            for peer, deadline in self.peers.items():
                if closing or deadline <= time.monotonic():
                    try:
                        peer.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass

    def allowed(self):
        now = time.monotonic()
        while self.requests and now - self.requests[0] >= 1:
            self.requests.popleft()
        if len(self.requests) >= 30:
            return False
        self.requests.append(now)
        return True

    def handle_error(self, request, client_address):
        # A malformed/disconnected client is never logged with its payload.
        pass


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(0.6)

    def log_message(self, *args):
        pass

    def reply(self, status):
        self.send_response(status)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_POST(self):
        if self.path != "/gsi" or self.headers.get_all("Host") != [f"127.0.0.1:{self.server.server_port}"] or "Origin" in self.headers:
            return self.reply(403)
        if self.headers.get_content_type() != "application/json" or self.headers.get("Transfer-Encoding"):
            return self.reply(415)
        lengths = self.headers.get_all("Content-Length", [])
        if len(lengths) != 1 or not re.fullmatch(r"[0-9]{1,8}", lengths[0]):
            return self.reply(400)
        size = int(lengths[0])
        if size > 65536:
            # On Windows, closing with unread inbound data can reset the connection
            # before the client receives 413. Discard a bounded amount without parsing.
            left = min(size, 128 * 1024)
            deadline = time.monotonic() + 0.05
            while left and (remaining := deadline - time.monotonic()) > 0:
                self.connection.settimeout(remaining)
                try:
                    chunk = self.rfile.read1(min(left,8192))
                except (TimeoutError, ConnectionError):
                    break
                if not chunk:
                    break
                left -= len(chunk)
            return self.reply(413)
        try:
            raw = self.rfile.read(size)
            if len(raw) != size:
                return self.reply(400)
            body = json.loads(raw.decode("utf8"), parse_constant=self.invalid)
            if not isinstance(body, dict):
                return self.reply(400)
            auth = body.get("auth")
            token = auth.get("token") if isinstance(auth, dict) else None
            if not isinstance(token, str) or not token.isascii() or not hmac.compare_digest(token, self.server.token):
                return self.reply(401)
            state = snapshot(body)
        except (ValueError, RecursionError):
            return self.reply(400)
        self.server.receive(state)
        self.reply(200)

    @staticmethod
    def invalid(value):
        raise ValueError("Invalid JSON constant")

