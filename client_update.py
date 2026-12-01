"""Check the HTTPS release channel and download verified portable updates."""

from dataclasses import dataclass
import hashlib
from http.client import HTTPException
import json
import msvcrt
import os
from pathlib import Path
import re
import shutil
import subprocess
from tempfile import mkdtemp
import time
from urllib.parse import urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from zipfile import BadZipFile, ZipFile

VERSION = "0.4.26"
CHANNEL_FILE = Path(__file__).resolve().with_name("update-channel.txt")
APPLY_SCRIPT = CHANNEL_FILE.with_name("apply-update.ps1")
MANIFEST_LIMIT = 16 * 1024
PACKAGE_NAME = "SapphirePortable.zip"
PACKAGE_LIMIT = 512 * 1024 * 1024


@dataclass(frozen=True)
class Update:
    version: str
    download_url: str
    size: int = 0
    sha256: str = ""
    mirrors: tuple[str, ...] = ()


def https_url(url):
    if not isinstance(url, str) or any(char.isspace() or char == "\\" for char in url):
        raise ValueError("更新地址无效")
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname or parts.username is not None or parts.password is not None:
        raise ValueError("更新地址须使用 HTTPS")
    return url


def channel_url():
    try:
        return CHANNEL_FILE.read_text(encoding="utf-8-sig").strip()
    except (OSError, UnicodeError):
        return ""


def _version(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,6}(\.[0-9]{1,6}){2}", value):
        raise ValueError("版本号无效")
    return tuple(map(int, value.split(".")))


def parse_manifest(payload, manifest_url, installed=VERSION):
    if not isinstance(payload, dict):
        raise ValueError("版本清单无效")
    version = payload.get("version")
    number = _version(version)
    path = payload.get("download_url")
    if not isinstance(path, str) or not path:
        raise ValueError("缺少下载地址")
    download_url = https_url(urljoin(manifest_url, path))
    if number <= _version(installed):
        return None
    if "size" not in payload and "sha256" not in payload:
        return Update(version, download_url)
    size, digest = payload.get("size"), payload.get("sha256")
    mirrors = payload.get("mirrors", [])
    if (type(size) is not int or not 0 < size <= PACKAGE_LIMIT or not isinstance(digest, str)
            or not re.fullmatch(r"[0-9a-fA-F]{64}", digest)
            or not isinstance(mirrors, list) or len(mirrors) > 4):
        raise ValueError("更新包校验信息无效")
    return Update(version, download_url, size, digest.lower(), tuple(https_url(url) for url in mirrors))


class _HTTPSRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return super().redirect_request(req, fp, code, msg, headers, https_url(newurl))


def check(manifest_url):
    parts = urlsplit(https_url(manifest_url))
    if parts.hostname == "github.com" and "/releases/latest/download/" in parts.path:
        # GitHub and intermediate caches may briefly keep the old release redirect.
        key = f"sapphire_check={int(time.time()) // 60}"
        query = f"{parts.query}&{key}" if parts.query else key
        parts = parts._replace(query=query)
    request = Request(parts.geturl(), headers={
        "Accept": "application/json", "Cache-Control": "no-cache",
    })
    try:
        with build_opener(_HTTPSRedirect).open(request, timeout=6) as response:
            raw = response.read(MANIFEST_LIMIT + 1)
    except HTTPException as error:
        raise OSError("版本清单下载失败") from error
    if len(raw) > MANIFEST_LIMIT:
        raise ValueError("版本清单过大")
    return parse_manifest(json.loads(raw), manifest_url)


def _digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _transfer(url, part, size, report):
    offset = part.stat().st_size if part.is_file() else 0
    headers = {"Accept-Encoding": "identity"}
    if offset:
        headers["Range"] = f"bytes={offset}-"
    request = Request(https_url(url), headers=headers)
    with build_opener(_HTTPSRedirect).open(request, timeout=12) as response:
        if response.status == 206:
            expected_range = f"bytes {offset}-{size - 1}/{size}"
            if response.headers.get("Content-Range") != expected_range:
                raise OSError("下载源返回的文件范围不匹配")
        elif response.status == 200:
            offset = 0
        else:
            raise OSError("下载源未返回更新文件")
        received = offset
        last_bytes = offset
        last_report = time.monotonic()
        report("downloading", received, 0)
        with part.open("ab" if offset else "wb") as output:
            while received < size:
                chunk = response.read(min(128 * 1024, size - received))
                if not chunk:
                    raise OSError("下载提前结束")
                output.write(chunk)
                received += len(chunk)
                now = time.monotonic()
                elapsed = now - last_report
                if elapsed >= 0.25 or received == size:
                    report("downloading", received, (received - last_bytes) / max(elapsed, 0.001))
                    last_report, last_bytes = now, received
        if response.read(1):
            part.unlink()
            raise OSError("下载文件大于发布清单中的大小")


def download(update, directory, report):
    _version(update.version)
    if not update.size or not update.sha256:
        raise ValueError("此版本没有可校验的下载信息")
    directory = directory / update.version
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / PACKAGE_NAME
    part = target.with_suffix(".part")
    with target.with_suffix(".lock").open("a+b") as lock:
        # Windows releases the byte-range lock when the file handle closes.
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        if target.is_file() and target.stat().st_size == update.size and _digest(target) == update.sha256:
            return target
        error = None
        for url in dict.fromkeys((*update.mirrors, update.download_url)):
            for _ in range(2):
                try:
                    if part.is_file() and part.stat().st_size > update.size:
                        part.unlink()
                    if not part.is_file() or part.stat().st_size < update.size:
                        _transfer(url, part, update.size, report)
                    report("verifying", update.size, 0)
                    if _digest(part) != update.sha256:
                        part.unlink()
                        raise OSError("更新文件校验失败")
                    part.replace(target)
                    return target
                except (HTTPException, OSError, ValueError) as reason:
                    error = reason
                    report("retrying", part.stat().st_size if part.is_file() else 0, 0)
        raise OSError("下载或校验更新失败") from error


def stage_update(update, package, binary):
    folder = Path(mkdtemp(prefix=".sapphire-update-", dir=binary.parent))
    try:
        with package.open("rb") as stream:
            if (os.fstat(stream.fileno()).st_size != update.size
                    or hashlib.file_digest(stream, "sha256").hexdigest() != update.sha256):
                raise ValueError("更新包校验失败")
            with ZipFile(stream) as archive:
                entries = archive.infolist()
                if (len(entries) != 1 or entries[0].filename != "Sapphire.exe"
                        or not 2 <= entries[0].file_size <= PACKAGE_LIMIT):
                    raise ValueError("更新包内容无效")
                with archive.open(entries[0]) as source, (folder / "pending.exe").open("xb") as target:
                    if source.read(2) != b"MZ":
                        raise ValueError("更新包缺少 Windows 程序")
                    target.write(b"MZ")
                    shutil.copyfileobj(source, target)
        return folder
    except (BadZipFile, OSError, RuntimeError, ValueError) as error:
        shutil.rmtree(folder, ignore_errors=True)
        raise OSError("无法解包或写入当前客户端目录") from error


def start_install(folder, binary):
    from base64 import b64encode

    script = b64encode(APPLY_SCRIPT.read_text(encoding="utf-8").encode("utf-16-le")).decode("ascii")
    powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    env = {**os.environ, "SAPPHIRE_UPDATE_BINARY": str(binary), "SAPPHIRE_UPDATE_STAGE": str(folder),
           "SAPPHIRE_UPDATE_PID": str(os.getpid()), "PYINSTALLER_RESET_ENVIRONMENT": "1"}
    return subprocess.Popen([str(powershell), "-NoProfile", "-NonInteractive", "-EncodedCommand", script],
                            cwd=binary.parent, env=env, creationflags=subprocess.CREATE_NO_WINDOW)


def mark_startup():
    folder = os.environ.pop("SAPPHIRE_UPDATE_STAGE", "")
    if folder:
        try:
            (Path(folder) / "started").touch(exist_ok=False)
        except OSError:
            pass


def write_manifest(directory, mirrors=(), *, channel_file=None):
    directory = Path(directory)
    package = directory / PACKAGE_NAME
    source = Path(channel_file or directory.parent / ".build/update-channel.txt").read_text(encoding="utf-8").strip()
    channel = urlsplit(source)
    path = PACKAGE_NAME
    if channel.hostname == "github.com" and channel.path.endswith("/releases/latest/download/update-manifest.json"):
        path = urljoin(source, f"../../download/v{VERSION}/{PACKAGE_NAME}")
    data = {
        "version": VERSION,
        "download_url": path,
        "size": package.stat().st_size,
        "sha256": _digest(package),
        "mirrors": [https_url(url.replace("{version}", VERSION)) for url in mirrors],
    }
    parse_manifest(data, source or "https://example.com/update-manifest.json", installed="0.0.0")
    pending = directory / "update-manifest.tmp"
    pending.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    pending.replace(directory / "update-manifest.json")
