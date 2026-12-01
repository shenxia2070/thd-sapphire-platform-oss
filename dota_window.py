"""Send the launcher-generated command to an existing Dota 2 window on Windows."""

import ctypes
from ctypes import wintypes as w
from pathlib import Path
import socket
import struct
import time

USER = ctypes.WinDLL("user32", use_last_error=True)
KERNEL = ctypes.WinDLL("kernel32", use_last_error=True)
IPHELPER = ctypes.WinDLL("iphlpapi", use_last_error=True)
IPHELPER.GetExtendedUdpTable.argtypes = (
    w.LPVOID, ctypes.POINTER(w.DWORD), w.BOOL, w.ULONG, ctypes.c_int, w.ULONG,
)
IPHELPER.GetExtendedUdpTable.restype = w.DWORD
HWND_CALLBACK = ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)

USER.EnumWindows.argtypes = (HWND_CALLBACK, w.LPARAM)
USER.GetWindowThreadProcessId.argtypes = (w.HWND, ctypes.POINTER(w.DWORD))
USER.GetWindowThreadProcessId.restype = w.DWORD
USER.GetForegroundWindow.restype = w.HWND
USER.IsWindowVisible.argtypes = (w.HWND,)
USER.IsIconic.argtypes = (w.HWND,)
USER.ShowWindow.argtypes = (w.HWND, ctypes.c_int)
USER.SetForegroundWindow.argtypes = (w.HWND,)
USER.AttachThreadInput.argtypes = (w.DWORD, w.DWORD, w.BOOL)
USER.GetWindowTextW.argtypes = (w.HWND, w.LPWSTR, ctypes.c_int)
KERNEL.OpenProcess.argtypes = (w.DWORD, w.BOOL, w.DWORD)
KERNEL.OpenProcess.restype = w.HANDLE
KERNEL.QueryFullProcessImageNameW.argtypes = (w.HANDLE, w.DWORD, w.LPWSTR, ctypes.POINTER(w.DWORD))
KERNEL.CloseHandle.argtypes = (w.HANDLE,)
KERNEL.GetProcessTimes.argtypes = (w.HANDLE, *([ctypes.POINTER(w.FILETIME)] * 4))
KERNEL.GetProcessTimes.restype = w.BOOL


class Keyboard(ctypes.Structure):
    _fields_ = [("vk", w.WORD), ("scan", w.WORD), ("flags", w.DWORD),
                ("time", w.DWORD), ("extra", w.WPARAM)]


class Mouse(ctypes.Structure):
    _fields_ = [("x", w.LONG), ("y", w.LONG), ("data", w.DWORD), ("flags", w.DWORD),
                ("time", w.DWORD), ("extra", w.WPARAM)]


class InputValue(ctypes.Union):
    _fields_ = [("keyboard", Keyboard), ("mouse", Mouse)]


class Input(ctypes.Structure):
    _fields_ = [("kind", w.DWORD), ("value", InputValue)]


USER.SendInput.argtypes = (w.UINT, ctypes.POINTER(Input), ctypes.c_int)
USER.SendInput.restype = w.UINT
USER.VkKeyScanW.argtypes = (w.WCHAR,)
USER.VkKeyScanW.restype = ctypes.c_short


def process_executable(pid):
    handle = KERNEL.OpenProcess(0x1000, False, pid)
    if not handle:
        return None
    try:
        path = ctypes.create_unicode_buffer(32768)
        size = w.DWORD(len(path))
        if KERNEL.QueryFullProcessImageNameW(handle, 0, path, ctypes.byref(size)):
            return Path(path.value)
        return None
    finally:
        KERNEL.CloseHandle(handle)


def game_window(executable):
    expected = executable.resolve()
    found = []

    @HWND_CALLBACK
    def observe(hwnd, _):
        if not USER.IsWindowVisible(hwnd):
            return True
        title = ctypes.create_unicode_buffer(150)
        USER.GetWindowTextW(hwnd, title, len(title))
        if title.value != "Dota 2":
            return True
        pid = w.DWORD()
        USER.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if process_executable(pid.value) == expected:
            found.append(hwnd)
        return True

    USER.EnumWindows(observe, 0)
    if len(found) != 1:
        raise ValueError("没有找到可用的 Dota 2 窗口。请先回到游戏主菜单，再点重试。")
    return found[0]


def focus(hwnd):
    if USER.IsIconic(hwnd):
        USER.ShowWindow(hwnd, 9)
    if USER.GetForegroundWindow() == hwnd:
        return
    foreground = USER.GetForegroundWindow()
    current = KERNEL.GetCurrentThreadId()
    other = USER.GetWindowThreadProcessId(foreground, None) if foreground else 0
    attached = other and other != current and USER.AttachThreadInput(current, other, True)
    try:
        USER.SetForegroundWindow(hwnd)
    finally:
        if attached:
            USER.AttachThreadInput(current, other, False)
    for _ in range(12):
        if USER.GetForegroundWindow() == hwnd:
            return
        time.sleep(0.03)
    raise ValueError("Windows 未将焦点交给 Dota 2。请先切到游戏主菜单，再点重试。")


def _input(hwnd, keys):
    if USER.GetForegroundWindow() != hwnd:
        raise ValueError("Dota 2 已失去焦点。请点重试后让游戏完成切换。")
    events = (Input * len(keys))()
    for event, (vk, scan, flags) in zip(events, keys):
        event.kind = 1
        event.value.keyboard = Keyboard(vk, scan, flags, 0, 0)
    if USER.SendInput(len(events), events, ctypes.sizeof(Input)) != len(events):
        raise OSError("Windows 未能向 Dota 2 发送快捷键。")


def _tap(hwnd, vk, delay=0.18):
    _input(hwnd, [(vk, 0, 0)])
    time.sleep(0.06)
    if USER.GetForegroundWindow() != hwnd:
        # Release only the key this call pressed.
        event = Input(1, InputValue(keyboard=Keyboard(vk, 0, 2, 0, 0)))
        USER.SendInput(1, ctypes.byref(event), ctypes.sizeof(Input))
        raise ValueError("Dota 2 已失去焦点。请重试。")
    _input(hwnd, [(vk, 0, 2)])
    time.sleep(delay)


def _type(hwnd, value):
    keys = [(0, ord(ch), flag) for ch in value for flag in (4, 6)]
    _input(hwnd, keys)
    time.sleep(0.2)


def owns_game_port(pid, port):
    for family, width, port_offset in ((socket.AF_INET, 12, 4), (socket.AF_INET6, 28, 20)):
        size = w.DWORD()
        IPHELPER.GetExtendedUdpTable(None, ctypes.byref(size), False, family, 1, 0)
        if not size.value:
            continue
        buffer = ctypes.create_string_buffer(size.value)
        result = IPHELPER.GetExtendedUdpTable(buffer, ctypes.byref(size), False, family, 1, 0)
        if result:
            continue
        rows = struct.unpack_from("<I", buffer)[0]
        for index in range(rows):
            udp_port, owner = struct.unpack_from("<II", buffer, 4 + width * index + port_offset)
            if owner == pid and socket.ntohs(udp_port & 0xFFFF) == port:
                return True
    return False


def process_id(hwnd):
    pid = w.DWORD()
    USER.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def process_started(pid):
    handle = KERNEL.OpenProcess(0x1000, False, pid)
    if not handle:
        return None
    try:
        clocks = [w.FILETIME() for _ in range(4)]
        if KERNEL.GetProcessTimes(handle, *(ctypes.byref(clock) for clock in clocks)):
            created = clocks[0]
            return ((created.dwHighDateTime << 32) | created.dwLowDateTime) / 10**7 - 11644473600
        return None
    finally:
        KERNEL.CloseHandle(handle)


def virtual_key(name):
    key = name.upper()
    if key.startswith("F") and key[1:].isdigit() and 1 <= int(key[1:]) <= 24:
        return 0x6F + int(key[1:])
    if len(key) == 1:
        value = USER.VkKeyScanW(name.lower())
        if 0 < value < 256:
            return value
    if key.startswith("KP_") and len(key) == 4 and key[3] in "0123456789":
        return 0x60 + int(key[3])
    raise ValueError("请在 Dota 2 设置中把「控制台」绑定到 F7 等单键，然后回到主菜单重试。")


def send_command(game, command, cancelled, *, console_key=0xDC, preflight=None, expected_pid=None):
    hwnd = game_window(game / "game/bin/win64/dota2.exe")
    pid = process_id(hwnd)
    if expected_pid is not None and pid != expected_pid:
        raise ValueError("Dota 2 进程已切换。请先回到游戏主菜单，再点重试。")
    if cancelled.is_set():
        raise ValueError("房间操作已取消。")
    focus(hwnd)
    # Escape closes any existing menu overlay before using the active binding.
    _tap(hwnd, 0x1B)
    _tap(hwnd, console_key, 0.45)

    def submit(value):
        if cancelled.is_set():
            raise ValueError("房间操作已取消。")
        _input(hwnd, [(0x11, 0, 0), (0x41, 0, 0), (0x41, 0, 2), (0x11, 0, 2)])
        time.sleep(0.05)
        _type(hwnd, value)
        if cancelled.is_set():
            raise ValueError("房间操作已取消。")
        _tap(hwnd, 0x0D)

    if preflight:
        preflight(submit)
    submit(command)
    return pid
