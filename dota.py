"""Steam discovery, local VPK preparation and starting Dota 2."""

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import time
import winreg

import dota_window
from room import GAME_PORT, MAX_PLAYER_NAME, valid_steam_account
from steam_keyvalues import read_keyvalues
from vpk import INLINE_ARCHIVE, VPK
from workshop_revision import WORKSHOP

ADDON = "thd_sapphire_public"
MAP = "1_thdots_map"
NO_WINDOW = subprocess.CREATE_NO_WINDOW
STATE = Path(os.environ["LOCALAPPDATA"]) / "THDSapphire"
ASSETS = Path(__file__).resolve().parent
APP_ICON = ASSETS / "assets" / "thd-icon.ico"
SETUP = b"S:Gamerules: entering state 'DOTA_GAMERULES_STATE_CUSTOM_GAME_SETUP'"
GAME_SPAWN = f"SV:  Spawn Server: {MAP}".encode()
SOCKET_OPEN = f"Network socket 'server' opened on port {GAME_PORT}".encode()
PATCH_ACTIVE = b"[SapphirePlatform] waiting for "
SERVER_ID = re.compile(rb"Gameserver logged on to Steam, assigned identity steamid:(\d+)")
SERVER_PLAYING = re.compile(rb"S:Gamerules: entering state 'DOTA_GAMERULES_STATE_(?:HERO_SELECTION|"
                            rb"STRATEGY_TIME|TEAM_SHOWCASE|PRE_GAME|GAME_IN_PROGRESS)'")
POST_GAME = b"Gamerules: entering state 'DOTA_GAMERULES_STATE_POST_GAME'"
CLIENT_GAME_STATE = re.compile(
    rb"C:Gamerules: entering state 'DOTA_GAMERULES_STATE_(?:CUSTOM_GAME_SETUP|HERO_SELECTION|"
    rb"STRATEGY_TIME|TEAM_SHOWCASE|PRE_GAME|GAME_IN_PROGRESS|POST_GAME)'"
)
KEY_BINDING = re.compile(r'(?m)^[ 	]*"([^"\r\n]+)"[ 	]+"([^"\r\n]*)"[ 	]*(?://[^\r\n]*)?$')
PLAYER_CONNECTION = re.compile(rb"PR:SetConnectionState \d+:\[U:1:(\d+)\] DOTA_CONNECTION_STATE_([A-Z_]+)")
CONSOLE_HELP = "请在 Dota 2 设置中搜索并启用「控制台」，确认已绑定快捷键，回到主菜单后重试。"
CLEAR_LOCAL_SERVER_PASSWORD = 'sv_password ""'
RETURN_TO_DASHBOARD = f'password ""; {CLEAR_LOCAL_SERVER_PASSWORD}; disconnect'
WAITING_ASSETS = (
    "panorama/layout/custom_game/thd_team_select.vxml_c",
    "panorama/scripts/custom_game/thd_sapphire_waiting.vjs_c",
    "panorama/styles/custom_game/thd_sapphire_waiting.vcss_c",
)


def load_settings():
    try:
        data = json.loads((STATE / "settings.json").read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_settings(settings):
    STATE.mkdir(parents=True, exist_ok=True)
    target = STATE / "settings.json"
    pending = target.with_suffix(".tmp")
    pending.write_text(json.dumps(settings, ensure_ascii=False), encoding="utf-8")
    pending.replace(target)


def steam_path():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as key:
            directory = Path(winreg.QueryValueEx(key, "SteamPath")[0])
            if (directory / "steam.exe").is_file():
                return directory
    except OSError:
        pass
    raise ValueError("找不到 Steam。请先打开并登录 Steam 或蒸汽平台。")


def active_steam_account(*, require_running=False):
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam\ActiveProcess") as key:
            account = str(winreg.QueryValueEx(key, "ActiveUser")[0])
            if valid_steam_account(account):
                if not require_running:
                    return account
                pid = winreg.QueryValueEx(key, "pid")[0]
                path = dota_window.process_executable(pid) if type(pid) is int and pid > 0 else None
                if path and path.name.casefold() in ("steam.exe", "steamchina.exe"):
                    return account
    except OSError:
        pass
    raise ValueError("暂时无法读取当前 Steam 账号。请先打开并登录 Steam，再重试。")


@dataclass(frozen=True)
class SteamIdentity:
    account_id: str
    steam_id64: str
    nickname: str


def steam_identity():
    try:
        account = active_steam_account(require_running=True)
    except ValueError:
        return None
    steam_id = str(76561197960265728 + int(account))
    try:
        accounts = read_keyvalues(steam_path() / "config/loginusers.vdf")["users"]
        nickname = accounts[steam_id]["PersonaName"]
        nickname = "".join(character if character >= " " else " " for character in nickname).strip()
    except (OSError, ValueError, KeyError, TypeError):
        nickname = ""
    return SteamIdentity(account, steam_id, nickname)


def open_steam():
    subprocess.Popen([str(steam_path() / "steam.exe")], creationflags=NO_WINDOW)



def steam_libraries():
    steam = steam_path()
    libraries = [steam]
    try:
        entries = (steam / "steamapps/libraryfolders.vdf").read_text(encoding="utf-8")
        libraries.extend(Path(value.replace("\\\\", "\\")) for value in re.findall(r'"path"\s+"([^"]+)"', entries))
    except OSError:
        pass
    return list(dict.fromkeys(libraries))


def find_dota():
    for library in steam_libraries():
        game = library / "steamapps/common/dota 2 beta"
        if (game / "game/bin/win64/dota2.exe").is_file():
            return game
    return None


def workshop_vpk(game):
    return game.parent.parent / f"workshop/content/570/{WORKSHOP}/{WORKSHOP}.vpk"


def remap_native_conflicts(package, native_ids):
    # Custom items and abilities share Dota's numeric ID namespace.
    native = {int(n) for n in re.findall(rb'"[^"\n]+"\s+"([0-9]+)"', native_ids)}
    pattern = re.compile(rb'^([ \t]*"ID"[ \t]+")([0-9]+)(")', re.M)
    candidates = {}
    reserved = set(native)
    for path in package.entries:
        if (path.startswith("scripts/npc/") and path.endswith((".txt", ".kv")) and
                (("abilit" in path and "override" not in path) or "npc_items_custom" in path or "/telent/" in path)):
            candidates[path] = data = package.read(path)
            reserved.update(int(match[1]) for match in pattern.findall(data))

    next_id = 30000

    def replace(match):
        nonlocal next_id
        if int(match[2]) not in native:
            return match[0]
        while next_id in reserved:
            next_id += 1
        if next_id >= 32768:
            raise ValueError("Dota 已保留全部可用的自定义技能编号。")
        reserved.add(next_id)
        result = match[1] + str(next_id).encode() + match[3]
        next_id += 1
        return result

    replacements = {}
    for path, data in candidates.items():
        patched = pattern.sub(replace, data)
        if patched != data:
            replacements[path] = patched
    return replacements


def waiting_ui_hashes(vpk):
    # The Workshop map owns the UI. VPK.read checks the entry length and CRC.
    hashes = []
    for path in WAITING_ASSETS:
        try:
            data = vpk.read(path)
            if not data:
                raise ValueError("Empty entry")
            hashes.append(hashlib.sha256(data).digest())
        except (KeyError, OSError, ValueError) as error:
            raise ValueError(f"工坊地图的等待界面缺失或损坏（{Path(path).name}）。请更新或重新下载蓝宝石地图。") from error
    return hashes


def prepare_game(game, source=None):
    executable = game / "game/bin/win64/dota2.exe"
    if not executable.is_file():
        raise ValueError("请选择 Dota 2 的安装目录（dota 2 beta）。")
    source = Path(source) if source else workshop_vpk(game)
    if not source.is_file():
        raise ValueError(f"请先在 Steam 订阅蓝宝石公版（{WORKSHOP}），等下载完成后重试。")
    vpk = VPK(source)
    ui_hashes = waiting_ui_hashes(vpk)
    archives = [vpk.archive_path(index) for index in sorted(vpk.payload_lengths()) if index != INLINE_ARCHIVE]
    source_hashes = []
    for part in (source, *archives):
        with part.open("rb") as stream:
            source_hashes.append(hashlib.file_digest(stream, "sha256").hexdigest())
    source_hash = ":".join(source_hashes)
    lua = (ASSETS / "listen_room.lua").read_bytes().lstrip(b"\xef\xbb\xbf")
    ids = VPK(game / "game/dota/pak01_dir.vpk").read("scripts/npc/npc_ability_ids.txt")
    # Keep the existing room fingerprint when the map provides identical assets.
    version_hash = hashlib.sha256(f"{WORKSHOP}:{source_hash}:sapphire-addon-v5:".encode() + lua + ids)
    for digest in ui_hashes:
        version_hash.update(digest)
    fingerprint = version_hash.hexdigest()
    # The launcher owns only this distinct addon. The Workshop copy is the input.
    dest = game / "game/dota_addons" / ADDON
    dest.parent.mkdir(parents=True, exist_ok=True)
    package, version = dest / "pak01_dir.vpk", dest / "platform-version.txt"
    if package.is_file() and version.is_file() and version.read_text() == fingerprint:
        try:
            installed = VPK(package)
            if (lua in installed.read("scripts/vscripts/addon_game_mode.lua")
                    and all(installed.archive_path(index).stat().st_size >= installed.archive_offset(index) + length
                            for index, length in installed.payload_lengths().items())):
                return fingerprint
        except (OSError, ValueError, KeyError):
            pass

    script_path = "scripts/vscripts/addon_game_mode.lua"
    bootstrap = "scripts/vscripts/util/simple_room_bootstrap.lua"
    if f"maps/{MAP}.vpk" not in vpk.entries:
        raise ValueError("工坊包缺少蓝宝石 5v5 地图。")
    script = vpk.read(script_path)
    info = vpk.read("addoninfo.txt")
    info, count = re.subn(rb'("1_thdots_map"\s*\{\s*"MaxPlayers"\s*")\d+(")', rb'\g<1>10\2', info)
    if count != 1 or b"function Activate(" not in script:
        raise ValueError("工坊包结构与蓝宝石联机版不兼容。")
    activation = b"function Activate()"
    # The public entry may declare Activate() earlier for its own role. Patch
    # the full gameplay function, whose definition is last.
    prefix, actual, suffix = script.rpartition(activation)
    if not actual:
        raise ValueError("找不到蓝宝石地图的运行入口。")
    setup = b'\n    sapphireSetup()'
    # The original Activate initializes GameRules.rank before the hook runs.
    if b"TableManager:Init()" not in suffix:
        raise ValueError("蓝宝石地图的运行入口已变化。")
    suffix = suffix.replace(b"TableManager:Init()", b"TableManager:Init()" + setup, 1)
    replacements = remap_native_conflicts(vpk, ids)
    replacements.update({script_path: prefix + lua + b"\n" + actual + suffix, "addoninfo.txt": info})
    if bootstrap in vpk.entries:
        role = vpk.read(bootstrap)
        entry = b"function M.IsEntry()"
        if entry not in role:
            raise ValueError("工坊包的地图入口已变化。")
        replacements[bootstrap] = role.replace(
            entry, entry + b'\n    if not IsDedicatedServer() then return false end', 1,
        )
    import tempfile
    with tempfile.TemporaryDirectory(prefix="sapphire-", dir=dest.parent) as staging:
        prepared = Path(staging) / "prepared"
        prepared.mkdir()
        vpk.patch(replacements, prepared / package.name)
        (prepared / version.name).write_text(fingerprint, encoding="ascii")
        previous = Path(staging).with_name(Path(staging).name + "-previous")
        if dest.exists():
            dest.rename(previous)
        try:
            prepared.rename(dest)
        except OSError:
            if previous.exists():
                previous.rename(dest)
            raise
        if previous.exists():
            previous.rename(Path(staging) / "previous")
    return fingerprint


def dota_running():
    rows = subprocess.check_output(
        ["tasklist.exe", "/FI", "IMAGENAME eq dota2.exe", "/FO", "CSV", "/NH"],
        creationflags=NO_WINDOW, timeout=8,
    )
    return b'"dota2.exe"' in rows.lower()


def password_arg(password):
    if not re.fullmatch("[a-f0-9]{32}", password):
        raise ValueError("房间密码格式无效。")
    return password


def connect_args(address, password):
    host, sep, port = address.rpartition(":")
    if not sep or not port.isascii() or not port.isdecimal() or not 1024 <= int(port) <= 65535:
        raise ValueError("游戏地址无效。")
    if host != "127.0.0.1":
        raise ValueError("游戏地址无效。")
    return ["+password", password_arg(password), "+connect", f"{host}:{int(port)}"]


def start_dota(args):
    subprocess.Popen(
        [str(steam_path() / "steam.exe"), "-applaunch", "570", "-console", "-condebug", *args],
        creationflags=NO_WINDOW,
    )


def host_args(count, password, roster_tag=""):
    if not 1 <= count <= 10:
        raise ValueError("对局人数无效。")
    if roster_tag and not re.fullmatch(r"sapphire_[a-f0-9]{16}", roster_tag):
        raise ValueError("对局名单标识无效。")
    return [
        "-port", str(GAME_PORT),
        "+sv_lan", "0", "+password", password_arg(password), "+sv_password", password, "+sv_visiblemaxplayers", str(count),
        *(["+sv_tags", roster_tag] if roster_tag else []),
        "+dota_launch_custom_game", ADDON, MAP,
    ]


def write_waiting_roster(game, round_id, members):
    if not re.fullmatch(r"[a-f0-9]{16}", round_id) or not 1 <= len(members) <= 10:
        raise ValueError("房间名单无效。")
    if any(not valid_steam_account(account) for account, _ in members):
        raise ValueError("有玩家的 Steam 身份尚未就绪。请重新准备。")
    if len({account for account, _ in members}) != len(members):
        raise ValueError("房间里有重复的 Steam 账号。")

    directory = game / "game/dota/scripts/thd_platform"
    directory.mkdir(parents=True, exist_ok=True)
    output = directory / f"roster_{round_id}.txt"
    lines = ['"roster"', '{']
    for index, (account, name) in enumerate(members, 1):
        # Valve KeyValues entries are kept on a single line and never contain syntax.
        name = "".join(c if c >= " " else " " for c in name[:MAX_PLAYER_NAME]).replace('"', '＂').replace("\\", '＼')
        lines.append(f'    "{index}" {{ "account" "{account}" "name" "{name}" }}')
    pending = output.with_suffix(".tmp")
    pending.write_text("\n".join([*lines, "}", ""]), encoding="utf-8")
    pending.replace(output)
    return output


def dispatch_game(game, args, is_host, cancelled):
    log = GameLog(game)
    if not is_host:
        log.connect_address = args[args.index("+connect") + 1].encode("ascii")
    if cancelled.is_set():
        raise ValueError("房间操作已取消。")
    if not dota_running():
        if cancelled.is_set():
            raise ValueError("房间操作已取消。")
        start_dota(args)
        return log

    hwnd = dota_window.game_window(game / "game/bin/win64/dota2.exe")
    pid = dota_window.process_id(hwnd)
    started = dota_window.process_started(pid)
    if log.current_game_in_progress(started):
        raise ValueError("Dota 2 还在其他对局。回到主菜单后点「重试」，无需退出游戏。")
    if is_host and not log.live_log_expected:
        raise ValueError("当前 Dota 2 没有记录主机认证日志。请退出游戏，再点「重试建立主机」，平台会重新启动 Dota 2。")
    if dota_window.owns_game_port(pid, GAME_PORT):
        raise ValueError("Dota 2 还有一场本地游戏。回到主菜单后点「重试」，无需退出游戏。")
    commands = []
    start = args.index("+sv_lan") if is_host else 0
    for arg in args[start:]:
        if arg.startswith("+"):
            commands.append(arg[1:])
        else:
            commands[-1] += " " + arg
    if not is_host:
        commands.insert(0, CLEAR_LOCAL_SERVER_PASSWORD)
    command = "hideconsole; " + "; ".join(commands)
    log.running_pid = dota_window.send_command(game, command, cancelled,
                                               console_key=console_key(game), expected_pid=pid)
    return log


def console_binding(game, account):
    cfg = game / "game/dota/cfg"
    paths = []
    if account:
        paths.append(cfg / f"user_keys_{account}_slot0.vcfg")
        try:
            steam_cfg = steam_path() / "userdata" / account / "570"
            paths.extend((steam_cfg / "local/cfg/user_keys_0_slot0.vcfg", steam_cfg / "remote/user_keys.vcfg"))
        except ValueError:
            pass
    shared = cfg / "user_keys_0_slot0.vcfg"

    newest = -1
    saved = {}
    for path in (*paths, shared):
        if path == shared and newest >= 0:
            break
        try:
            modified = path.stat().st_mtime_ns
            if modified <= newest:
                continue
            text = path.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeError):
            continue
        if not re.search(r'(?m)^\s*"bindings"\s*\{', text):
            continue
        newest = modified
        saved = {key.upper(): action for key, action in KEY_BINDING.findall(text)}
    for key, action in saved.items():
        if action.casefold() == "toggleconsole":
            return key
    try:
        defaults = KEY_BINDING.findall((cfg / "user_keys_default.vcfg").read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError):
        defaults = [("\\", "toggleconsole")]
    return next((key.upper() for key, action in defaults
                 if action.casefold() == "toggleconsole" and key.upper() not in saved), None)


def console_key(game):
    try:
        account = active_steam_account()
    except ValueError:
        account = None
    binding = console_binding(game, account)
    if binding is None:
        raise ValueError("Dota 2 未绑定控制台。请在「设置 → 快捷键 → 界面」设置后重试。")
    return dota_window.virtual_key(binding)


def send_console(game, command, cancelled, log):
    def preflight(submit):
        marker = f"sapphire_{secrets.token_hex(8)}"
        folder = game / "game/dota"
        previous = set(folder.glob("condump[0-9][0-9][0-9].txt")) if not log.live_log_expected else set()
        submit(f"echo {marker}" if log.live_log_expected else f"echo {marker}; condump")
        stop = time.monotonic() + 2.5
        while not cancelled.is_set() and time.monotonic() < stop:
            if log.live_log_expected:
                log.read()
                if marker.encode() in log.observed:
                    return
            else:
                for dump in set(folder.glob("condump[0-9][0-9][0-9].txt")) - previous:
                    try:
                        data = dump.read_bytes()
                        if marker.encode() not in data:
                            continue
                        dump.unlink(missing_ok=True)
                    except OSError:
                        continue
                    if GameLog.in_progress(data):
                        raise ValueError("Dota 2 仍在对局中。请回到主菜单后再重试。")
                    return
            cancelled.wait(0.05)
        if cancelled.is_set():
            raise ValueError("房间操作已取消。")
        raise ValueError(CONSOLE_HELP)

    return dota_window.send_command(game, command, cancelled, console_key=console_key(game), preflight=preflight)


def prepared_for_reconnect(game, fingerprint):
    folder = game / "game/dota_addons" / ADDON
    try:
        return ((folder / "pak01_dir.vpk").is_file()
                and (folder / "platform-version.txt").read_text(encoding="ascii").strip() == fingerprint)
    except (OSError, UnicodeError):
        return False


def clear_connect_password(game, log, cancelled):
    hwnd = dota_window.game_window(game / "game/bin/win64/dota2.exe")
    pid = dota_window.process_id(hwnd)
    if log.running_pid and pid != log.running_pid:
        return
    if log.current_game_in_progress(dota_window.process_started(pid)):
        return
    command = f"hideconsole; {RETURN_TO_DASHBOARD}" if log.dashboard_failed() else 'hideconsole; password ""'
    send_console(game, command, cancelled, log)


class GameLog:
    def __init__(self, game):
        self.game = game
        self.path = game / "game/dota/console.log"
        self.offset = self.path.stat().st_size if self.path.exists() else 0
        self.observed = bytearray()
        self.connect_address = b""
        self.running_pid = None
        self.host_started = None
        self.client_started = None
        self.match_state = "waiting"
        self.port_missing_at = None
        self.live_log_expected = True
        self.connected_accounts = set()

    def read(self):
        try:
            with self.path.open("rb") as log:
                if self.path.stat().st_size < self.offset:
                    self.offset = 0
                    self.observed.clear()
                log.seek(self.offset)
                data = log.read()
                self.offset = log.tell()
        except OSError:
            return
        self.observed.extend(data)

    def current_game_in_progress(self, started):
        try:
            # A running session launched without console logging can leave an old file.
            self.live_log_expected = started is not None and self.path.stat().st_mtime >= started
            if not self.live_log_expected:
                return False
            with self.path.open("rb") as stream:
                stream.seek(max(0, self.offset - 262144))
                tail = stream.read()
        except OSError:
            self.live_log_expected = False
            return False
        return self.in_progress(tail)

    @staticmethod
    def in_progress(tail):
        states = re.findall(rb"C:Gamerules: entering state 'DOTA_GAMERULES_STATE_([A-Z_]+)'", tail)
        if not states or states[-1] in (b"INIT", b"POST_GAME"):
            return False
        last_state = tail.rfind(b"C:Gamerules: entering state ")
        return not any(marker in tail[last_state:] for marker in
                       (b"Disconnected from server", b"HostStateRequest::Start(HSR_IDLE)",
                        b"NETWORK_DISCONNECT_QUIT", b"Source2Shutdown"))

    def host_ready(self):
        self.read()
        if not self.host_map_loaded():
            return False
        identities = list(SERVER_ID.finditer(self.observed))
        if not identities:
            return False
        host = identities[-1]
        status = re.findall(rb"AuthStatus \(steamid:" + host[1] + rb"\):\s+([A-Za-z]+)",
                            self.observed[host.end():])
        return bool(status and status[-1] == b"OK")

    def host_map_loaded(self):
        return all(marker in self.observed for marker in (GAME_SPAWN, SOCKET_OPEN, PATCH_ACTIVE, SETUP))

    def monitor_host(self):
        self.track_host_players()
        try:
            if not self.running_pid:
                hwnd = dota_window.game_window(self.game / "game/bin/win64/dota2.exe")
                self.running_pid = dota_window.process_id(hwnd)
            self.host_started = dota_window.process_started(self.running_pid)
            self.observed.clear()
        except (ValueError, OSError):
            self.host_started = None

    def host_active(self):
        return self.host_status() in ("waiting", "playing") and self.port_missing_at is None

    def host_status(self):
        if self.match_state in ("finished", "abandoned"):
            return self.match_state
        self.read()
        self.track_host_players()
        if b"S:" + POST_GAME in self.observed:
            self.match_state = "finished"
        elif (not self.running_pid or self.host_started is None
              or dota_window.process_started(self.running_pid) != self.host_started
              or b"[Server] SV:  Server shutting down:" in self.observed
              or b"Source2Shutdown" in self.observed):
            self.match_state = "abandoned"
        else:
            if SERVER_PLAYING.search(self.observed):
                self.match_state = "playing"
            if dota_window.owns_game_port(self.running_pid, GAME_PORT):
                self.port_missing_at = None
            elif self.port_missing_at is None:
                self.port_missing_at = time.monotonic()
            elif time.monotonic() - self.port_missing_at >= 3:
                self.match_state = "abandoned"
        del self.observed[:-256]
        return self.match_state

    def track_host_players(self):
        for account, state in PLAYER_CONNECTION.findall(self.observed):
            identity = account.decode("ascii")
            if state == b"CONNECTED":
                self.connected_accounts.add(identity)
            else:
                self.connected_accounts.discard(identity)

    def client_joined(self):
        self.read()
        return (self.client_connect_started() and f'Map: "{MAP}"'.encode() in self.observed
                and bool(CLIENT_GAME_STATE.search(self.observed)))

    def client_connect_started(self):
        return (not self.connect_address
                or b"Remote Connect (" + self.connect_address + b")" in self.observed
                or b"Sending connect to " + self.connect_address in self.observed)

    def monitor_client(self):
        try:
            if not self.running_pid:
                hwnd = dota_window.game_window(self.game / "game/bin/win64/dota2.exe")
                self.running_pid = dota_window.process_id(hwnd)
            self.client_started = dota_window.process_started(self.running_pid)
        except (ValueError, OSError):
            pass

    def client_failed(self):
        return any(marker in self.observed for marker in (
            b"NETWORK_DISCONNECT_CONNECT_REQUEST_TIMEDOUT",
            b"NETWORK_DISCONNECT_TIMEDOUT",
            b"NETWORK_DISCONNECT_REJECT_BADPASSWORD",
            b"NETWORK_DISCONNECT_REJECT_CONNECTION_FAILURE",
        ))

    def client_left(self):
        self.read()
        if (b"[Client] Disconnected from server:" in self.observed
                or self.client_started is not None
                and dota_window.process_started(self.running_pid) != self.client_started):
            return True
        del self.observed[:-256]
        return False

    def client_finished(self):
        self.read()
        return b"C:" + POST_GAME in self.observed

    def dashboard_failed(self):
        return any(b"loopback" in line and b"NETWORK_DISCONNECT_REJECT_BADPASSWORD" in line
                   for line in self.observed.splitlines())



