"""Smoke tests for the actual UDP room protocol and the desktop shell."""

import asyncio
import hashlib
import os
import socket
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import replace
import json
from pathlib import Path
import struct
import sys
import time
import tkinter as tk
from threading import Event, Thread
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
import zlib

import dota
import client_update
import player_history
import reconnect
import workshop
from discovery import ListedRoom
import public_server
import relay
from vpk import INLINE_ARCHIVE, VPK

from room import MATCH_ENDED, PEER_TIMEOUT, PROBE_COUNT, Room, decode_packet, link_quality


def wait_for(rooms, condition, timeout):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for peer in rooms:
            peer.tick()
        if condition():
            return
        time.sleep(0.014)
    raise AssertionError([(peer.phase, peer.error, len(peer.members)) for peer in rooms])



def check_steam_identity():
    steam_id = str(76561197960265728 + 112)
    other_id = str(76561197960265728 + 113)
    with TemporaryDirectory(prefix="sapphire-steam-test-") as path:
        steam = Path(path)
        login = steam / "config/loginusers.vdf"
        login.parent.mkdir()
        login.write_text(
            f' "users" {{ "{other_id}" {{ "PersonaName" "另一位玩家" }} '
            f' "{steam_id}" {{ "PersonaName" "真实昵称" }} }}', encoding="utf-8",
        )
        with patch.object(dota, "active_steam_account", return_value="112") as active, \
                patch.object(dota, "steam_path", return_value=steam):
            assert dota.steam_identity() == dota.SteamIdentity("112", steam_id, "真实昵称")
            active.assert_called_once_with(require_running=True)
        with patch.object(dota, "active_steam_account", side_effect=ValueError):
            assert dota.steam_identity() is None


def check_steam_startup():
    from client import App, messagebox

    window = tk.Tk()
    with patch.object(client_update, "channel_url", return_value=""), patch.object(App, "work"):
        app = App(window, automatic=True)
    # Exercise the row at a fixed size even on a small hosted desktop.
    window.maxsize(max(850, window.maxsize()[0]), max(720, window.maxsize()[1]))
    window.geometry("850x720")
    # This test drives Steam and history polling explicitly.
    for callback in window.tk.splitlist(window.tk.call("after", "info")):
        window.after_cancel(callback)
    try:
        with patch.object(dota, "steam_identity", return_value=None), \
                patch.object(dota, "open_steam") as open_steam, \
                patch.object(messagebox, "askyesno", return_value=False) as ask:
            app.poll_steam(1)
            window.update_idletasks()
            ask.assert_called_once()
            open_steam.assert_not_called()
            app.poll_steam(3)
            window.update_idletasks()
            ask.assert_called_once()
            ask.return_value = True
            app.offer_start_steam()
            open_steam.assert_called_once()
        identity = dota.SteamIdentity("112", "76561197960265840", "登录后自动同步")
        with patch.object(dota, "steam_identity", return_value=identity) as active, \
                patch("client.threading") as client_threads, \
                patch.object(app, "history_results") as results:
            app.poll_steam(6)
            assert app.nickname.get() == identity.nickname
            assert identity.steam_id64 in app.steam_status.get()
            assert not app.steam_button.winfo_manager()
            app.show_history()
            assert app.history_window.winfo_exists()
            active.return_value = dota.SteamIdentity("113", "76561197960265841", "另一个账号")
            app.poll_steam(9)
            assert app.history_pending == {"112", "113"}
            assert client_threads.Thread.call_count == 2
            history = player_history.History("网站昵称", 1, "100%", "2.00", "1000",
                                             [("英雄甲", 1, "100%", "2.0")],
                                             [("英雄甲", "胜", "1 / 1 / 1", "20:10", "2026-11-01 22:10")])
            ranks = {"112": player_history.LadderEntry(1029, 14, 819, 893, 1136, 5, 13),
                     "113": player_history.LadderEntry(930, None, 720, 920, 940, 1, 2)}
            results.get_nowait.return_value = (None, ranks, "")
            app.poll_history(9)
            results.get_nowait.return_value = ("112", history, "")
            app.poll_history(10)
            assert app.viewed_account() == "113" and "113" not in app.history_cache
            assert "930 分 · 定级中" in app.history_caption.get()

            app.room = open_test_room("玩家甲", target=1, profile_account="112")
            try:
                app.room.broadcast()
                app.render()
                row = app.room.id
                assert app.table.set(row, "rating") == "1029 分"
                window.update_idletasks()
                # A non-interactive Windows runner can discard synthetic mouse events.
                # Check the binding, hit-test a real cell and exercise the same handler.
                assert app.table.bind("<ButtonRelease-1>")
                x, y, width, height = app.table.bbox(row, "name")
                event = tk.Event()
                event.x, event.y = x + width // 2, y + height // 2
                assert app.table.identify_row(event.y) == row
                assert app.table.identify_region(event.x, event.y) == "cell", (
                    app.table.winfo_geometry(), x, y, width, height)
                app.open_player_row(event)
                assert app.viewed_account() == "112"
                assert app.history_cache["112"][0] is history
            finally:
                app.room.close()
                app.room = None
            app.show_history()
            active.return_value = None
            app.poll_steam(12)
            assert app.viewed_account() is None and app.history_caption.get() == "我的战绩"
    finally:
        window.destroy()


def check_client_update():
    from client import App
    from unittest.mock import Mock

    url = "https://updates.example.com/sapphire/update-manifest.json"
    newer = {"version": "0.10.0", "download_url": "SapphireSetup.exe"}
    update = client_update.parse_manifest(newer, url, "0.9.12")
    assert update == client_update.Update("0.10.0", "https://updates.example.com/sapphire/SapphireSetup.exe")
    assert client_update.parse_manifest(newer, url, "0.10.0") is None
    assert client_update.parse_manifest(newer, url, "0.11.0") is None
    for invalid in ("http://updates.example.com/SapphireSetup.exe", "javascript:alert(1)"):
        try:
            client_update.parse_manifest({**newer, "download_url": invalid}, url)
        except ValueError:
            pass
        else:
            raise AssertionError(invalid)

    window = tk.Tk()
    with patch.object(client_update, "channel_url", return_value=url), \
            patch.object(client_update, "check", return_value=update) as check:
        app = App(window, automatic=True)
        try:
            payload = app.update_results.get(timeout=3)
            check.assert_called_once_with(url)
            app.update_results.put(payload)
            app.poll_update()
            assert app.update_available == update and app.update_window.winfo_exists()
            assert "0.10.0" in app.update_status.get()
            assert not app.update_download.winfo_manager()
            app.update_window.destroy()

            check.side_effect = OSError
            app.check_updates(interactive=True)
            payload = app.update_results.get(timeout=3)
            app.update_results.put(payload)
            app.poll_update()
            assert not app.update_available and "可稍后重试" in app.update_status.get()
            assert not app.update_download.winfo_manager()

            update = client_update.Update("0.10.0", update.download_url, 8, "a" * 64)
            app.update_results.put((update, "发现新版 v0.10.0"))
            app.poll_update()
            app.update_window.destroy()
            app.update_pending = False
            with (TemporaryDirectory() as temp, patch.object(client_update, "download") as download,
                  patch.object(sys, "frozen", True, create=True),
                  patch.object(client_update, "stage_update", return_value=Path(temp)) as stage,
                  patch.object(client_update, "start_install") as install,
                  patch.object(app, "close") as close):
                path = Path(temp) / client_update.PACKAGE_NAME
                download_process = Mock()
                download_process.poll.return_value = None
                install.return_value = download_process
                def finish(_update, _directory, report):
                    report("downloading", 4, 128000)
                    report("verifying", 8, 0)
                    return path
                download.side_effect = finish
                app.show_update()
                assert app.update_download.cget("text") == "更新并重启"
                app.update_download.invoke()
                deadline = time.monotonic() + 3
                while not app.update_install and time.monotonic() < deadline:
                    app.poll_update()
                    time.sleep(0.01)
                binary = Path(sys.executable).resolve()
                stage.assert_called_once_with(update, path, binary)
                install.assert_called_once_with(Path(temp), binary)
                close.assert_not_called()
                (Path(temp) / "ready").touch()
                assert app.poll_update() and (Path(temp) / "commit").is_file()
                close.assert_called_once_with()
        finally:
            for callback in window.tk.splitlist(window.tk.call("after", "info")):
                window.after_cancel(callback)
            window.destroy()


def check_update_transfer():
    import hashlib
    from io import BytesIO
    from unittest.mock import Mock
    from zipfile import ZipFile

    with TemporaryDirectory() as temp:
        folder = Path(temp)
        package = folder / client_update.PACKAGE_NAME
        binary = folder / "Sapphire.exe"
        for entry in ("../Sapphire.exe", "Sapphire.exe"):
            with ZipFile(package, "w") as archive:
                archive.writestr(entry, b"MZexample")
            metadata = client_update.Update("0.10.0", "https://example.com/update.zip",
                                            package.stat().st_size, client_update._digest(package))
            if entry == "Sapphire.exe":
                staged = client_update.stage_update(metadata, package, binary)
                assert (staged / "pending.exe").read_bytes() == b"MZexample"
            else:
                try:
                    client_update.stage_update(metadata, package, binary)
                except OSError:
                    assert not list(folder.glob(".sapphire-update-*"))
                else:
                    raise AssertionError("Unexpected ZIP path was accepted")

    class Response(BytesIO):
        def __init__(self, data, status=200, headers=None):
            super().__init__(data)
            self.status = status
            self.headers = headers or {}

    data = b"0123456789"
    digest = hashlib.sha256(data).hexdigest()
    origin = "https://origin.example.com/update.zip"
    mirror = "https://mirror.example.com/update.zip"
    manifest = {"version": "1.0.0", "download_url": origin, "mirrors": [mirror],
                "size": len(data), "sha256": digest}
    update = client_update.parse_manifest(manifest, origin)
    assert update.mirrors == (mirror,)
    channel = "https://github.com/example/project/releases/latest/download/update-manifest.json"
    with patch.object(client_update, "build_opener") as opener:
        call = opener.return_value.open
        call.return_value = Response(json.dumps(manifest).encode())
        assert client_update.check(channel) == update
        assert call.call_args.args[0].full_url.startswith(channel + "?sapphire_check=")
    report = Mock()
    with TemporaryDirectory() as temp, patch.object(client_update, "build_opener") as opener:
        fetch = opener.return_value.open
        fetch.side_effect = [Response(data[:5]), OSError("unavailable"),
                             Response(data[5:], 206, {"Content-Range": "bytes 5-9/10"})]
        saved = client_update.download(update, Path(temp), report)
        assert saved.read_bytes() == data
        requests = [call.args[0] for call in fetch.call_args_list]
        assert [request.full_url for request in requests] == [mirror, mirror, origin]
        assert requests[2].get_header("Range") == "bytes=5-"
        assert client_update.download(update, Path(temp), report) == saved and fetch.call_count == 3

    with TemporaryDirectory() as temp, patch.object(client_update, "build_opener") as opener:
        opener.return_value.open.side_effect = lambda *_args, **_kwargs: Response(b"z" * len(data))
        try:
            client_update.download(update, Path(temp), report)
        except OSError:
            assert not (Path(temp) / update.version / client_update.PACKAGE_NAME).exists()
        else:
            raise AssertionError("An invalid SHA-256 was accepted.")


def check_compact_room():
    from client import App
    from tkinter import messagebox

    window = tk.Tk()
    original_scaling = window.tk.call("tk", "scaling")
    window.tk.call("tk", "scaling", 2.0)
    with patch.object(client_update, "channel_url", return_value=""), patch.object(App, "work"):
        app = App(window, automatic=True)
    for callback in window.tk.splitlist(window.tk.call("after", "info")):
        window.after_cancel(callback)
    owner = open_test_room("房主", target=2)
    try:
        window.geometry("680x520")
        app.steam = dota.SteamIdentity("112", "76561197960265840", "队员")
        app.busy = False
        with patch.object(app, "_save"):
            app.join(owner.code)
            complete, result, error = app.results.get(timeout=3)
            assert error is None, error
            app.busy = False
            complete(result)
        guest = app.room
        assert guest is not None
        app.render()
        assert "正在连接" in app.details.get()
        wait_for([owner, guest], lambda: guest.phase == "lobby", 3)
        app.render()
        window.update()
        assert "已加入房间" in app.details.get()
        assert len(app.table.get_children()) == 2 and not app.ready_button.instate(["disabled"])
        bottom = app.ready_button.winfo_rooty() + app.ready_button.winfo_height()
        assert app.ready_button.winfo_viewable() and bottom <= window.winfo_rooty() + window.winfo_height()
        window.geometry("760x720")
        window.update()
        assert app.table.winfo_viewable() and bottom <= app.table.winfo_rooty()
        app.details.set("正在检查地图版本。")
        app.render()
        assert app.details.get() == "正在检查地图版本。"
        assert app.copy_join_button.instate(["disabled"])
        assert app.copy_join_button.grid_info()["row"] == app.copy_button.grid_info()["row"] + 1
        guest.phase, guest.host, guest.round = "ready", owner.id, "abcd1234abcd1234"
        app.render()
        command = app.join_command_text.get()
        assert command == f'sv_password ""; password {guest.game_password}; connect {guest.connect_game()}'
        with patch.object(app, "_copy") as copy:
            app.copy_join_button.invoke()
            app.copy_join_button.invoke()
            assert [call.args for call in copy.call_args_list] == [(command,), (command,)]
        app.refresh_join_proxy = True
        app.render()
        assert app.join_command_text.get() != command
        guest.phase, guest.error = "failed", "等待主机启动超时。"
        app.render()
        assert app.join_command_text.get() == guest.error
        assert app.copy_join_button.instate(["disabled"])
        guest.phase, guest.host = "starting", guest.id
        with (patch.object(messagebox, "askyesno") as confirm,
              patch.object(app, "start_game") as start_game):
            app.retry()
            start_game.assert_called_once_with(guest)
            guest.phase, guest.host = "ready", owner.id
            app.retry()
            assert start_game.call_count == 2
            confirm.assert_not_called()
        guest.host = owner.id
        guest.host_recovery = False
        guest.end_match("finished")
        with patch.object(app, "poll_steam"), patch.object(app, "poll_room_list"):
            app.tick()
        assert app.room is None and not app.code.get() and app.details.get() == MATCH_ENDED["finished"]
        assert not app.create_button.instate(["disabled"])
        wait_for([owner], lambda: len(owner.members) == 1 and owner.code in
                 [room["code"] for room in relay.directory(relay.configured_endpoint())], 3)
        with patch.object(app, "_save"):
            app.join(owner.code)
            complete, result, error = app.results.get(timeout=3)
            assert error is None, error
            app.busy = False
            complete(result)
        guest = app.room
        wait_for([owner, guest], lambda: guest.phase == "lobby", 3)
        owner.close()
        with (patch.object(app, "poll_steam"), patch.object(app, "poll_room_list"),
              patch.object(messagebox, "showwarning") as warning):
            wait_for([guest], lambda: guest.phase == "disconnected", 3)
            app.tick()
            assert app.room is None and not app.code.get() and app.table_mode == "rooms"
            assert not app.create_button.instate(["disabled"])
            warning.assert_not_called()
            window.update_idletasks()
            app.tick()
            window.update_idletasks()
            warning.assert_called_once_with("房间已断开", "创建者已关闭房间。\n已返回大厅。", parent=window)
        for callback in window.tk.splitlist(window.tk.call("after", "info")):
            window.after_cancel(callback)
    finally:
        if app.room:
            app.room.close()
        owner.close()
        window.tk.call("tk", "scaling", original_scaling)
        window.destroy()


def check_workshop_states():
    with TemporaryDirectory(prefix="sapphire-workshop-test-") as temp:
        root = Path(temp)
        game = root / "steamapps/common/dota 2 beta"
        executable = game / "game/bin/win64/dota2.exe"
        executable.parent.mkdir(parents=True)
        executable.touch()
        steam_workshop = root / "steamapps/workshop"
        package = workshop.package_path(steam_workshop)
        managed = root / "platform"
        online = workshop.Revision(100, 1000, "1234")
        with patch.object(workshop, "library_workshops", return_value=[steam_workshop]), \
                patch.object(workshop, "package_is_complete", return_value=True):
            def check():
                return workshop.map_status(game, online, managed)

            def installed(revision):
                (steam_workshop / "appworkshop_570.acf").write_text(
                    '"AppWorkshop" { "WorkshopItemsInstalled" { "'
                    + workshop.WORKSHOP + '" { "timeupdated" "' + str(revision.updated)
                    + '" "size" "' + str(revision.size) + '" "manifest" "'
                    + revision.manifest + '" } } }', encoding="utf-8",
                )

            assert check().state == "missing"
            package.parent.mkdir(parents=True)
            package.write_bytes(b"fixture")
            assert check().state == "unknown"
            installed(workshop.Revision(99, 900, "1111"))
            assert check().state == "outdated"
            with patch.object(workshop, "latest_revision", side_effect=OSError):
                assert workshop.map_status(game, managed=managed).state == "unknown"
            with patch.object(workshop, "package_is_complete", return_value=False):
                assert check().state == "damaged"
            installed(online)
            assert check().source == package
            endpoint = relay.configured_endpoint()
            with patch.object(workshop, "latest_revision", side_effect=TimeoutError), \
                    patch.object(public_server, "latest_revision", return_value=online) as lookup:
                assert workshop.map_status(game, managed=managed, relay_endpoint=endpoint).state == "ready"
                installed(workshop.Revision(99, 900, "1111"))
                assert workshop.map_status(game, managed=managed, relay_endpoint=endpoint).state == "outdated"
                lookup.assert_called_once()
            with patch.object(workshop, "latest_revision", side_effect=TimeoutError), \
                    patch.object(relay, "connect", side_effect=ValueError):
                assert workshop.map_status(game, managed=managed, relay_endpoint=endpoint).state == "unknown"
            installed(workshop.Revision(99, 900, "1111"))
            cached = managed / "map" / (workshop.WORKSHOP + ".vpk")
            cached.parent.mkdir(parents=True)
            cached.write_bytes(b"download")
            stat = cached.stat()
            (managed / "verified.json").write_text(json.dumps({
                "revision": online.__dict__, "vpk_size": stat.st_size,
                "vpk_mtime_ns": stat.st_mtime_ns,
            }), encoding="utf-8")
            assert check().source == cached
            cached.write_bytes(b"incomplete")
            assert check().state == "outdated"



def open_test_room(name, target=None, code=None, profile_account=""):
    request = ({"op": "create", "name": name, "target": target} if target is not None
               else {"op": "join", "code": code})
    transport = relay.RelaySocket(relay.configured_endpoint(), request)
    return Room(name, transport, target=target, profile_account=profile_account)


def check_room_discovery():
    endpoint = relay.configured_endpoint()
    owner = open_test_room("联机房主", target=2)
    guest = None
    try:
        def listing():
            return next((ListedRoom(**item) for item in relay.directory(endpoint)
                         if item["id"] == owner.sock.id), None)

        wait_for([owner], lambda: listing() and listing().joinable, 3)
        owner.set_ready("a" * 64, "100")
        wait_for([owner], lambda: listing().status == "准备中", 3)
        guest = open_test_room("队员", code=listing().code)
        wait_for([owner, guest], lambda: len(guest.members) == 2 and not listing().joinable, 3)
        owner.phase = "ready"
        owner.match_state = "playing"
        wait_for([owner, guest], lambda: guest.phase == "ready" and listing().status == "游戏进行中", 7)

        # The guest talks to a local UDP socket. A separate UDP socket reaches the local host.
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as game_host, \
                socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as game_guest:
            game_host.bind(("127.0.0.1", 0))
            game_host.settimeout(3)
            game_guest.settimeout(3)
            if owner.sock.uses_udp:
                wait_for([owner, guest], lambda: owner.sock.udp_registered and guest.sock.udp_registered, 3)
            owner.sock.serve_game(game_host.getsockname()[1])
            port = int(guest.sock.open_game(owner.sock.id).rpartition(":")[2])
            if owner.sock.uses_udp:
                guest.sock.send({"op": "game", "to": owner.sock.id, "data": relay.payload(b"wrong path")})
                unrelated = open_test_room("另外一房", target=1)
                try:
                    wait_for([owner, guest, unrelated], lambda: unrelated.sock.udp_registered, 3)
                    unrelated.sock._send_game(owner.sock.id, b"wrong room")
                    game_host.settimeout(0.35)
                    try:
                        game_host.recv(128)
                    except TimeoutError:
                        pass
                    else:
                        raise AssertionError("Delivered game traffic from WSS or an unrelated room")
                    finally:
                        game_host.settimeout(3)
                finally:
                    unrelated.close()
            game_guest.sendto(b"game request", ("127.0.0.1", port))
            request, origin = game_host.recvfrom(128)
            assert request == b"game request"
            game_host.sendto(b"game response", origin)
            assert game_guest.recv(128) == b"game response"
            maximum = bytes(range(256)) * (relay.BUFFER // 256)
            game_guest.sendto(maximum, ("127.0.0.1", port))
            request, origin = game_host.recvfrom(relay.BUFFER)
            assert request == maximum
            game_host.sendto(request, origin)
            assert game_guest.recv(relay.BUFFER) == maximum

            from types import SimpleNamespace
            from client import App

            guest.host, guest.round, guest.local_account = owner.id, "1" * 16, "112"
            copied, watching, messages = [], [], []
            app = SimpleNamespace(room=guest, checked_game=Path("."), launch=None, busy=False,
                                  joined_round="", _copy=copied.append,
                                  details=SimpleNamespace(set=messages.append),
                                  refresh_join_proxy=True, join_command_text=Mock(),
                                  copy_join_button=Mock(),
                                  watch_join=lambda *args, **kwargs: watching.append((args, kwargs)))
            app.render_join_command = lambda: App.render_join_command(app)
            command = app.render_join_command()
            with (patch.object(dota, "dota_running", return_value=True),
                  patch.object(dota, "active_steam_account", return_value="112"),
                  patch.object(dota.dota_window, "game_window", return_value=40),
                  patch.object(dota.dota_window, "process_id", return_value=50),
                  patch.object(dota.dota_window, "process_started", return_value=None)):
                App.copy_join_command(app)
            assert copied == [command] and "已复制" in messages[-1]
            address = command.rpartition(" ")[2]
            assert command == f'sv_password ""; password {guest.game_password}; connect {address}'
            new_port = int(address.rpartition(":")[2])
            assert new_port != port
            assert watching[0][1] == {"room": guest, "manual": True}
            assert watching[0][0][0].connect_address == address.encode("ascii")
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as new_source:
                new_source.settimeout(3)
                new_source.sendto(b"manual request", ("127.0.0.1", new_port))
                request, origin = game_host.recvfrom(128)
                assert request == b"manual request"
                game_host.sendto(b"manual response", origin)
                assert new_source.recv(128) == b"manual response"
        owner.close()
        wait_for([], lambda: listing() is None, 3)
    finally:
        if guest:
            guest.close()
        owner.close()


def check_game_dispatch():
    with TemporaryDirectory(prefix="sapphire-dispatch-test-") as temp:
        game = Path(temp)
        roster = dota.write_waiting_roster(game, "1" * 16, [("10", "甲\"乙"), ("20", "丙")])
        written = roster.read_text(encoding="utf-8")
        assert '\"account\" \"10\"' in written and "甲＂乙" in written
        args = dota.connect_args("127.0.0.1:27015", "a" * 32)
        with patch.object(dota, "dota_running", return_value=False), \
                patch.object(dota, "start_dota") as launch:
            result = dota.dispatch_game(game, args, False, Event())
            launch.assert_called_once_with(args)
            assert result.running_pid is None

        with patch.object(dota, "dota_running", return_value=True), \
                patch.object(dota, "start_dota") as launch, \
                patch.object(dota.dota_window, "game_window", return_value=40), \
                patch.object(dota.dota_window, "process_id", return_value=50), \
                patch.object(dota.dota_window, "process_started", return_value=time.time()), \
                patch.object(dota.dota_window, "owns_game_port", return_value=False), \
                patch.object(dota, "console_key", return_value=0x76), \
                patch.object(dota.dota_window, "send_command", return_value=50) as in_place:
            cancel = Event()
            result = dota.dispatch_game(game, args, False, cancel)
            launch.assert_not_called()
            in_place.assert_called_once_with(game, 'hideconsole; sv_password ""; password ' + "a" * 32 +
                                              "; connect 127.0.0.1:27015", cancel, console_key=0x76, expected_pid=50)
            assert result.running_pid == 50
            try:
                dota.dispatch_game(game, dota.host_args(2, "a" * 32), True, cancel)
            except ValueError as error:
                assert "认证日志" in str(error)
            else:
                raise AssertionError("Hosting without an observable authentication log was accepted.")

        with (patch.object(dota, "dota_running", return_value=True),
              patch.object(dota.dota_window, "game_window", return_value=40),
              patch.object(dota.dota_window, "process_id", return_value=50),
              patch.object(dota.dota_window, "process_started", return_value=time.time()),
              patch.object(dota.dota_window, "owns_game_port", return_value=False),
              patch.object(dota, "console_key", return_value=0x76),
              patch.object(dota.dota_window, "send_command", return_value=50) as send):
            with patch.object(dota.GameLog, "current_game_in_progress", return_value=True):
                try:
                    dota.dispatch_game(game, args, False, Event())
                except ValueError as error:
                    assert "其他对局" in str(error)
                else:
                    raise AssertionError("Join was sent while another match was active.")
            send.assert_not_called()

        console_log = game / "game/dota/console.log"
        console_log.write_bytes(b"")
        host_args = dota.host_args(2, "a" * 32)
        with (patch.object(dota, "dota_running", return_value=True),
              patch.object(dota.dota_window, "game_window", return_value=40),
              patch.object(dota.dota_window, "process_id", return_value=50),
              patch.object(dota.dota_window, "process_started", return_value=console_log.stat().st_mtime - 1),
              patch.object(dota.dota_window, "owns_game_port", return_value=False) as owns_port,
              patch.object(dota, "console_key", return_value=0x76),
              patch.object(dota.dota_window, "send_command", return_value=50) as send):
            result = dota.dispatch_game(game, host_args, True, Event())
            assert result.running_pid == 50 and not result.host_ready()
            assert send.call_args.args[1].endswith(f"dota_launch_custom_game {dota.ADDON} {dota.MAP}")
            owns_port.return_value = True
            try:
                dota.dispatch_game(game, host_args, True, Event())
            except ValueError as error:
                assert "本地游戏" in str(error)
            else:
                raise AssertionError("Hosting overwrote a running listen server.")
            send.assert_called_once()

        cfg = game / "game/dota/cfg"
        cfg.mkdir(parents=True)
        (cfg / "user_keys_112_slot0.vcfg").write_text('"config"\n{\n"bindings"\n{\n"F7" "toggleconsole"\n}\n}')
        keys = game / "userdata/112/570/local/cfg/user_keys_0_slot0.vcfg"
        keys.parent.mkdir(parents=True)
        shared = cfg / "user_keys_0_slot0.vcfg"
        for path, rows, modified in (
            (keys, r'"\" "<unbound>"' + '\n"F8" "toggleconsole"', 200),
            (cfg / "user_keys_112_slot0.vcfg", '"F7" "toggleconsole"', 100),
            (shared, '"F9" "toggleconsole"', 300),
        ):
            path.write_text('"config"\n{\n"bindings"\n{\n' + rows + '\n}\n}', encoding="utf-8")
            os.utime(path, (modified, modified))
        with patch.object(dota, "steam_path", return_value=game):
            assert dota.console_binding(game, "112") == "F8"
            assert dota.console_binding(game, "113") == "F9"
            keys.write_text('"config"\n{\n"bindings"\n{\n"\\" "<unbound>"\n}\n}', encoding="utf-8")
            assert dota.console_binding(game, "112") is None
            keys.unlink()
        shared.unlink()
        log = dota.GameLog(game)
        log.live_log_expected = False
        dump = cfg.parent / "condump000.txt"
        commands = []

        def console(_game, command, _cancel, *, console_key, preflight):
            assert console_key == 0x76

            def submit(value):
                commands.append(value)
                marker = value.split()[1].rstrip(";")
                dump.write_text(marker, encoding="ascii")

            preflight(submit)
            assert not dump.exists()
            commands.append(command)
            return 50

        with (patch.object(dota, "active_steam_account", return_value="112"),
              patch.object(dota, "steam_path", return_value=game),
              patch.object(dota.dota_window, "send_command", side_effect=console)):
            assert dota.send_console(game, "hideconsole; connect 127.0.0.1:27015", Event(), log) == 50
        assert commands[0].endswith("; condump") and commands[1].endswith("connect 127.0.0.1:27015")


def check_match_lifecycle():
    for host_index, action in ((0, "finish"), (0, "close"), (0, "timeout"), (1, "finish"),
                               (1, "close"), (1, "timeout"), (1, "creator-left")):
        owner = open_test_room("房主", target=3)
        peers = [owner, open_test_room("玩家一", code=owner.code),
                 open_test_room("玩家二", code=owner.code)]
        host = peers[host_index]
        for peer in peers:
            peer.host_recovery = False
        status = "waiting"
        closed = set()
        try:
            wait_for(peers, lambda: all(len(peer.members) == 3 for peer in peers), 3)
            for index, peer in enumerate(peers):
                peer.set_ready("a" * 64, str(100 + index))
            wait_for(peers, lambda: owner.can_start, 3)
            assert owner.start()
            # Seed the already-committed start state, including rooms created by older clients.
            owner.phase, owner.host = "starting", host.id
            owner.broadcast()
            wait_for(peers, lambda: all(peer.phase == "starting" for peer in peers), 3)
            host.finish_host(True, is_active=lambda: True, status=lambda: status)
            wait_for(peers, lambda: all(peer.phase == "ready" and peer.match_state == "waiting" for peer in peers), 3)
            status = "playing"
            wait_for(peers, lambda: all(peer.match_state == "playing" for peer in peers), 3)

            if action == "close":
                host.close()
                closed.add(host)
            elif action == "timeout":
                host.sock._shutdown()
                closed.add(host)
                if host is not owner:
                    owner.members[host.id]["seen"] -= PEER_TIMEOUT + 1
                for peer in peers[1:]:
                    if peer is not host:
                        peer.match_heartbeat -= PEER_TIMEOUT + 1
            else:
                if action == "creator-left":
                    owner.close()
                    closed.add(owner)
                    wait_for([host, peers[2]], lambda: all(peer.phase == "disconnected" for peer in peers[1:]), 3)
                    assert all(peer.match_state == "playing" for peer in peers[1:])
                status = "finished"
            active = [peer for peer in peers if peer not in closed]
            expected = "abandoned" if action in ("close", "timeout") else "finished"
            wait_for(active, lambda: all(peer.match_state == expected for peer in active), 3)
            assert all(not peer.local_ready and not peer.local_account and not peer.hosted_round for peer in active)
        finally:
            for peer in peers:
                if peer not in closed:
                    peer.close()


def check_game_auth_and_reconnect():
    with TemporaryDirectory(prefix="sapphire-reconnect-test-") as temp:
        path = Path(temp)
        log = dota.GameLog(path)
        log.path.parent.mkdir(parents=True)
        load = b"\n".join((dota.SOCKET_OPEN, dota.GAME_SPAWN, dota.PATCH_ACTIVE, dota.SETUP)) + b"\n"
        log.path.write_bytes(load + b"AuthStatus (steamid:76561197960265840): OK (OK)\n")
        assert log.host_map_loaded() is False and not log.host_ready()
        assert log.host_map_loaded()
        with log.path.open("ab") as stream:
            stream.write(b"Gameserver logged on to Steam, assigned identity steamid:900123\n"
                         b"AuthStatus (steamid:900123): Attempting (Requesting cert)\n")
        assert not log.host_ready()
        with log.path.open("ab") as stream:
            stream.write(b"AuthStatus (steamid:900123): OK (OK)\n")
        assert log.host_ready()

        with patch.object(dota.dota_window, "process_started", return_value=10), \
                patch.object(dota.dota_window, "owns_game_port", return_value=True):
            log.running_pid = 50
            log.monitor_host()
            assert log.host_status() == "waiting" and log.host_active()
            with log.path.open("ab") as stream:
                stream.write(b"S:Gamerules: entering state 'DOTA_GAMERULES_STATE_HERO_SELECTION'\n")
            assert log.host_status() == "playing"
            with log.path.open("ab") as stream:
                stream.write(b"S:" + dota.POST_GAME + b"\n[Server] SV:  Server shutting down:\n")
            assert log.host_status() == "finished" and not log.host_active()

        client_log = dota.GameLog(path)
        client_log.connect_address = b"127.0.0.1:27015"
        with log.path.open("ab") as stream:
            stream.write(b'Map: "1_thdots_map"\n'
                         b"C:Gamerules: entering state 'DOTA_GAMERULES_STATE_GAME_IN_PROGRESS'\n")
        assert not client_log.client_joined()
        client_log.observed.clear()
        with log.path.open("ab") as stream:
            stream.write(b"CHostStateMgr::QueueNewRequest( Remote Connect (127.0.0.1:27015), 2 )\n"
                         b'Map: "1_thdots_map"\n'
                         b"C:Gamerules: entering state 'DOTA_GAMERULES_STATE_GAME_IN_PROGRESS'\n")
        assert client_log.client_joined()
        client_log.observed.clear()
        with log.path.open("ab") as stream:
            stream.write(b"[Client] Disconnected from server: NETWORK_DISCONNECT_TIMEDOUT\n")
        client_log.read()
        assert client_log.client_failed() and not client_log.dashboard_failed()
        with log.path.open("ab") as stream:
            stream.write(b"[Client] Disconnected from server: NETWORK_DISCONNECT_REJECT_BADPASSWORD (loopback:1)\n")
        assert client_log.client_left() and client_log.client_failed() and client_log.dashboard_failed()
        with patch.object(dota.dota_window, "game_window", return_value=40), \
                patch.object(dota.dota_window, "process_id", return_value=50), \
                patch.object(dota.dota_window, "process_started", return_value=1), \
                patch.object(dota, "send_console") as run:
            cancel = Event()
            dota.clear_connect_password(path, client_log, cancel)
            run.assert_called_once_with(path, 'hideconsole; password ""; sv_password ""; disconnect', cancel, client_log)

        host = open_test_room("房主", target=2)
        guest = open_test_room("Dota 队员", code=host.code)
        host.host_recovery = guest.host_recovery = False
        finished = Event()
        try:
            wait_for([host, guest], lambda: guest.phase == "lobby", 3)
            guest.set_ready("a" * 64, "100")
            host.set_ready("a" * 64, "101")
            wait_for([host, guest], lambda: host.can_start, 3)
            assert host.start()
            wait_for([host, guest], lambda: host.phase == guest.phase == "starting", 10)
            assert host.host == guest.host == host.id
            host.finish_host(True, is_active=lambda: not finished.is_set(), status=lambda: "waiting",
                             players=lambda: {"100", "101"})
            wait_for([host, guest], lambda: host.phase == guest.phase == "ready", 2)
            wait_for([host, guest], lambda: guest.connected_accounts == {"100", "101"}, 2)
            ticket = reconnect.Ticket.from_room(guest)
            assert ticket is not None
            expected = guest.game_password
            reconnect.save(path, ticket)
            saved = reconnect.load(path, "100")
            assert saved == ticket and reconnect.load(path, "101") is None
            from client import App
            from types import SimpleNamespace

            view = App.__new__(App)
            view.room = guest
            view.steam = SimpleNamespace(account_id="100")
            view.joined_log = None
            view.reconnect_ticket = saved
            assert view.available_reconnect() is None
            assert view.join_retry_label(saved) == "重试进入 Dota 2"
            view.reconnect_ticket = replace(saved, joined=True)
            assert view.available_reconnect() == view.reconnect_ticket
            assert view.join_retry_label(view.reconnect_ticket) == "重连本局"
            view.joined_log = client_log
            assert view.available_reconnect() is None
            view.joined_log = None
            view.room = None
            assert view.join_retry_label(view.available_reconnect()) == "重连上一局"
            view.reconnect_ticket = saved
            assert view.join_retry_label(view.available_reconnect()) == "继续进入对局"
            guest.close()
            wait_for([host], lambda: guest.id not in host.members, 2)
            with ThreadPoolExecutor(max_workers=1) as pool:
                request = pool.submit(reconnect.confirm_public, relay.configured_endpoint(), saved, Event(), 2)
                wait_for([host], request.done, 8)
                link, address, password = request.result()
                try:
                    assert address.startswith("127.0.0.1:") and password == expected
                    assert link.uses_udp == host.sock.uses_udp
                    if link.uses_udp:
                        assert link.udp_registered
                finally:
                    link.close()
                invalid = pool.submit(reconnect.confirm_public, relay.configured_endpoint(), replace(saved, round_id="0" * 16), Event(), 0.5)
                wait_for([host], invalid.done, 8)
                assert isinstance(invalid.exception(), ValueError)
                finished.set()
                ended = pool.submit(reconnect.confirm_public, relay.configured_endpoint(), saved, Event(), 0.5)
                wait_for([host], ended.done, 8)
                assert isinstance(ended.exception(), ValueError)
        finally:
            guest.close()
            host.close()


def check_host_recovery():
    endpoint = relay.configured_endpoint()
    assert public_server.HOST_RECONNECT_SECONDS == 300
    for host_index in (0, 1):
        peers = [open_test_room("创建者", target=3)]
        owner = peers[0]
        peers.extend(open_test_room(f"队友 {index}", code=owner.code) for index in (1, 2))
        host, survivor = peers[host_index], peers[2]
        resumed = None
        try:
            wait_for(peers, lambda: all(len(peer.members) == 3 for peer in peers), 3)
            for index, peer in enumerate(peers):
                peer.set_ready("a" * 64, str(100 + index))
            wait_for(peers, lambda: owner.can_start, 3)
            assert owner.start()
            owner.phase, owner.host = "starting", host.id
            owner.broadcast()
            wait_for(peers, lambda: all(peer.host == host.id for peer in peers), 3)
            with TemporaryDirectory() as temp, socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as engine, \
                    patch.object(dota, "active_steam_account", return_value=host.local_account), \
                    patch.object(dota.dota_window, "process_started", return_value=10), \
                    patch.object(dota.dota_window, "owns_game_port", return_value=True):
                engine.bind(("127.0.0.1", 0))
                engine.settimeout(2)
                log = dota.GameLog(Path(temp))
                log.path.parent.mkdir(parents=True)
                log.path.write_bytes(b"Original Dota host startup\n")
                log.read()
                log.running_pid = 50
                log.monitor_host()
                host.finish_host(True, is_active=log.host_active, status=log.host_status)
                wait_for(peers, lambda: all(peer.phase == "ready" for peer in peers), 3)
                ticket = reconnect.HostTicket.from_room(host, log)
                reconnect.save(Path(temp), ticket)
                assert reconnect.load_host(Path(temp), ticket.account) == ticket
                if not host_index:
                    host.close()
                else:
                    host.sock._shutdown()
                active = [peer for peer in peers if peer is not host]
                wait_for(active, lambda: all(peer.recovering_until for peer in active), 4)
                assert all(len(peer.members) == 3 and peer.code == host.code for peer in active)
                listing = next(ListedRoom(**entry) for entry in relay.directory(endpoint)
                               if entry["id"] == owner.sock.id)
                assert listing.status == "等待主机重连" and not listing.joinable
                try:
                    reconnect.restore_host(endpoint, replace(ticket, token="0" * 64), host.name)
                except ValueError:
                    pass
                else:
                    raise AssertionError("Accepted an invalid host token")
                with patch.object(dota, "GAME_PORT", engine.getsockname()[1]):
                    resumed, _ = reconnect.restore_host(endpoint, ticket, host.name)
                active.append(resumed)
                assert resumed.id == host.id and resumed.sock.id == host.sock.id
                wait_for(active, lambda: not survivor.recovering_until and resumed.sock.udp_registered, 4)
                with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as player:
                    player.settimeout(2)
                    port = int(survivor.connect_game().rpartition(":")[2])
                    player.sendto(b"after host reconnect", ("127.0.0.1", port))
                    data, source = engine.recvfrom(128)
                    assert data == b"after host reconnect"
                    engine.sendto(data, source)
                    assert player.recv(128) == data
                if not host_index:
                    with patch.object(public_server, "HOST_RECONNECT_SECONDS", 0.5):
                        resumed.close()
                        active.remove(resumed)
                        wait_for(active, lambda: all(peer.phase == "lobby" for peer in active), 4)
                    assert peers[1].owner and survivor.server[1] == peers[1].sock.id
                else:
                    with log.path.open("ab") as stream:
                        stream.write(b"[Server] SV:  Server shutting down:\n")
                    wait_for(active, lambda: all(peer.phase == "lobby" for peer in active), 4)
                    assert owner.owner
                assert survivor.code == ticket.code and not survivor.local_ready
        finally:
            for peer in peers:
                peer.close()
            if resumed:
                resumed.close()


def run():
    startup = Future()
    stopped = Event()

    async def service():
        implementation = public_server.RelayServer()
        legacy = public_server.RelayServer()
        udp = await public_server.listen_udp(implementation, "127.0.0.1", 0)
        implementation.udp_endpoint = udp.get_extra_info("sockname")
        try:
            async with (public_server.listen(implementation, "127.0.0.1", 0) as server,
                        public_server.listen(legacy, "127.0.0.1", 0) as fallback):
                startup.set_result(tuple(f"ws://127.0.0.1:{item.sockets[0].getsockname()[1]}/relay"
                                         for item in (server, fallback)))
                while not stopped.is_set():
                    await asyncio.sleep(0.05)
        finally:
            udp.close()

    thread = Thread(target=lambda: asyncio.run(service()), daemon=True)
    thread.start()
    try:
        endpoint, fallback = startup.result(timeout=3)
        with patch.dict(os.environ, SAPPHIRE_PUBLIC_RELAY=fallback):
            check_room_discovery()
        with patch.dict(os.environ, SAPPHIRE_PUBLIC_RELAY=endpoint):
            run_checks()
    finally:
        stopped.set()
        thread.join(timeout=3)


def check_split_workshop_vpk():
    with TemporaryDirectory(prefix="sapphire-vpk-test-") as temp:
        folder = Path(temp)
        source = folder / "workshop.vpk"
        part = folder / "workshop_000.vpk"
        info, map_data, guide = b"map info", b"map data", b"item build"
        def entry(data, offset):
            return struct.pack("<IHHIIH", zlib.crc32(data), 0, 0, offset, len(data), 0xFFFF)

        guide_name = bytes.fromhex("b8 a8 d6 fa")
        tree = (b"txt\0 \0addoninfo\0" + entry(info, 0) + b"\0itembuilds\0"
                + guide_name + b"\0" + entry(guide, len(info) + len(map_data)) + b"\0\0"
                + b"vpk\0maps\0" + dota.MAP.encode() + b"\0" + entry(map_data, len(info)) + b"\0\0\0")
        source.write_bytes(struct.pack("<III", 0x55AA1234, 1, len(tree)) + tree)
        assert not workshop.package_is_complete(source)
        part.write_bytes(info + map_data + guide)
        assert workshop.package_is_complete(source)
        output = folder / "pak01_dir.vpk"
        VPK(source).patch({"addoninfo.txt": b"patched info"}, output)
        package = VPK(output)
        assert package.archives["addoninfo.txt"] == INLINE_ARCHIVE
        assert package.archives[f"maps/{dota.MAP}.vpk"] == 0
        assert (folder / "pak01_000.vpk").read_bytes() == part.read_bytes()
        assert package.read(f"maps/{dota.MAP}.vpk") == map_data
        assert package.read("itembuilds/" + guide_name.decode("utf-8", "surrogateescape") + ".txt") == guide


def check_workshop_waiting_ui():
    with TemporaryDirectory(prefix="sapphire-ui-test-") as temp:
        folder = Path(temp)
        empty = folder / "empty.vpk"
        empty.write_bytes(struct.pack("<III", 0x55AA1234, 1, 1) + b"\0")
        assets = {path: path.encode() for path in dota.WAITING_ASSETS}
        source = folder / "map.vpk"
        VPK(empty).patch({
            **assets,
            "addoninfo.txt": b'"1_thdots_map" { "MaxPlayers" "1" }',
            f"maps/{dota.MAP}.vpk": b"map",
            "scripts/vscripts/addon_game_mode.lua": b"function Activate()\nTableManager:Init()\nend",
        }, source)
        ui = VPK(source)
        assert dota.waiting_ui_hashes(ui) == [hashlib.sha256(data).digest() for data in assets.values()]
        executable = folder / "game/bin/win64/dota2.exe"
        executable.parent.mkdir(parents=True)
        executable.touch()
        native = folder / "game/dota/pak01_dir.vpk"
        native.parent.mkdir()
        VPK(empty).patch({"scripts/npc/npc_ability_ids.txt": b"ids"}, native)
        fingerprint = dota.prepare_game(folder, source)
        assert dota.prepare_game(folder, source) == fingerprint
        prepared = VPK(folder / "game/dota_addons" / dota.ADDON / "pak01_dir.vpk")
        assert all(prepared.read(path) == content for path, content in assets.items())
        for index, path in enumerate(assets):
            missing = folder / f"missing-{index}.vpk"
            VPK(empty).patch({key: value for key, value in assets.items() if key != path}, missing)
            try:
                dota.waiting_ui_hashes(VPK(missing))
            except ValueError as error:
                assert Path(path).name in str(error)
            else:
                raise AssertionError(f"Missing waiting UI accepted: {path}")


def run_checks():
    check_workshop_states()
    check_split_workshop_vpk()
    check_workshop_waiting_ui()
    check_steam_identity()
    check_steam_startup()
    check_client_update()
    check_update_transfer()
    check_compact_room()
    check_game_dispatch()
    check_game_auth_and_reconnect()
    check_match_lifecycle()
    check_host_recovery()
    check_room_discovery()
    if getattr(sys, "frozen", False):
        assert workshop.downloader_path().name == "DepotDownloader.exe"
    quality = link_quality({index: 10.0 for index in range(PROBE_COUNT)})
    assert quality == {"loss": 0, "rtt": 10.0, "jitter": 0}
    assert link_quality({index: 10.0 for index in range(8)}) is None

    owner = open_test_room("甲", target=3)
    rooms = [owner]
    try:
        assert owner.code.startswith("THDP-")
        rooms.append(open_test_room("乙", code=owner.code, profile_account="101"))
        rooms.append(open_test_room("丙", code=owner.code))
        wait_for(rooms, lambda: all(len(peer.members) == 3 and
                                   peer.members[rooms[1].id].get("profile") == "101" for peer in rooms), 3)
        assert all(not peer.members[rooms[1].id]["ready"] for peer in rooms)
        for index, peer in enumerate(rooms):
            peer.set_ready(("f" if index < 2 else "e") * 64, str(100 + index))
        wait_for(rooms, lambda: "版本不同" in owner.error, 3)
        assert not owner.start() and not rooms[-1].start()
        rooms[-1].set_ready("f" * 64, "102")
        wait_for(rooms, lambda: owner.can_start, 3)
        assert all(peer.phase == "lobby" for peer in rooms)
        assert set(owner.waiting_roster) == {("100", "甲"), ("101", "乙"), ("102", "丙")}
        rooms[-1].set_ready("")
        wait_for(rooms, lambda: not owner.can_start, 3)
        assert not owner.start()
        rooms[-1].set_ready("f" * 64, "102")
        wait_for(rooms, lambda: owner.can_start, 3)
        measured = rooms[-1]
        send_udp = measured.sock._send_udp
        receive = measured._receive
        announce_after = time.monotonic() + 1

        def lose_two_requests(kind, data):
            if kind == relay.UDP_PROBE:
                probe = decode_packet(measured.key, data[2:])
                if probe["kind"] == "probe" and probe["index"] < 2:
                    return
            send_udp(kind, data)

        def delay_round_announcement(data, source, now, *, udp=False):
            if not udp and now < announce_after:
                message = decode_packet(measured.key, data)
                if message["kind"] == "state" and message["phase"] == "probe":
                    return
            receive(data, source, now, udp=udp)

        with (patch.object(measured.sock, "_send_udp", side_effect=lose_two_requests),
              patch.object(measured, "_receive", side_effect=delay_round_announcement)):
            assert owner.start() and not owner.start()
            wait_for(rooms, lambda: all(peer.phase == "starting" for peer in rooms), 10)
        assert all(peer.sock.uses_udp for peer in rooms)
        assert all(len(links) == 2 for links in owner.reports.values()) and len(owner.reports) == 3
        assert all(link["loss"] == 2 for link in owner.reports[measured.id].values())
        assert owner.reports[owner.id][measured.id]["loss"] == 0
        assert len(owner.scores) == 3
        selected = min(owner.scores, key=lambda player: (owner.scores[player], player != owner.id, player))
        assert all(peer.host == selected for peer in rooms)
        assert len({peer.game_password for peer in rooms}) == 1
        host = next(peer for peer in rooms if peer.id == selected)
        status = "waiting"
        host.finish_host(True, is_active=lambda: True, status=lambda: status)
        wait_for(rooms, lambda: all(peer.phase == "ready" for peer in rooms), 3)
        assert all(peer.host in peer.members for peer in rooms)
        status = "abandoned"
        wait_for(rooms, lambda: all(peer.phase == "lobby" and not peer.local_ready for peer in rooms), 3)
        assert all(peer.members[rooms[1].id].get("profile") == "101" for peer in rooms)
        faster, slower = rooms[1:]
        fast = {"loss": 0, "rtt": 12, "jitter": 1}
        slow = {"loss": 0, "rtt": 145, "jitter": 2}
        owner.reports = {faster.id: {owner.id: fast, slower.id: fast},
                         slower.id: {owner.id: slow, faster.id: fast}}
        with patch.object(owner, "_report", return_value={faster.id: fast, slower.id: slow}):
            owner._check_host_path(time.monotonic())
        assert owner.phase == "starting" and owner.host == faster.id
        assert owner.scores[faster.id][1] == 12 and owner.scores[owner.id][1] == 145
        owner.host = ""
        del owner.reports[slower.id][owner.id]
        del owner.reports[slower.id][faster.id]
        with patch.object(owner, "_report", return_value={faster.id: fast, slower.id: slow}):
            owner._check_host_path(time.monotonic())
        assert owner.phase == "failed" and owner.host == ""
    finally:
        for peer in rooms:
            peer.close()

    from client import App
    window = tk.Tk()
    app = App(window)
    app.steam_startup_checked = True  # No interactive Steam prompt on a clean CI runner.
    window.update()
    assert window.winfo_width() >= 760
    app.show_map_dialog("本机地图不是最新版本。")
    window.update()
    assert app.map_dialog.winfo_viewable()
    app.close_map_dialog()
    assert app.map_dialog is None
    window.destroy()
    result = {"public_room": "passed", "network_host_selection": "passed", "host_recovery": "passed",
               "desktop": "passed", "workshop_states": "passed",
              "map_dialog": "passed", "start_gate_and_game_dispatch": "passed", "room_discovery": "passed",
              "steam_identity_and_startup": "passed", "client_update": "passed", "compact_room": "passed",
              "host_auth_and_reconnect": "passed", "match_lifecycle": "passed",
              "udp_probe_game_and_wss_compatibility": "passed", "split_workshop_vpk": "passed",
              "workshop_waiting_ui": "passed"}
    if "--result" in sys.argv:
        path = Path(sys.argv[sys.argv.index("--result") + 1])
        path.write_text(json.dumps(result), encoding="utf-8")
    if sys.stdout:
        print(result)
