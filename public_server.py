"""Public room directory and member-only WebSocket and UDP relays."""

import argparse
import asyncio
from dataclasses import asdict, dataclass, field
import re
import secrets
import ssl

from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed

from relay import (BUFFER, MAX_FRAME, UDP_CHALLENGE, UDP_CONFIRM, UDP_GAME, UDP_HEADER,
                   UDP_HELLO, UDP_LEASE, UDP_NONCE_SIZE, UDP_PROBE, UDP_READY, encode, parse,
                   packet, udp_authenticate, udp_frame, udp_read_header)
from workshop_revision import REVISION_ERRORS, latest_revision

MAX_CONNECTIONS = 256
MAX_ROOMS = 64
STATES = ("lobby", "probe", "starting", "ready", "failed")
CODE = re.compile(r"THDP-[A-Za-z0-9_-]{22}")
HOST_RECONNECT_SECONDS = 300


@dataclass
class PublicRoom:
    code: str
    owner: int
    name: str
    capacity: int
    uses_udp: bool = False
    peers: dict = field(default_factory=dict)
    status: dict = field(default_factory=dict)
    tokens: dict = field(default_factory=dict)
    host: int | None = None
    round_id: str = ""
    ended_round: str = ""
    expiry: asyncio.TimerHandle | None = None

    def listing(self):
        status = self.status
        phase = status.get("phase", "lobby")
        players = status.get("players", 1)
        return {"id": self.owner, "owner": self.name, "players": players, "capacity": self.capacity,
                "phase": phase, "preparing": status.get("preparing", False), "match_state": status.get("match_state", ""),
                "code": self.code if phase == "lobby" and players < self.capacity else ""}


@dataclass
class UdpMember:
    room: PublicRoom
    key: bytes = field(default_factory=lambda: secrets.token_bytes(32))
    address: tuple | None = None
    expires: float = 0
    pending: tuple | None = None
    second: int = 0
    packets: int = 0
    size: int = 0


class UdpRelay(asyncio.DatagramProtocol):
    def __init__(self, members):
        self.members = members
        self.clock = asyncio.get_running_loop().time

    def connection_made(self, transport):
        self.transport = transport

    def send(self, member, address, kind, peer, data=b""):
        self.transport.sendto(udp_frame(member.key, b"S", kind, peer, data), address)

    def datagram_received(self, frame, address):
        kind, peer = udp_read_header(frame)
        member = self.members.get(peer)
        if member is None or not udp_authenticate(member.key, b"C", frame):
            return
        now = self.clock()
        if member.second != int(now):
            member.second = int(now)
            member.packets = member.size = 0
        member.packets += 1
        member.size += len(frame)
        if member.packets > 2500 or member.size > 4 * 1024 * 1024:
            return
        data = frame[UDP_HEADER.size:-16]
        if kind == UDP_HELLO and len(data) == UDP_NONCE_SIZE:
            # Prove return reachability before forwarding traffic to this address.
            challenge = secrets.token_bytes(UDP_NONCE_SIZE)
            member.pending = address, challenge, now + 5
            self.send(member, address, UDP_CHALLENGE, 0, challenge)
        elif kind == UDP_CONFIRM and member.pending:
            source, challenge, deadline = member.pending
            if address == source and now < deadline and secrets.compare_digest(data, challenge):
                member.pending = None
                member.address, member.expires = address, now + UDP_LEASE
                self.send(member, address, UDP_READY, 0)
        elif member.address == address and member.expires > now and kind in (UDP_GAME, UDP_PROBE):
            if 2 < len(data) <= (BUFFER if kind == UDP_GAME else 8192) + 2:
                target_id = int.from_bytes(data[:2], "big")
                target = self.members.get(target_id)
                if (target is not None and target is not member and target.room is member.room
                        and target.address is not None and target.expires > now):
                    self.send(target, target.address, kind, peer, data[2:])


class RelayServer:
    def __init__(self, path="/relay", udp_endpoint=None):
        self.path = path
        self.rooms = {}
        self.connections = 0
        self.next_id = 1024
        self.active_ids = set()
        self.udp_endpoint = udp_endpoint
        self.udp_members = {}
        self.workshop_lock = asyncio.Lock()
        self.workshop_revision = None
        self.workshop_expires = 0.0

    def remove_room(self, room):
        self.rooms.pop(room.code, None)
        self.active_ids.difference_update(room.tokens.keys() - room.peers.keys())
        room.tokens.clear()

    def expire_host(self, room, host, round_id, outcome="abandoned"):
        if room.host != host or room.round_id != round_id:
            return
        if room.expiry:
            room.expiry.cancel()
            room.expiry = None
        room.host = None
        room.round_id = ""
        room.ended_round = round_id
        if host not in room.peers:
            room.tokens.pop(host, None)
            self.active_ids.discard(host)
        if room.owner not in room.peers:
            candidates = room.peers.keys() & room.tokens.keys()
            if not candidates:
                self.remove_room(room)
                return
            room.owner = min(candidates)
        room.status = {"phase": "lobby", "players": min(len(room.peers), room.capacity)}
        asyncio.create_task(self.notify(room, {"op": "host-ended", "round": round_id,
                                               "owner": room.owner, "outcome": outcome}))

    async def notify(self, room, message):
        await asyncio.gather(*(self.send(writer, message) for writer in tuple(room.peers.values())),
                             return_exceptions=True)

    async def get_workshop_revision(self):
        loop = asyncio.get_running_loop()
        async with self.workshop_lock:
            if loop.time() >= self.workshop_expires:
                try:
                    self.workshop_revision = await asyncio.to_thread(latest_revision, timeout=4)
                except REVISION_ERRORS:
                    self.workshop_revision = None
                self.workshop_expires = loop.time() + (60 if self.workshop_revision else 5)
            return self.workshop_revision

    def allocate_id(self):
        while self.next_id in self.active_ids:
            self.next_id = 1024 if self.next_id == 65535 else self.next_id + 1
        peer = self.next_id
        self.next_id = 1024 if peer == 65535 else peer + 1
        self.active_ids.add(peer)
        return peer

    async def send(self, writer, message):
        if writer.transport.get_write_buffer_size() > 128 * 1024:
            raise ConnectionError
        await asyncio.wait_for(writer.send(encode(message)), 3)

    async def handle(self, writer):
        if writer.request.path != self.path or self.connections >= MAX_CONNECTIONS:
            await writer.close(code=1008)
            return
        self.connections += 1
        room = None
        peer = None
        try:
            first = parse(await asyncio.wait_for(writer.recv(), 6))
            operation = first.get("op")
            if operation == "list":
                await self.send(writer, {"rooms": [room.listing() for room in self.rooms.values()
                                                  if room.owner in room.peers or room.host is not None]})
                return
            if operation == "workshop_revision":
                revision = await self.get_workshop_revision()
                if revision is None:
                    raise ValueError("公网中继暂时无法核对 Steam 地图版本。")
                await self.send(writer, {"revision": asdict(revision)})
                return
            if operation == "create":
                target, name = first.get("target"), first.get("name")
                if (type(target) is not int or not 1 <= target <= 10
                        or not isinstance(name, str) or not name.strip() or len(name) > 64):
                    raise ValueError("房间资料无效。")
                if len(self.rooms) >= MAX_ROOMS:
                    raise ValueError("公网房间已满，请稍后重试。")
                uses_udp = self.udp_endpoint is not None
                if uses_udp and first.get("udp") != 1:
                    raise ValueError("此公网中继要求使用支持 UDP 转发的蓝宝石版本。")
                peer = self.allocate_id()
                code = "THDP-" + secrets.token_urlsafe(16)
                room = self.rooms[code] = PublicRoom(code, peer, name.strip(), target, uses_udp)
            elif operation in ("join", "resume", "resume-host"):
                code = first.get("code")
                if not isinstance(code, str) or not CODE.fullmatch(code):
                    raise ValueError("请输入 THDP 开头的公网房间码。")
                room = self.rooms.get(code)
                if room is None:
                    raise ValueError("房间已关闭或房间码无效。")
                if room.uses_udp and first.get("udp") != 1:
                    raise ValueError("此房间要求使用支持 UDP 转发的蓝宝石版本。")
                entry = room.listing()
                if operation == "join" and (not entry["code"] or len(room.peers) >= room.capacity):
                    raise ValueError("房间已满员或已开局。")
                if operation == "resume" and (entry["phase"] != "ready" or len(room.peers) >= room.capacity + 2):
                    raise ValueError("公网房间暂时无法重连。")
                if operation == "resume-host":
                    host, token = room.host, first.get("token")
                    if (host is None or host in room.peers or room.expiry is None
                            or first.get("round") != room.round_id or type(token) is not str
                            or not secrets.compare_digest(room.tokens[host], token)):
                        raise ValueError("本地主机的重连记录已失效，或已有主机在线。")
                    peer = host
                    room.expiry.cancel()
                    room.expiry = None
                else:
                    peer = self.allocate_id()
            else:
                raise ValueError("公网中继请求无效。")
            room.peers[peer] = writer
            if operation in ("create", "join"):
                room.tokens[peer] = secrets.token_hex(32)
            reply = {"id": peer, "owner": room.owner, "code": room.code,
                     "host_resume": room.tokens.get(peer)}
            if room.uses_udp:
                member = self.udp_members[peer] = UdpMember(room)
                host, port = self.udp_endpoint
                reply["udp"] = {"version": 1, "host": host, "port": port, "key": member.key.hex()}
            await self.send(writer, reply)
            if operation == "resume-host":
                await self.notify(room, {"op": "host-online", "round": room.round_id})
            second, count = 0, 0
            while True:
                message = parse(await asyncio.wait_for(writer.recv(), 45))
                now = int(asyncio.get_running_loop().time())
                if now != second:
                    second, count = now, 0
                count += 1
                if count > 2500:
                    break
                kind = message.get("op")
                if kind == "leave":
                    break
                if kind == "host-end" and peer == room.host and message.get("round") == room.round_id:
                    outcome = "finished" if message.get("outcome") == "finished" else "abandoned"
                    self.expire_host(room, peer, room.round_id, outcome)
                    continue
                if kind == "publish" and peer == room.owner:
                    phase = message.get("phase")
                    players = message.get("players")
                    if phase in STATES and type(players) is int and 1 <= players <= room.capacity:
                        status = message.get("match_state")
                        host, round_id = message.get("host_peer"), message.get("round")
                        if round_id and round_id == room.ended_round:
                            continue
                        if (phase == "ready" and room.host is None and type(host) is int
                                and host in room.peers and host in room.tokens
                                and isinstance(round_id, str) and re.fullmatch(r"[a-f0-9]{16}", round_id)):
                            room.host, room.round_id = host, round_id
                        if room.host is not None and (phase != "ready" or round_id != room.round_id):
                            continue
                        room.status = {"phase": phase, "players": players, "preparing": message.get("preparing") is True,
                                       "match_state": "host-offline" if room.expiry else
                                       status if status in ("waiting", "playing") else ""}
                elif kind == "room" or (kind == "game" and not room.uses_udp):
                    destination = message.get("to")
                    if type(destination) is not int or destination == peer or destination not in room.peers:
                        continue
                    encoded = message.get("data")
                    packet(encoded, 8192 if kind == "room" else BUFFER)
                    target = room.peers[destination]
                    try:
                        await self.send(target, {"op": kind, "from": peer, "data": encoded})
                    except (OSError, TimeoutError, ConnectionClosed):
                        await target.close()
        except ValueError as error:
            if peer is None:
                try:
                    await self.send(writer, {"error": str(error)[:150]})
                except (OSError, TimeoutError, ConnectionClosed):
                    pass
        except (OSError, TimeoutError, ConnectionClosed):
            pass
        finally:
            self.udp_members.pop(peer, None)
            if room and peer is not None:
                room.peers.pop(peer, None)
                if peer == room.host:
                    loop = asyncio.get_running_loop()
                    room.expiry = loop.call_later(HOST_RECONNECT_SECONDS, self.expire_host,
                                                  room, peer, room.round_id)
                    room.status["match_state"] = "host-offline"
                    await self.notify(room, {"op": "host-offline", "round": room.round_id,
                                             "seconds": HOST_RECONNECT_SECONDS})
                else:
                    room.tokens.pop(peer, None)
                    if not room.peers and room.host is None:
                        self.remove_room(room)
            if room is None or peer != room.host:
                self.active_ids.discard(peer)
            self.connections -= 1
            await writer.close()


def listen(implementation, host, port, context=None):
    return serve(implementation.handle, host, port, ssl=context, origins=[None],
                 compression=None, max_size=MAX_FRAME, max_queue=32,
                 open_timeout=5, close_timeout=1, ping_interval=5, ping_timeout=8)


async def listen_udp(implementation, host, port):
    transport, _ = await asyncio.get_running_loop().create_datagram_endpoint(
        lambda: UdpRelay(implementation.udp_members), local_addr=(host, port))
    return transport


async def run(host, port, context, path, udp_bind, udp_port, udp_host):
    implementation = RelayServer(path)
    udp = None
    try:
        if udp_host:
            udp = await listen_udp(implementation, udp_bind, udp_port)
            implementation.udp_endpoint = udp_host, udp_port
            print(f"Sapphire UDP relay listening on {udp_bind}:{udp_port}", flush=True)
        async with listen(implementation, host, port, context) as server:
            print(f"Sapphire WebSocket relay listening on {host}:{port}", flush=True)
            await server.serve_forever()
    finally:
        if udp is not None:
            udp.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bind", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--path", default="/relay")
    parser.add_argument("--certificate")
    parser.add_argument("--private-key")
    parser.add_argument("--udp-bind", default="0.0.0.0", help="IPv4 bind address for the UDP relay")
    parser.add_argument("--udp-port", type=int, default=8766, help="UDP listen port")
    parser.add_argument("--udp-host", help="Public IPv4 or DNS name advertised over WebSocket. Enables UDP mode.")
    args = parser.parse_args()
    tls = None
    if args.certificate and args.private_key:
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.minimum_version = ssl.TLSVersion.TLSv1_2
        tls.load_cert_chain(args.certificate, args.private_key)
    elif args.certificate or args.private_key or args.bind != "127.0.0.1":
        parser.error("A public bind address requires a TLS certificate and private key.")
    if not args.path.startswith("/") or any(char.isspace() for char in args.path):
        parser.error("Supply a WebSocket path beginning with /.")
    if args.udp_host and not 1 <= args.udp_port <= 65535:
        parser.error("Supply a UDP port between 1 and 65535.")
    asyncio.run(run(args.bind, args.port, tls, args.path, args.udp_bind, args.udp_port, args.udp_host))
