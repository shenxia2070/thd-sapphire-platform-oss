"""Resolve the installed Sapphire Workshop revision and download its published manifest from Steam."""

from dataclasses import dataclass
import json
import msvcrt
from pathlib import Path
import re
import shutil
import subprocess
import struct
import time

import relay
from dota import ASSETS, MAP, NO_WINDOW, STATE, steam_libraries
from steam_keyvalues import read_keyvalues
from vpk import VPK
from workshop_revision import APP_ID, WORKSHOP, REVISION_ERRORS, Revision, latest_revision, parse_revision

WORKSHOP_URL = f"https://steamcommunity.com/sharedfiles/filedetails/?id={WORKSHOP}"
DOWNLOAD_HOME = STATE / "workshop" / WORKSHOP


@dataclass(frozen=True)
class MapStatus:
    state: str
    message: str
    source: Path | None = None
    revision: Revision | None = None


def resolve_revision(endpoint):
    try:
        return latest_revision()
    except REVISION_ERRORS:
        if not endpoint:
            raise
    sock, reply = relay.connect(endpoint, {"op": "workshop_revision"})
    try:
        return parse_revision(**reply["revision"])
    finally:
        sock.close()


def workshop_entries(directory):
    return read_keyvalues(directory / f"appworkshop_{APP_ID}.acf")["AppWorkshop"]



def package_path(directory):
    return directory / f"content/{APP_ID}/{WORKSHOP}/{WORKSHOP}.vpk"


def installed_revision(directory):
    entry = workshop_entries(directory)["WorkshopItemsInstalled"][WORKSHOP]
    return Revision(int(entry["timeupdated"]), int(entry["size"]), entry.get("manifest", ""))


def package_is_complete(path):
    try:
        vpk = VPK(path)
        complete = all(vpk.archive_path(index).stat().st_size >= vpk.archive_offset(index) + length
                       for index, length in vpk.payload_lengths().items())
        return (complete and f"maps/{MAP}.vpk" in vpk.entries
                and bool(vpk.read("addoninfo.txt")))
    except (OSError, ValueError, KeyError, OverflowError, struct.error):
        return False


def library_workshops(game):
    paths = [game.parent.parent / "workshop"]
    try:
        paths.extend(library / "steamapps/workshop" for library in steam_libraries())
    except (OSError, ValueError):
        pass
    return list(dict.fromkeys(paths))


def map_status(game, revision=None, managed=None, *, relay_endpoint=""):
    if not (game / "game/bin/win64/dota2.exe").is_file():
        return MapStatus("unknown", "请选择 Dota 2 安装目录（dota 2 beta）。")
    managed = DOWNLOAD_HOME if managed is None else managed
    local_dirs = library_workshops(game)
    installed = []
    found = False
    for directory in local_dirs:
        source = package_path(directory)
        if not source.is_file():
            continue
        found = True
        if package_is_complete(source):
            try:
                installed.append((installed_revision(directory), source))
            except (OSError, KeyError, TypeError, ValueError):
                installed.append((None, source))
    managed_source = managed / "map" / f"{WORKSHOP}.vpk"
    if managed_source.is_file():
        found = True
        try:
            record = json.loads((managed / "verified.json").read_text(encoding="utf-8"))
            file = managed_source.stat()
            local = (Revision(**record["revision"]) if
                     (file.st_size, file.st_mtime_ns) == (record["vpk_size"], record["vpk_mtime_ns"])
                     else None)
        except (OSError, KeyError, TypeError, ValueError):
            local = None
        if local and package_is_complete(managed_source):
            installed.append((local, managed_source))
    try:
        online = revision or resolve_revision(relay_endpoint)
    except REVISION_ERRORS:
        online = None
    if not found:
        return MapStatus("missing", "未下载蓝宝石工坊图。请先下载地图。", revision=online)
    if not installed:
        return MapStatus("damaged", "地图文件缺失或尚未下载完整。请在 Steam 完成下载，或使用平台下载。", revision=online)
    if online is None:
        return MapStatus("unknown", "已找到地图，暂时无法核对 Steam 最新版本。请稍后重新检查。")
    for local, source in installed:
        if (local and local.size == online.size and
                (local.manifest == online.manifest or
                 local.manifest in ("", "0", "-1") and local.updated == online.updated)):
            return MapStatus("ready", f"地图已是最新版 · {online.date}", source, online)
    if any(local and local.updated < online.updated for local, _ in installed):
        return MapStatus("outdated", f"本机地图不是最新版本。Steam 最新版本 · {online.date}", revision=online)
    return MapStatus("unknown", "当前地图的版本信息与 Steam 不一致。请完成更新后重新检查。", revision=online)


def downloader_path():
    for directory in (ASSETS / "tools", ASSETS / ".build/depotdownloader"):
        executable = directory / "DepotDownloader.exe"
        if executable.is_file():
            return executable
    raise ValueError("平台下载组件缺失。请重新安装客户端，或前往 Steam 工坊更新。")


def _read_tail(path):
    try:
        with path.open("rb") as stream:
            stream.seek(max(0, path.stat().st_size - 32000))
            return stream.read().decode("utf-8", "replace")
    except OSError:
        return ""


def download_map(game, cancel, progress, home=None, *, relay_endpoint=""):
    home = DOWNLOAD_HOME if home is None else home
    home.mkdir(parents=True, exist_ok=True)
    with (home / "download.lock").open("a+b") as lock:
        if lock.tell() == 0:
            lock.write(b"0")
            lock.flush()
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as error:
            raise ValueError("已有另一个蓝宝石客户端正在下载地图。") from error
        return _download_map(game, cancel, progress, home, relay_endpoint)


def _download_map(game, cancel, progress, home, relay_endpoint):
    progress("正在获取 Steam 工坊版本…")
    revision = resolve_revision(relay_endpoint)
    current = map_status(game, revision, home)
    if current.state == "ready":
        return current
    if cancel.is_set():
        return None
    if shutil.disk_usage(home).free < revision.size + 256 * 1024 * 1024:
        raise ValueError("平台下载目录空间不足。请腾出空间，或使用 Steam 更新。")
    progress("正在准备平台下载组件…")
    executable = downloader_path()
    if cancel.is_set():
        return None

    target = home / "map"
    target.mkdir(exist_ok=True)
    marker = home / "verified.json"
    marker.unlink(missing_ok=True)
    command = [str(executable), "-app", APP_ID, "-pubfile", WORKSHOP,
               "-dir", str(target), "-validate"]
    progress("已请求 Steam 下载地图，正在等待进度…")
    output = home / "sapphire-download.log"
    with output.open("wb") as stream:
        process = subprocess.Popen(command, cwd=home, stdin=subprocess.DEVNULL,
                                   stdout=stream, stderr=subprocess.STDOUT, creationflags=NO_WINDOW)
        deadline = time.monotonic() + 1800
        last_stage = ""
        while process.poll() is None:
            if cancel.wait(0.5) or time.monotonic() >= deadline:
                process.terminate()
                process.wait(timeout=10)
                if cancel.is_set():
                    return None
                raise ValueError("Steam 地图下载超时。可重试或在工坊完成更新。")
            logs = _read_tail(output)
            stage = ("正在下载并校验蓝宝石地图。这一步可能需要几分钟。"
                     if "Processing depot" in logs else "正在连接 Steam 工坊下载服务…")
            if stage != last_stage:
                last_stage = stage
                progress(stage)
    if cancel.is_set():
        return None

    progress("正在校验已下载的地图版本…")
    logs = output.read_text(encoding="utf-8", errors="replace")
    expected_manifest = rf"(?m)^Manifest {re.escape(revision.manifest)}\s"
    vpk_file = target / f"{WORKSHOP}.vpk"
    asset_size = sum(path.stat().st_size for path in target.iterdir() if path.is_file())
    if (process.returncode != 0 or not re.search(expected_manifest, logs) or
            asset_size != revision.size or not package_is_complete(vpk_file)):
        raise ValueError("平台下载未能确认 Steam 最新地图。可重试，或前往 Steam 工坊完成更新。")
    if resolve_revision(relay_endpoint) != revision:
        raise ValueError("Steam 在下载期间发布了新版本。请重新下载最新版。")
    if cancel.is_set():
        return None
    file = vpk_file.stat()
    pending = marker.with_suffix(".tmp")
    pending.write_text(json.dumps({"revision": revision.__dict__, "vpk_size": file.st_size,
                                   "vpk_mtime_ns": file.st_mtime_ns}), encoding="utf-8")
    pending.replace(marker)
    return map_status(game, revision, home)
