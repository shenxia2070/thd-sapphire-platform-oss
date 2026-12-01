"""Persist active matches by Steam account and confirm the original listen host."""

from dataclasses import asdict, dataclass
import hashlib
import json
from pathlib import Path
import re
import secrets
import tempfile
import time

from relay import RelaySocket, VIRTUAL_IP
from room import MATCH_ENDED, Room, decode_packet, encode_packet, game_password, valid_steam_account

MAX_AGE = 12 * 60 * 60


@dataclass(frozen=True)
class Ticket:
    account: str
    host_code: str
    round_id: str
    fingerprint: str
    saved_at: float
    joined: bool = False
    peer: int = 0

    @classmethod
    def from_room(cls, room):
        if (room.phase != "ready" or room.host == room.id or room.host not in room.members
                or not valid_steam_account(room.local_account) or not room.local_ready):
            return None
        return cls(room.local_account, room.code, room.round, room.local_ready, time.time(),
                   peer=room.members[room.host]["address"][1])


@dataclass(frozen=True)
class HostTicket:
    account: str
    code: str
    round_id: str
    fingerprint: str
    token: str
    player: str
    target: int
    lobby: str
    revision: int
    members: dict
    game: str
    pid: int
    started: float
    log_offset: int
    log_anchor: str

    @classmethod
    def from_room(cls, room, log):
        if room.hosted_round != room.round or not room.host_recovery or not log.host_started:
            return None
        members = {player: {**data, "address": list(data["address"])}
                   for player, data in room.members.items()}
        return cls(room.local_account, room.code, room.round, room.local_ready, room.sock.host_resume,
                   room.id, room.target, room.lobby, room.revision, members, str(log.game),
                   log.running_pid, log.host_started, log.offset, log_anchor(log.path, log.offset))


def log_anchor(path, offset):
    with path.open("rb") as stream:
        start = max(0, offset - 256)
        stream.seek(start)
        data = stream.read(offset - start)
    if offset <= 0 or len(data) != offset - start:
        raise ValueError("Dota 2 日志已变更，无法确认原对局。")
    return hashlib.sha256(data).hexdigest()


def load_host(directory, account):
    try:
        ticket = HostTicket(**json.loads(_record(directory, account).read_text(encoding="utf-8")))
        if (ticket.account == account and re.fullmatch(r"[a-f0-9]{64}", ticket.token)
                and re.fullmatch(r"[a-f0-9]{16}", ticket.round_id) and ticket.player in ticket.members):
            return ticket
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    return None


def restore_host(endpoint, ticket, name):
    import dota

    if dota.active_steam_account(require_running=True) != ticket.account:
        raise ValueError("请用原主机的 Steam 账号重连。")
    game = Path(ticket.game)
    log = dota.GameLog(game)
    log.running_pid, log.host_started, log.offset = ticket.pid, ticket.started, ticket.log_offset
    try:
        intact = log_anchor(log.path, log.offset) == ticket.log_anchor
        outcome = log.host_status() if intact else "abandoned"
    except (OSError, ValueError):
        outcome = "abandoned"
    if outcome not in MATCH_ENDED and not log.host_active():
        raise ValueError("原 Dota 2 主机端口暂未就绪，请重试。")
    link = RelaySocket(endpoint, {"op": "resume-host", "code": ticket.code,
                                  "token": ticket.token, "round": ticket.round_id})
    try:
        if outcome in MATCH_ENDED:
            link.send({"op": "host-end", "round": ticket.round_id, "outcome": outcome})
            return None, None
        room = Room(name, link, target=ticket.target if link.id == link.owner else None,
                    profile_account=ticket.account)
        room.id, room.owner, room.target = ticket.player, link.id == link.owner, ticket.target
        room.phase, room.round, room.hosted_round, room.host = "ready", ticket.round_id, ticket.round_id, room.id
        room.match_state, room.lobby, room.members = outcome, ticket.lobby, ticket.members
        room.revision = ticket.revision
        if room.owner:
            # Guests retained all subsequent state revisions from the original coordinator.
            room.revision = time.time_ns()
        room.local_account, room.local_ready = ticket.account, ticket.fingerprint
        room.hosted_accounts = {account for account, _ in room.waiting_roster}
        room.host_is_active, room.host_status = log.host_active, log.host_status
        room.host_players = lambda: log.connected_accounts
        link.serve_game(dota.GAME_PORT)
        return room, log
    except Exception:
        link.close()
        raise
    finally:
        if outcome in MATCH_ENDED:
            link.close()


def _record(directory, account):
    if not valid_steam_account(account):
        raise ValueError("无法读取用于重连的 Steam 账号。")
    return directory / f"{account}.json"


def save(directory, ticket):
    path = _record(directory, ticket.account)
    directory.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=directory, encoding="utf-8", delete=False) as pending:
        json.dump(asdict(ticket), pending)
    staged = Path(pending.name)
    try:
        staged.replace(path)
    finally:
        staged.unlink(missing_ok=True)


def load(directory, account):
    try:
        ticket = Ticket(**json.loads(_record(directory, account).read_text(encoding="utf-8")))
        if (type(ticket.peer) is not int or not 1024 <= ticket.peer <= 65535
                or not re.fullmatch(r"THDP-[A-Za-z0-9_-]{22}", ticket.host_code)):
            return None
        if (ticket.account == account and re.fullmatch(r"[a-f0-9]{16}", ticket.round_id)
                and re.fullmatch(r"[a-f0-9]{64}", ticket.fingerprint)
                and type(ticket.joined) is bool and 0 <= time.time() - ticket.saved_at <= MAX_AGE):
            return ticket
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    return None


def forget(directory, account):
    _record(directory, account).unlink(missing_ok=True)


def confirm_public(endpoint, ticket, cancelled, timeout=5):
    import base64

    if not ticket.peer:
        raise ValueError("这条旧房间记录不适用于公网大厅。")
    link = RelaySocket(endpoint, {"op": "resume", "code": ticket.host_code})
    key = base64.urlsafe_b64decode(ticket.host_code[5:] + "==")
    nonce = secrets.token_hex(16)
    addr = VIRTUAL_IP, ticket.peer
    packet = encode_packet(key, {"kind": "reconnect-check", "round": ticket.round_id,
                                 "nonce": nonce, "account": ticket.account})
    stop, next_query = time.monotonic() + timeout, 0
    try:
        while not cancelled.is_set() and time.monotonic() < stop:
            if link.uses_udp and not link.udp_registered:
                cancelled.wait(0.05)
                continue
            if time.monotonic() >= next_query:
                link.sendto(packet, addr)
                next_query = time.monotonic() + 0.35
            try:
                data, source = link.recvfrom(1024)
            except BlockingIOError:
                cancelled.wait(0.05)
                continue
            reply = decode_packet(key, data)
            if (source == addr and reply and reply.get("kind") == "reconnect-ready"
                    and reply.get("nonce") == nonce and reply.get("round") == ticket.round_id):
                return link, link.open_game(ticket.peer), game_password(key, ticket.round_id)
        if link.uses_udp and not link.udp_registered and not cancelled.is_set():
            raise ValueError("无法连通公网 UDP 中继，请检查网络后重试。")
        raise ValueError("原主机未响应，或这场公网对局已经结束。")
    except Exception:
        link.close()
        raise

