"""Secure WebSocket connections for public rooms and the local Dota UDP tunnel."""

import base64
import binascii
from functools import lru_cache
import hmac
import json
import os
from pathlib import Path
from queue import Empty, Full, Queue
import socket
import ssl
from struct import Struct
import sys
from threading import Lock, Thread
import time
from urllib.parse import urlsplit

from websockets.exceptions import WebSocketException
from websockets.sync.client import connect as open_websocket

MAX_FRAME = 65536
VIRTUAL_IP = "127.0.0.1"
BUFFER = 16384
UDP_HELLO, UDP_CHALLENGE, UDP_CONFIRM, UDP_READY, UDP_PROBE, UDP_GAME = range(1, 7)
UDP_HEADER = Struct("!2sBH")
UDP_NONCE_SIZE = 16
UDP_OVERHEAD = UDP_HEADER.size + 16
UDP_LEASE = 15
UDP_KEEPALIVE = 3


def udp_frame(key, direction, kind, peer, data=b""):
    body = UDP_HEADER.pack(b"S1", kind, peer) + data
    return body + hmac.digest(key, direction + body, "sha256")[:16]


def udp_read_header(data):
    if UDP_OVERHEAD <= len(data) <= UDP_OVERHEAD + BUFFER + 2:
        version, kind, peer = UDP_HEADER.unpack_from(data)
        if version == b"S1":
            return kind, peer
    return None, None


def udp_authenticate(key, direction, data):
    return hmac.compare_digest(data[-16:], hmac.digest(key, direction + data[:-16], "sha256")[:16])


def relay_config_dirs():
    bundled = Path(__file__).resolve().parent
    portable = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else bundled
    return tuple(dict.fromkeys((portable, Path(os.environ["LOCALAPPDATA"]) / "THDSapphire", bundled)))


def configured_endpoint():
    override = os.environ.get("SAPPHIRE_PUBLIC_RELAY")
    if override:
        return override.strip()
    for folder in relay_config_dirs():
        try:
            value = (folder / "public-relay.txt").read_text(encoding="utf-8-sig").strip()
        except OSError:
            continue
        if value:
            return value
    return ""


def validate_endpoint(endpoint):
    parts = urlsplit(endpoint)
    if (not parts.hostname or parts.username is not None or parts.password is not None
            or parts.query or parts.fragment or any(char.isspace() or char == "\\" for char in endpoint)
            or parts.port is not None and not 1 <= parts.port <= 65535
            or parts.scheme != "wss" and not (parts.scheme == "ws" and parts.hostname in ("localhost", VIRTUAL_IP))):
        raise ValueError("公网中继地址应使用 wss://。")
    return endpoint


def encode(message):
    data = json.dumps(message, ensure_ascii=False, separators=(",", ":"))
    if len(data.encode()) > MAX_FRAME:
        raise ValueError("公网中继消息过大。")
    return data


def parse(data):
    value = json.loads(data)
    if not isinstance(value, dict):
        raise ValueError("公网中继消息无效。")
    return value


@lru_cache(maxsize=1)
def system_tls_context():
    context = ssl.create_default_context()
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    return context


def relay_tls_context(endpoint):
    for folder in relay_config_dirs():
        try:
            configured = (folder / "public-relay.txt").read_text(encoding="utf-8-sig").strip()
        except OSError:
            continue
        if configured == endpoint:
            certificate = folder / "relay-tls.pem"
            if certificate.is_file():
                context = ssl.create_default_context(cafile=str(certificate))
                context.minimum_version = ssl.TLSVersion.TLSv1_2
                return context
            break
    return system_tls_context()


def connect(endpoint, request):
    validate_endpoint(endpoint)
    tls = relay_tls_context(endpoint) if endpoint.startswith("wss://") else None
    try:
        connection = open_websocket(endpoint, ssl=tls, open_timeout=6, close_timeout=1,
                                    max_size=MAX_FRAME, max_queue=32, compression=None, proxy=None,
                                    ping_interval=5, ping_timeout=8)
    except WebSocketException as error:
        raise OSError("公网中继握手失败。") from error
    try:
        connection.send(encode(request))
        reply = parse(connection.recv(timeout=6))
        if reply.get("error"):
            raise ValueError(reply["error"])
        return connection, reply
    except WebSocketException as error:
        connection.close()
        raise OSError("公网中继提前关闭了连接。") from error
    except (OSError, ValueError):
        connection.close()
        raise


def payload(data):
    return base64.b64encode(data).decode("ascii")


def packet(value, maximum):
    if not isinstance(value, str) or len(value) > 4 * ((maximum + 2) // 3):
        raise ValueError("中继数据包无效。")
    try:
        data = base64.b64decode(value, validate=True)
    except (ValueError, binascii.Error) as error:
        raise ValueError("中继数据包无效。") from error
    if not 0 < len(data) <= maximum:
        raise ValueError("中继数据包大小无效。")
    return data


def directory(endpoint):
    sock, reply = connect(endpoint, {"op": "list"})
    try:
        return reply["rooms"]
    finally:
        sock.close()


class RelaySocket:
    def __init__(self, endpoint, request):
        self.socket, reply = connect(endpoint, {**request, "udp": 1})
        self.id = reply["id"]
        self.owner = reply["owner"]
        self.code = reply["code"]
        self.host_resume = reply.get("host_resume")
        self.events = Queue(maxsize=32)
        self.inbox = Queue(maxsize=512)
        self.probe_inbox = Queue(maxsize=512)
        self.outbox = Queue(maxsize=512)
        self.closed = False
        self.lock = Lock()
        self.proxy = None
        self.guest_source = None
        self.host_port = None
        self.game_peers = {}
        self.udp = None
        self.udp_ready_at = None
        if "udp" in reply:
            try:
                config = reply["udp"]
                self.udp_key = bytes.fromhex(config["key"])
                if len(self.udp_key) != 32 or config["version"] != 1:
                    raise ValueError("公网 UDP 中继配置无效。")
                self.udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                self.udp.connect((config["host"], config["port"]))
                self.udp.settimeout(0.25)
                Thread(target=self._udp_io, daemon=True).start()
            except (KeyError, TypeError, ValueError, OSError):
                if self.udp is not None:
                    self.udp.close()
                self.socket.close()
                raise ValueError("无法连接公网 UDP 中继。请检查中继地址。") from None
        Thread(target=self._io, daemon=True).start()

    @property
    def uses_udp(self):
        return self.udp is not None

    @property
    def udp_registered(self):
        return self.udp_ready_at is not None and time.monotonic() - self.udp_ready_at < UDP_LEASE

    def _send_udp(self, kind, data):
        try:
            self.udp.send(udp_frame(self.udp_key, b"C", kind, self.id, data))
        except OSError:
            # Transient socket and MTU errors affect only the datagram.
            pass

    def _udp_io(self):
        next_hello = 0
        while not self.closed:
            now = time.monotonic()
            if now >= next_hello:
                self._send_udp(UDP_HELLO, bytes(UDP_NONCE_SIZE))
                next_hello = now + (UDP_KEEPALIVE if self.udp_registered else 1)
            try:
                frame = self.udp.recv(65535)
            except (TimeoutError, ConnectionResetError, ConnectionRefusedError):
                # A closed UDP port can report an ICMP error.
                continue
            except OSError:
                return
            kind, peer = udp_read_header(frame)
            if kind is None or not udp_authenticate(self.udp_key, b"S", frame):
                continue
            data = frame[UDP_HEADER.size:-16]
            if kind == UDP_CHALLENGE and len(data) == UDP_NONCE_SIZE:
                self._send_udp(UDP_CONFIRM, data)
            elif kind == UDP_READY and not data:
                self.udp_ready_at = time.monotonic()
            elif kind == UDP_GAME and 0 < len(data) <= BUFFER:
                self._deliver_game(peer, data)
            elif kind == UDP_PROBE and 0 < len(data) <= 8192:
                try:
                    self.probe_inbox.put_nowait((data, (VIRTUAL_IP, peer)))
                except Full:
                    pass

    def _io(self):
        next_ping = time.monotonic() + 5
        try:
            while not self.closed:
                if time.monotonic() >= next_ping:
                    self.socket.send(encode({"op": "ping"}))
                    next_ping = time.monotonic() + 5
                for _ in range(16):
                    try:
                        message = self.outbox.get_nowait()
                    except Empty:
                        break
                    self.socket.send(message)
                try:
                    message = parse(self.socket.recv(timeout=0.015))
                except TimeoutError:
                    continue
                if message["op"] == "room":
                    try:
                        self.inbox.put_nowait((packet(message["data"], 8192), (VIRTUAL_IP, message["from"])))
                    except Full:
                        pass
                elif message["op"] == "game" and not self.uses_udp:
                    self._deliver_game(message["from"], packet(message["data"], BUFFER))
                elif message["op"] in ("host-offline", "host-online", "host-ended"):
                    self.events.put_nowait(message)
        except (OSError, ValueError, KeyError, Full, WebSocketException):
            pass
        finally:
            self._shutdown()

    def send(self, message):
        if self.closed:
            raise OSError("公网中继连接已断开。")
        try:
            self.outbox.put_nowait(encode(message))
        except Full:
            pass

    def sendto(self, data, address, *, probe=False):
        if probe and self.uses_udp:
            self._send_udp(UDP_PROBE, address[1].to_bytes(2, "big") + data)
        else:
            self.send({"op": "room", "to": address[1], "data": payload(data)})

    def recvfrom(self, _maximum, *, probe=False):
        try:
            return (self.probe_inbox if probe else self.inbox).get_nowait()
        except Empty:
            raise BlockingIOError from None

    def publish(self, **fields):
        self.send({"op": "publish", **fields})

    def address(self):
        return VIRTUAL_IP, self.id

    def _send_game(self, peer, data):
        if self.uses_udp:
            self._send_udp(UDP_GAME, peer.to_bytes(2, "big") + data)
        else:
            self.send({"op": "game", "to": peer, "data": payload(data)})

    def _pump_game(self, proxy, peer, guest):
        try:
            while not self.closed and proxy.fileno() != -1:
                try:
                    data, source = proxy.recvfrom(65535)
                except (TimeoutError, ConnectionResetError, ConnectionRefusedError):
                    continue
                if not 0 < len(data) <= BUFFER:
                    continue
                if guest:
                    with self.lock:
                        if proxy is not self.proxy:
                            return
                        if self.guest_source is None:
                            self.guest_source = source
                        if self.guest_source != source:
                            continue
                        self._send_game(peer, data)
                else:
                    self._send_game(peer, data)
        except OSError:
            pass

    def open_game(self, peer, *, fresh=False):
        with self.lock:
            if self.closed:
                raise OSError("公网中继连接已断开。")
            if self.proxy is None or self.proxy_peer != peer or fresh:
                proxy = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                try:
                    proxy.bind((VIRTUAL_IP, 0))
                    proxy.settimeout(0.25)
                except OSError:
                    proxy.close()
                    raise
                if self.proxy is not None:
                    self.proxy.close()
                self.proxy = proxy
                self.proxy_peer = peer
                self.guest_source = None
                Thread(target=self._pump_game, args=(proxy, peer, True), daemon=True).start()
            return f"{VIRTUAL_IP}:{self.proxy.getsockname()[1]}"

    def serve_game(self, port):
        with self.lock:
            self.host_port = port

    def end_game(self):
        with self.lock:
            self.host_port = None
            for connection in self.game_peers.values():
                connection.close()
            self.game_peers.clear()
            if self.proxy:
                self.proxy.close()
                self.proxy = None
            self.guest_source = None

    def _deliver_game(self, peer, data):
        with self.lock:
            if self.closed:
                return
            if self.host_port is not None:
                connection = self.game_peers.get(peer)
                if connection is None:
                    if len(self.game_peers) >= 24:
                        return
                    try:
                        connection = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                    except OSError:
                        return
                    try:
                        connection.connect((VIRTUAL_IP, self.host_port))
                        connection.settimeout(0.25)
                    except OSError:
                        connection.close()
                        return
                    self.game_peers[peer] = connection
                    Thread(target=self._pump_game, args=(connection, peer, False), daemon=True).start()
                try:
                    connection.send(data)
                except OSError:
                    pass
            elif self.proxy and self.proxy_peer == peer and self.guest_source:
                try:
                    self.proxy.sendto(data, self.guest_source)
                except OSError:
                    pass

    def _shutdown(self):
        self.closed = True
        if self.udp is not None:
            self.udp.close()
        self.socket.close()
        self.end_game()

    def close(self):
        # Let the writer send any queued terminal room events before leaving.
        if not self.closed:
            self.send({"op": "leave"})
