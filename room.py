"""Peer room coordination and connection measurements over the public relay."""

import base64
import hashlib
import hmac
import json
import math
import secrets
import statistics
import time

GAME_PORT = 27015
PROBE_COUNT = 12
MAX_PACKET = 8192
MAX_PLAYERS = 10
MAX_PLAYER_NAME = 64
PROBE_SECONDS = 6
HOST_SECONDS = 170
PEER_TIMEOUT = 8
MATCH_ENDED = {"finished": "游戏已结束。已返回大厅，可以加入下一间房。",
               "abandoned": "本地主机已退出，本局中止。已返回大厅。"}


def valid_steam_account(account):
    return (isinstance(account, str) and 1 <= len(account) <= 10
            and account.isascii() and account.isdecimal() and account[0] != "0" and int(account) <= 0xFFFFFFFF)


def encode_packet(key, message):
    body = json.dumps(message, ensure_ascii=False, separators=(",", ":")).encode()
    return hmac.digest(key, body, hashlib.sha256)[:16] + body


def decode_packet(key, data):
    signature, body = data[:16], data[16:]
    if hmac.compare_digest(signature, hmac.digest(key, body, hashlib.sha256)[:16]):
        message = json.loads(body)
        if isinstance(message, dict):
            return message
    return None


def game_password(key, round_id):
    return hmac.digest(key, round_id.encode(), "sha256")[:16].hex()


def link_quality(samples):
    ordered = sorted(samples.values())
    if len(ordered) < math.ceil(PROBE_COUNT * 0.75):
        return None
    by_sequence = ordered_packets(samples)
    return {
        "loss": PROBE_COUNT - len(ordered),
        "rtt": round(ordered[math.ceil(len(ordered) * 0.9) - 1], 1),
        "jitter": round(statistics.median(
            abs(a - b) for a, b in zip(by_sequence, by_sequence[1:])
        ), 1),
    }


def ordered_packets(samples):
    return [samples[index] for index in sorted(samples)]


class Room:
    def __init__(self, name, transport, target=None, profile_account=""):
        self.name = name.strip()[:MAX_PLAYER_NAME]
        if not self.name or (target is not None and not 1 <= target <= MAX_PLAYERS):
            transport.close()
            raise ValueError("房间昵称或人数无效。")
        self.owner = target is not None
        self.id = secrets.token_hex(8)
        self.sock = transport
        self.server = "127.0.0.1", transport.owner
        self.code = transport.code
        self.key = base64.urlsafe_b64decode(self.code[5:] + "==")
        self.target = target
        self.members = {}
        self.local_ready = ""
        self.local_account = ""
        self.profile_account = profile_account if valid_steam_account(profile_account) else ""
        self.phase = "lobby" if self.owner else "joining"
        self.round = ""
        self.host = ""
        self.error = ""
        self.scores = {}
        self.last_seen = time.monotonic()
        self.next_heartbeat = 0
        self.revision = 0
        self.lobby = secrets.token_hex(8) if self.owner else ""
        self.hello_revision = 0
        self.deadline = 0
        self.next_probe = 0
        self.probe_index = 0
        self.sent = {}
        self.samples = {}
        self.reports = {}
        self.host_result = None
        self.hosted_round = ""
        self.hosted_accounts = set()
        self.host_is_active = None
        self.host_status = None
        self.host_players = None
        self.connected_accounts = None
        self.match_state = ""
        self.match_heartbeat = None
        self.detached = False
        self.host_recovery = bool(getattr(transport, "host_resume", None))
        self.recovering_until = 0
        self.ended_round = ""

    def send(self, kind, address, **fields):
        try:
            payload = encode_packet(self.key, {"kind": kind, "id": self.id, **fields})
            self.sock.sendto(payload, tuple(address), probe=kind in ("probe", "pong"))
        except OSError:
            pass

    def broadcast(self):
        if not self.owner:
            return
        self._member_ping(self.id, self.server, self.name, self.local_ready, self.local_account,
                          profile=self.profile_account)
        if self.phase == "lobby":
            versions = {member["ready"] for member in self.members.values()} - {""}
            accounts = [member["account"] for member in self.members.values() if member["ready"]]
            self.error = ("玩家的蓝宝石地图版本不同。" if len(versions) > 1 else
                          "有两位玩家使用同一个 Steam 账号。" if len(accounts) != len(set(accounts)) else "")
        try:
            self.sock.publish(phase=self.phase, players=len(self.members),
                              preparing=any(member["ready"] for member in self.members.values()),
                              match_state=self.match_state, round=self.round,
                              host_peer=self.members[self.host]["address"][1]
                              if self.host_recovery and self.host in self.members else None)
        except OSError:
            pass
        self.revision += 1
        fields = dict(phase=self.phase, round=self.round, members=self.members, revision=self.revision,
                      host=self.host, target=self.target, error=self.error, scores=self.scores, lobby=self.lobby,
                      match_state=self.match_state)
        for member, state in self.members.items():
            if member != self.id:
                self.send("state", state["address"], **fields)

    def close(self):
        if self.host_recovery and self.phase == "ready":
            if self.hosted_round == self.round and self.host_status:
                state = self.host_status()
                if state in MATCH_ENDED:
                    self.end_match(state)
            self.sock.close()
            return
        if self.hosted_round and self.hosted_round == self.round:
            state = self.host_status() if self.host_status else ""
            self.end_match(state if state in MATCH_ENDED else "abandoned")
        if self.owner and self.match_state in MATCH_ENDED:
            self.broadcast()
        if self.owner:
            for member, state in self.members.items():
                if member != self.id:
                    self.send("closed", state["address"], round=self.round, match_state=self.match_state)
        else:
            self.send("leave", self.server)
        self.sock.close()

    def set_ready(self, fingerprint, account=""):
        if self.phase != "lobby":
            return
        if fingerprint and not valid_steam_account(account):
            raise ValueError("准备前需要读取当前 Steam 账号。")
        self.local_ready, self.local_account = fingerprint, account if fingerprint else ""
        if self.owner:
            self.broadcast()
        else:
            self._send_hello()

    @property
    def can_start(self):
        return (self.owner and self.phase == "lobby" and len(self.members) == self.target
                and bool(self.local_ready) and not self.error
                and all(member["ready"] == self.local_ready and valid_steam_account(member["account"])
                        for member in self.members.values()))

    def start(self):
        if not self.can_start:
            return False
        self._start_probe(secrets.token_hex(8), time.monotonic())
        self.broadcast()
        return True

    def _send_hello(self):
        self.hello_revision += 1
        self.send("hello", self.server, name=self.name, ready=self.local_ready, account=self.local_account,
                  profile=self.profile_account, lobby=self.lobby, revision=self.hello_revision)

    def reset(self):
        if self.owner and (self.phase == "failed" or self.phase == "ready" and not self.host_recovery):
            self.phase = "lobby"
            self.round = self.host = self.error = ""
            self.lobby = secrets.token_hex(8)
            self.local_ready = self.local_account = ""
            self.host_result = None
            self.hosted_round = ""
            self.match_state = ""
            self.match_heartbeat = None
            self.connected_accounts = None
            self.scores = {}
            self.sock.end_game()
            for peer in self.members.values():
                peer["ready"] = peer["account"] = ""
            self.broadcast()

    def _member_ping(self, player, source, name, ready, account, revision=0, profile=""):
        if player not in self.members and (self.phase != "lobby" or len(self.members) >= self.target):
            self.send("reject", source)
            return
        previous = self.members.get(player)
        if previous and (tuple(previous["address"]) != source or
                         revision and revision <= previous["hello_revision"]):
            return
        self.members[player] = {
            "address": source, "name": name.strip()[:MAX_PLAYER_NAME] or "玩家",
            "ready": ready, "account": account, "profile": profile,
            "seen": time.monotonic(), "hello_revision": revision,
        }

    def _start_probe(self, round_id, now):
        self.round = round_id
        self.phase = "probe"
        self.deadline = now + PROBE_SECONDS
        self.next_probe = now
        self.probe_index = 0
        self.sent.clear()
        self.samples.clear()
        self.reports.clear()
        self.host_result = None
        self.match_state = ""
        self.match_heartbeat = None
        self.connected_accounts = None

    def _fail(self, message):
        self.phase, self.error = "failed", message
        self.local_ready = self.local_account = ""

    def _receive(self, data, source, now, *, udp=False):
        message = decode_packet(self.key, data)
        if message is None:
            return
        kind, player = message.get("kind"), message.get("id")
        if self.sock.uses_udp and udp != (kind in ("probe", "pong")):
            return
        if kind == "reconnect-check":
            nonce, account = message.get("nonce"), message.get("account")
            if (self.hosted_round and message.get("round") == self.hosted_round
                    and valid_steam_account(account) and account in self.hosted_accounts
                    and isinstance(nonce, str) and len(nonce) == 32
                    and self.match_state not in MATCH_ENDED and self.host_is_active and self.host_is_active()):
                self.send("reconnect-ready", source, round=self.hosted_round, nonce=nonce)
            return
        if not isinstance(player, str) or len(player) != 16 or player == self.id:
            return
        if not self.owner and source == self.server:
            if self.detached:
                return
            if kind == "state" and self.id in message["members"]:
                if self.ended_round and message["round"] == self.ended_round:
                    return
                revision = message["revision"]
                if type(revision) is not int or revision <= self.revision:
                    return
                self.revision = revision
                previous = self.phase
                self.last_seen = now
                self.members = message["members"]
                self.target = message["target"]
                lobby = message["lobby"]
                if self.lobby and self.lobby != lobby:
                    self.local_ready = self.local_account = ""
                self.lobby = lobby
                self.host, self.error, self.scores = message["host"], message["error"], message["scores"]
                if message["phase"] == "probe" and message["round"] != self.round:
                    self._start_probe(message["round"], now)
                if previous != message["phase"] and (message["phase"] == "failed" or
                        message["phase"] == "lobby" and previous != "joining"):
                    self.local_ready = self.local_account = ""
                if self.match_state in MATCH_ENDED:
                    return
                self.phase, self.round = message["phase"], message["round"]
                match_state = message.get("match_state")
                if self.phase == "lobby":
                    self.match_state = ""
                    self.match_heartbeat = None
                    self.connected_accounts = None
                    if previous != "lobby":
                        self.sock.end_game()
                elif self.phase == "ready" and match_state in MATCH_ENDED:
                    self.end_match(match_state)
                elif self.phase == "ready" and match_state == "playing":
                    self.match_state = "playing"
                elif self.phase == "ready" and match_state == "waiting" and not self.match_state:
                    self.match_state = "waiting"
                if self.phase == "lobby" or (self.round and self.round != self.hosted_round):
                    self.hosted_round = ""
                return
            if kind in ("reject", "closed"):
                outcome = message.get("match_state")
                if kind == "closed" and self.round and message.get("round") == self.round and outcome in MATCH_ENDED:
                    self.end_match(outcome)
                elif kind == "closed" and self.phase == "ready" and self.coordinator_is_host():
                    self.end_match("abandoned")
                self.phase = "disconnected"
                self.error = "房间已满或已经开局。" if kind == "reject" else "创建者已关闭房间。"
                return
        if self.owner and kind == "hello":
            name, ready, account = message.get("name"), message.get("ready"), message.get("account")
            profile = message.get("profile")
            revision = message.get("revision")
            if (isinstance(name, str) and isinstance(ready, str) and len(ready) in (0, 64)
                    and type(revision) is int and revision > 0):
                if message.get("lobby") != self.lobby or not ready or not valid_steam_account(account):
                    ready = account = ""
                self._member_ping(player, source, name, ready, account, revision,
                                  profile if valid_steam_account(profile) else "")
            return
        member = self.members.get(player)
        if not member or tuple(member["address"]) != source:
            return
        if kind == "leave" and self.owner:
            if player == self.host and self.phase == "ready":
                self.end_match("abandoned")
            del self.members[player]
            if self.phase in ("probe", "starting"):
                self._fail("匹配时有玩家离开。")
        round_id, index = message.get("round"), message.get("index")
        if udp and kind == "probe" and self.phase == "lobby" and isinstance(round_id, str) and len(round_id) == 16:
            # A UDP probe may arrive before the WSS announcement of the round.
            if type(index) is int and 0 <= index < PROBE_COUNT:
                self.send("pong", source, round=round_id, index=index)
            return
        if round_id != self.round or not self.round:
            return
        if self.phase == "probe" and type(index) is int and 0 <= index < PROBE_COUNT:
            if kind == "probe":
                self.send("pong", source, round=self.round, index=index)
            elif kind == "pong" and (player, index) in self.sent:
                elapsed = (now - self.sent.pop((player, index))) * 1000
                self.samples.setdefault(player, {})[index] = elapsed
        if self.owner and self.phase == "probe" and kind == "report":
            self.reports[player] = self._valid_report(message.get("links"))
        if self.owner and self.phase == "starting" and kind == "host-result" and player == self.host:
            self._apply_host_result(message.get("ok") is True, str(message.get("detail", ""))[:160])
        if kind == "match-status" and player == self.host and self.phase in ("ready", "disconnected"):
            status = message.get("status")
            if status not in ("waiting", "playing", "finished", "abandoned"):
                return
            self.match_heartbeat = now
            connected = message.get("connected")
            if isinstance(connected, list) and len(connected) <= MAX_PLAYERS:
                self.connected_accounts = {account for account in connected if valid_steam_account(account)}
            if self.owner:
                member["seen"] = now
            if status in MATCH_ENDED:
                self.end_match(status)
            elif status == "playing" and self.match_state not in MATCH_ENDED:
                self.match_state = "playing"
            elif status == "waiting" and not self.match_state:
                self.match_state = "waiting"

    def _valid_report(self, links):
        result = {}
        if not isinstance(links, dict):
            return result
        for peer in self.members.keys() & links.keys():
            link = links[peer]
            if not isinstance(link, dict) or set(link) != {"loss", "rtt", "jitter"}:
                continue
            if (type(link["loss"]) is int and 0 <= link["loss"] <= 3 and
                    all(type(link[k]) in (int, float) and 0 <= link[k] <= 6000
                        for k in ("rtt", "jitter"))):
                result[peer] = link
        return result

    def _measure(self, now):
        if self.sock.uses_udp and not self.sock.udp_registered:
            return
        if self.probe_index < PROBE_COUNT and now >= self.next_probe:
            for peer, state in self.members.items():
                if peer != self.id:
                    self.sent[(peer, self.probe_index)] = now
                    self.send("probe", state["address"], round=self.round, index=self.probe_index)
            self.probe_index += 1
            self.next_probe = now + 0.18

    def _report(self):
        return {peer: quality for peer, values in self.samples.items()
                if (quality := link_quality(values)) is not None}

    def _check_host_path(self, now):
        self.reports[self.id] = self._report()
        scores = {}
        for candidate in self.members:
            links = []
            for peer in self.members.keys() - {candidate}:
                outbound = self.reports.get(candidate, {}).get(peer)
                inbound = self.reports.get(peer, {}).get(candidate)
                if outbound is not None and inbound is not None:
                    links.extend((outbound, inbound))
            if len(links) == 2 * (len(self.members) - 1):
                scores[candidate] = [max((link[metric] for link in links), default=0)
                                     for metric in ("loss", "rtt", "jitter")]
        self.scores = scores
        if not scores:
            self._fail("没有玩家通过与全员的双向 UDP 测速。请检查 UDP 端口和网络后重试。"
                       if self.sock.uses_udp else "没有玩家通过与全员的双向测速。请检查公网连接后重试。")
            return
        self.host = min(scores, key=lambda player: (scores[player], player != self.id, player))
        self.phase = "starting"
        self.deadline = now + HOST_SECONDS

    def _apply_host_result(self, ok, detail):
        if ok:
            self.phase = "ready"
        else:
            self._fail(detail or "主机启动 Dota 2 失败。")

    def finish_host(self, ok, detail="", is_active=None, status=None, players=None):
        if self.phase == "starting" and self.host == self.id:
            if ok and is_active:
                self.hosted_round = self.round
                self.hosted_accounts = {account for account, _ in self.waiting_roster}
                self.host_is_active = is_active
                self.host_status = status
                self.host_players = players
                if status:
                    self.match_state = "waiting"
            self.host_result = (ok, detail)
            if self.owner:
                self._apply_host_result(ok, detail)
                self.broadcast()

    def coordinator_is_host(self):
        return tuple(self.members.get(self.host, {}).get("address", ())) == self.server

    def end_match(self, outcome):
        if self.match_state in MATCH_ENDED:
            return
        if self.host_recovery and self.phase == "ready":
            if self.host == self.id and self.hosted_round == self.round:
                try:
                    self.sock.send({"op": "host-end", "round": self.round, "outcome": outcome})
                except OSError:
                    pass
            return
        if self.hosted_round and self.hosted_round == self.round:
            # A host selected by an older client may still be running after the creator left.
            for _ in range(3):
                self.send_match_status(outcome)
        self.match_state = outcome
        self.hosted_round = ""
        self.local_ready = self.local_account = ""

    def send_match_status(self, status):
        connected = sorted(self.host_players() & self.hosted_accounts) if self.host_players else None
        for member, peer in self.members.items():
            if member != self.id:
                self.send("match-status", peer["address"], round=self.round, status=status, connected=connected)

    @property
    def waiting_roster(self):
        return tuple((member["account"], member["name"]) for member in self.members.values())

    @property
    def game_password(self):
        return game_password(self.key, self.round)

    def connect_game(self, *, fresh=False):
        return self.sock.open_game(self.members[self.host]["address"][1], fresh=fresh)

    def _relay_event(self, event, now):
        if event["round"] != self.round:
            return
        if event["op"] == "host-offline":
            self.recovering_until = now + event["seconds"]
            self.connected_accounts = None
        elif event["op"] == "host-online":
            self.recovering_until = 0
        elif event["op"] == "host-ended":
            if event["outcome"] == "finished":
                self.match_state = "finished"
                self.hosted_round = ""
                self.recovering_until = 0
                return
            self.ended_round = self.round
            self.owner = event["owner"] == self.sock.id
            self.server = "127.0.0.1", event["owner"]
            self.revision = 0
            if self.owner:
                self.lobby = secrets.token_hex(8)
                for member in self.members.values():
                    member["seen"] = now
                    member["ready"] = member["account"] = ""
            self.phase, self.round, self.host = "lobby", "", ""
            self.local_ready = self.local_account = self.hosted_round = ""
            self.recovering_until = 0
            self.match_state = ""
            self.connected_accounts = self.match_heartbeat = self.host_result = None
            self.scores = {}
            self.sock.end_game()

    def tick(self):
        now = time.monotonic()
        if self.sock.closed:
            if not self.host_recovery and self.phase == "ready" and self.host == self.id:
                self.end_match("abandoned")
            self.phase = "disconnected"
            self.error = "与公网中继的连接已断开。"
            return
        channels = (False, True) if self.sock.uses_udp else (False,)
        for udp in channels:
            for _ in range(80):
                try:
                    data, source = self.sock.recvfrom(MAX_PACKET, probe=udp)
                except OSError:
                    break
                try:
                    self._receive(data, source, time.monotonic(), udp=udp)
                except (ValueError, TypeError, AttributeError, KeyError, OverflowError):
                    continue
        if self.host_recovery:
            while not self.sock.events.empty():
                self._relay_event(self.sock.events.get_nowait(), now)
        managed_match = self.host_recovery and self.phase == "ready"
        if self.owner:
            for member, state in list(self.members.items()):
                if not managed_match and member != self.id and now - state["seen"] > PEER_TIMEOUT:
                    if member == self.host and self.phase == "ready":
                        self.end_match("abandoned")
                    del self.members[member]
                    if self.phase in ("probe", "starting"):
                        self._fail("匹配时有玩家失去连接。")
        elif not managed_match and now - self.last_seen > PEER_TIMEOUT and self.phase != "disconnected":
            if self.phase == "ready" and self.coordinator_is_host():
                self.end_match("abandoned")
            self.phase = "disconnected"
            self.error = "联系不到房间。请检查网络或房间码。"
        if self.phase == "probe":
            self._measure(now)
            if self.owner and now >= self.deadline:
                self._check_host_path(now)
        if self.owner and self.phase == "starting" and now >= self.deadline:
            self._fail("等待主机启动超时。请检查 Dota 2 控制台。")
        if (not managed_match and not self.owner and self.match_heartbeat is not None
                and now - self.match_heartbeat > PEER_TIMEOUT and self.phase in ("ready", "disconnected")):
            self.end_match("abandoned")
        if now < self.next_heartbeat:
            return
        self.next_heartbeat = now + 0.35
        if self.hosted_round and self.hosted_round == self.round and self.phase in ("ready", "disconnected") and self.host_status:
            status = self.host_status()
            if status in MATCH_ENDED:
                self.end_match(status)
            else:
                if status == "playing":
                    self.match_state = status
                self.send_match_status(status)
        if self.phase == "disconnected":
            return
        if self.owner:
            self.broadcast()
        else:
            self._send_hello()
            if self.phase == "probe" and self.probe_index >= PROBE_COUNT:
                self.send("report", self.server, round=self.round, links=self._report())
            if self.phase == "starting" and self.host_result is not None:
                ok, detail = self.host_result
                self.send("host-result", self.server, round=self.round, ok=ok, detail=detail)

