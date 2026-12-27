"""Windows desktop client for the Sapphire private matchmaking platform."""

from dataclasses import dataclass, replace
import json
import os
from pathlib import Path
from queue import Empty, SimpleQueue
import shutil
from subprocess import TimeoutExpired
import sys
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
import threading
import time
import webbrowser

import client_update
import dota
import player_history
import privacy_notice
import reconnect
import relay
import workshop
from client_update import VERSION
from discovery import ListedRoom
from room import MATCH_ENDED, MAX_PLAYER_NAME, PROBE_COUNT, Room, valid_steam_account

BG = "#0c1324"
CARD = "#141f35"
INK = "#eef4ff"
SUBTLE = "#a4b6d3"
BLUE = "#2c60df"
EDGE = "#334765"
PHASES = {
    "joining": "正在连接房间",
    "lobby": "等待玩家准备",
    "probe": "正在测量房内网络",
    "starting": "正在启动本地主机",
    "ready": "本地主机已就绪",
    "failed": "匹配未完成",
    "disconnected": "房间连接已断开",
}


@dataclass
class Launch:
    room: Room | None
    round: str
    host: bool
    log: dota.GameLog
    deadline: float
    ticket: reconnect.Ticket | None = None
    manual: bool = False


class App:
    def __init__(self, root, *, automatic=False):
        self.root = root
        self.automatic = automatic
        self.root.title(f"蓝宝石联机平台 {VERSION}")
        self.root.iconbitmap(default=str(dota.APP_ICON))
        screen_width, screen_height = self.root.maxsize()
        width, height = min(850, screen_width - 24), min(720, screen_height - 80)
        self.root.geometry(f"{width}x{height}")
        self.root.minsize(min(680, width), min(520, height))
        self.root.configure(bg=BG)
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.settings = dota.load_settings()
        self.room = None
        self.detached_room = None
        self.checked_game = None
        self.relay_endpoint = relay.configured_endpoint()
        self.relay_status = tk.StringVar(value="正在连接" if self.relay_endpoint else "公网中继未配置")
        self.public_rooms = ()
        self.directory_results = SimpleQueue()
        self.directory_pending = False
        self.next_directory_poll = 0
        self.reconnect_relay = None
        self.room_items = {}
        self.table_mode = None
        self.auto_round = ""
        self.joined_round = ""
        self.joined_log = None
        self.launch = None
        self.dispatch_cancel = None
        self.reconnect_cancel = None
        self.reconnect_ticket = None
        self.host_ticket = None
        self.reconnect_recorded_round = ""
        self.host_roster_file = None
        self.busy = False
        self.results = SimpleQueue()
        self.workshop_progress = SimpleQueue()
        self.map_dialog = None
        self.map_cancel = None
        self.closing = False
        self.map_indicator = tk.StringVar(value="等待检查")
        self.map_detail = tk.StringVar()
        self.console_binding_text = tk.StringVar(value="等待 Steam 登录")
        self.details = tk.StringVar(value="正在连接公网大厅。" if self.relay_endpoint else "请配置公网中继服务后再联机。")
        if self.relay_endpoint and not automatic:
            self.relay_status.set("手动刷新")
            self.details.set("点「刷新大厅」查询公开房间，也可直接建房或凭码加入。")
        self.summary = tk.StringVar(value="公网大厅")
        self.nickname = tk.StringVar()
        self.steam_status = tk.StringVar(value="正在读取 Steam 登录状态…")
        self.steam = None
        self.next_steam_poll = 0
        self.steam_startup_checked = False
        self.steam_prompt_open = False
        self.update_url = client_update.channel_url()
        self.update_results = SimpleQueue()
        self.update_pending = False
        self.update_available = None
        self.update_prompted = ""
        self.update_window = None
        self.update_status = tk.StringVar()
        self.update_transfer_results = SimpleQueue()
        self.update_transfer_active = False
        self.update_install = None
        self.update_transfer_status = tk.StringVar()
        self.update_progress = tk.DoubleVar()
        self.history_caption = tk.StringVar(value="我的战绩")
        self.history_results = SimpleQueue()
        self.history_pending = set()
        self.history_cache = {}
        self.history_view_account = None
        self.history_window = None
        self.ladder = None
        self.ladder_loading = False
        self.ladder_error = False
        self.next_ladder_poll = 0
        self.game_path = tk.StringVar(value=self.settings.get("dota", ""))
        self.game_path.trace_add("write", lambda *_: self.map_indicator.set("等待检查"))
        self.code = tk.StringVar()
        self.join_command_text = tk.StringVar()
        self.refresh_join_proxy = False
        self.count = tk.StringVar(value="2")
        self.rows = None
        self.rendered_phase = None
        self.next_log_poll = 0
        self._styles()
        self._layout()
        self.work(self._initial_setup, self._initial_done)
        if self.automatic:
            self.check_updates()
        self.root.after(25, self.tick)

    def privacy_settings(self):
        choice = privacy_notice.choose(self.root, settings=True)
        if choice is not None:
            self.automatic = choice
            self.update_history_caption()
            if self.relay_endpoint and not choice:
                self.relay_status.set("手动刷新")

    def _styles(self):
        style = ttk.Style(self.root)
        style.theme_use("clam")
        style.configure(".", background=CARD, foreground=INK, font=("Microsoft YaHei UI", 10))
        # Preserve space for the lobby list and manual refresh at high DPI.
        vertical = 3 if self.root.tk.call("tk", "scaling") >= 1.6 else 8
        style.configure("TButton", background="#233653", borderwidth=0, padding=(12, vertical))
        style.configure("Accent.TButton", background=BLUE, foreground="white")
        style.map("TButton", background=[("disabled", "#1a293f"), ("active", "#324b72")],
                  foreground=[("disabled", "#7586a0")])
        style.map("Accent.TButton", background=[("disabled", "#22334d"), ("active", "#3975ff")])
        style.configure("TEntry", fieldbackground="#0e192c", insertcolor=INK, bordercolor=EDGE, padding=5)
        style.configure("TCombobox", fieldbackground="#0e192c", bordercolor=EDGE, padding=5,
                        arrowcolor=INK, selectbackground="#0e192c", selectforeground=INK)
        style.map("TCombobox", fieldbackground=[("readonly", "#0e192c")])
        style.configure("Treeview", background="#101b2e", fieldbackground="#101b2e",
                        borderwidth=0, rowheight=28)
        style.configure("Treeview.Heading", background="#20324e", padding=6, font=("Microsoft YaHei UI", 10, "bold"))
        style.map("Treeview", background=[("selected", "#293e66")])
        self.root.option_add("*TCombobox*Listbox.background", CARD)
        self.root.option_add("*TCombobox*Listbox.foreground", INK)

    def _label(self, parent, text="", variable=None, size=10, bold=False, bg=CARD, fg=INK):
        return tk.Label(parent, text=text, textvariable=variable, bg=bg, fg=fg, anchor="w",
                        justify="left", font=("Microsoft YaHei UI", size, "bold" if bold else "normal"))

    def _card(self, parent):
        frame = tk.Frame(parent, bg=CARD, padx=18, pady=13)
        frame.pack(fill="x", pady=(0, 12))
        return frame

    def _layout(self):
        body = tk.Frame(self.root, bg=BG)
        body.pack(fill="both", expand=True, padx=24, pady=19)
        header = tk.Frame(body, bg=BG)
        header.pack(fill="x", pady=(0, 10))
        self._label(header, "蓝宝石联机平台", size=22, bold=True, bg=BG).pack(side="left")
        ttk.Button(header, textvariable=self.history_caption, command=self.show_history).pack(side="right")
        ttk.Button(header, text="隐私设置", command=self.privacy_settings).pack(side="right", padx=8)

        room_controls = self._card(body)
        room_controls.configure(pady=8)
        room_header = tk.Frame(room_controls, bg=CARD)
        room_header.pack(fill="x", pady=(0, 7))
        self._label(room_header, variable=self.summary, bold=True, size=14).pack(side="left")
        self.player_hint = self._label(room_header, "点击玩家查看战绩", fg=SUBTLE)
        self.refresh_rooms = ttk.Button(room_header, text="刷新大厅", command=lambda: self.poll_room_list(manual=True))
        actions = tk.Frame(room_controls, bg=CARD)
        actions.pack(fill="x")
        self.ready_button = ttk.Button(actions, text="准备", command=self.ready, style="Accent.TButton")
        self.ready_button.pack(side="left", padx=(0, 8))
        self.retry_button = ttk.Button(actions, text="重试进入 Dota 2", command=self.retry)
        self.reconnect_button = ttk.Button(actions, text="重连上一局", command=self.reconnect_game)
        self.leave_button = ttk.Button(actions, text="离开房间", command=self.leave)
        self.leave_button.pack(side="right")
        self.update_button = ttk.Button(actions, text="检查更新", command=lambda: self.check_updates(interactive=True))
        self.update_button.pack(side="right", padx=(0, 8))
        self._label(room_controls, variable=self.details, fg=SUBTLE).pack(fill="x", pady=(6, 0))

        setup = self._card(body)
        setup.configure(pady=7)
        setup.columnconfigure(1, weight=1)
        self._label(setup, "Dota 2 目录").grid(row=0, column=0, sticky="w", padx=(0, 12))
        ttk.Entry(setup, textvariable=self.game_path).grid(row=0, column=1, sticky="ew", padx=(0, 8))
        ttk.Button(setup, text="浏览", command=self.browse).grid(row=0, column=2, sticky="ew", padx=(0, 6))
        ttk.Button(setup, text="地图管理", command=self.manage_map).grid(row=0, column=3, sticky="ew")
        self._label(setup, "公网大厅").grid(row=1, column=0, sticky="w", pady=(9, 0))
        self._label(setup, variable=self.relay_status, fg=SUBTLE).grid(row=1, column=1, columnspan=3,
                                                                     sticky="w", pady=(9, 0))

        self._label(setup, "地图状态").grid(row=2, column=0, sticky="w", pady=(9, 0))
        self.map_label = self._label(setup, variable=self.map_indicator, fg=SUBTLE)
        self.map_label.grid(row=2, column=1, columnspan=3, sticky="ew", pady=(9, 0))
        self._label(setup, "Steam 账号").grid(row=3, column=0, sticky="w", pady=(9, 0))
        self.steam_label = self._label(setup, variable=self.steam_status, fg=SUBTLE)
        self.steam_label.grid(row=3, column=1, columnspan=2, sticky="ew", pady=(9, 0))
        self.steam_button = ttk.Button(setup, text="打开 Steam", command=self.open_steam)
        self.steam_button.grid(row=3, column=3, sticky="ew", pady=(9, 0))

        self._label(setup, "Dota 控制台").grid(row=4, column=0, sticky="w", pady=(9, 0))
        self._label(setup, variable=self.console_binding_text, fg=SUBTLE).grid(
            row=4, column=1, columnspan=3, sticky="ew", pady=(9, 0))

        lobby = self._card(body)
        lobby.configure(pady=7)
        lobby.columnconfigure(1, weight=1)
        self._label(lobby, "Steam 昵称").grid(row=0, column=0, sticky="w", padx=(0, 12))
        ttk.Entry(lobby, textvariable=self.nickname, state="readonly").grid(row=0, column=1, sticky="ew", padx=(0, 12))
        self._label(lobby, "匹配人数").grid(row=0, column=2, sticky="w", padx=(0, 8))
        ttk.Combobox(lobby, textvariable=self.count, values=list(range(1, 11)),
                     width=3, state="readonly").grid(row=0, column=3, sticky="ew", padx=(0, 8))
        self.create_button = ttk.Button(lobby, text="创建房间", style="Accent.TButton", command=self.create)
        self.create_button.grid(row=0, column=4, columnspan=2, sticky="ew")
        self._label(lobby, "房间码").grid(row=1, column=0, sticky="w", pady=(9, 0))
        ttk.Entry(lobby, textvariable=self.code).grid(row=1, column=1, columnspan=3,
                                                     sticky="ew", padx=(0, 8), pady=(9, 0))
        self.join_button = ttk.Button(lobby, text="凭码加入", command=self.join)
        self.join_button.grid(row=1, column=4, sticky="ew", padx=(0, 6), pady=(9, 0))
        self.copy_button = ttk.Button(lobby, text="复制", command=self.copy_code)
        self.copy_button.grid(row=1, column=5, sticky="ew", pady=(9, 0))

        self._label(lobby, "进图指令").grid(row=2, column=0, sticky="w", pady=(9, 0))
        ttk.Entry(lobby, textvariable=self.join_command_text, state="readonly").grid(
            row=2, column=1, columnspan=4, sticky="ew", padx=(0, 6), pady=(9, 0))
        self.copy_join_button = ttk.Button(lobby, text="复制", command=self.copy_join_command)
        self.copy_join_button.grid(row=2, column=5, sticky="ew", pady=(9, 0))

        match = tk.Frame(body, bg=CARD, padx=18, pady=5)
        match.pack(fill="both", expand=True)
        self.table = ttk.Treeview(match, columns=("name", "status", "network", "rating"), show="headings", height=5)
        for key, label, width, minimum in (("name", "玩家", 220, 130), ("status", "状态", 124, 92),
                                           ("network", "主机测评", 225, 130), ("rating", "天梯分", 116, 100)):
            self.table.heading(key, text=label, anchor="w")
            self.table.column(key, width=width, minwidth=minimum, stretch=key != "rating")
        self.table.tag_configure("room_open", foreground="#8ce8bf")
        self.table.tag_configure("room_preparing", foreground="#f0c881")
        self.table.tag_configure("room_playing", foreground="#91baff")
        self.table.tag_configure("room_closed", foreground=SUBTLE)
        self.table.bind("<Double-1>", self.join_selected)
        self.table.bind("<ButtonRelease-1>", self.open_player_row)
        self.table.bind("<Return>", self.activate_row)
        scrollbar = ttk.Scrollbar(match, orient="vertical", command=self.table.yview)
        self.table.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        self.table.pack(side="left", fill="both", expand=True)
        self.render()

    def check_updates(self, interactive=False):
        if not self.update_url:
            self.update_status.set("此安装包尚未配置更新发布地址。")
        elif not self.update_pending and not self.update_transfer_active:
            self.update_pending = True
            self.update_status.set("正在检查客户端版本…")

            def run():
                try:
                    update = client_update.check(self.update_url)
                except (OSError, ValueError):
                    self.update_results.put((None, "暂时无法检查更新，可稍后重试。"))
                else:
                    status = f"发现新版 v{update.version}" if update else "当前已是最新版本。"
                    self.update_results.put((update, status))

            threading.Thread(target=run, daemon=True).start()
        if interactive:
            self.show_update()

    def poll_update(self):
        try:
            self.update_available, status = self.update_results.get_nowait()
        except Empty:
            pass
        else:
            self.update_pending = False
            self.update_status.set(status)
            self.update_transfer_status.set("")
            self.update_progress.set(0)
            self.update_button.configure(text="新版可更新" if self.update_available else "检查更新")
            self.render_update_download()
        self.poll_update_transfer()
        if self.update_install:
            process, folder, deadline = self.update_install
            if process.poll() is not None or time.monotonic() >= deadline:
                self.cancel_update_install("未能启动自动安装，点击「更新并重启」重试。")
            elif (folder / "ready").exists():
                if self.can_restart_for_update():
                    try:
                        (folder / "commit").touch(exist_ok=False)
                    except OSError:
                        self.cancel_update_install("无法确认自动安装，点击「更新并重启」重试。")
                    else:
                        self.close()
                        return True
                else:
                    self.cancel_update_install("更新已下载。离开房间或结束当前操作后，可点击「更新并重启」。")
        update = self.update_available
        if (update and update.version != self.update_prompted and not self.room
                and not self.map_dialog and not self.steam_prompt_open):
            self.show_update()

    def show_update(self):
        if not self.update_window or not self.update_window.winfo_exists():
            window = self.update_window = tk.Toplevel(self.root, bg=BG)
            window.title("客户端更新")
            window.transient(self.root)
            window.resizable(False, False)
            body = tk.Frame(window, bg=BG, padx=24, pady=18)
            body.pack(fill="both", expand=True)
            self._label(body, f"蓝宝石联机平台 v{VERSION}", size=15, bold=True, bg=BG).pack(fill="x")
            status = self._label(body, variable=self.update_status, bg=BG, fg=SUBTLE)
            status.configure(width=38)
            status.pack(fill="x", pady=(7, 12))
            actions = tk.Frame(body, bg=BG)
            actions.pack(side="bottom", fill="x")
            ttk.Button(actions, text="关闭提示", command=window.destroy).pack(side="right")
            self.update_download = ttk.Button(actions, text="更新并重启", style="Accent.TButton",
                                              command=self.open_update_download)
            self.update_transfer_panel = tk.Frame(body, bg=BG)
            ttk.Progressbar(self.update_transfer_panel, variable=self.update_progress,
                            maximum=100).pack(fill="x")
            self._label(self.update_transfer_panel, variable=self.update_transfer_status, bg=BG,
                        fg=SUBTLE).pack(fill="x", pady=(6, 0))
        self.render_update_download()
        self.update_window.deiconify()
        self.update_window.lift()

    def render_update_download(self):
        if not self.update_window or not self.update_window.winfo_exists():
            return
        if self.update_available:
            self.update_prompted = self.update_available.version
            if self.update_available.size:
                self.update_transfer_panel.pack(fill="x", pady=(0, 12))
                title = "正在更新…" if self.update_transfer_active else "更新并重启"
                self.update_download.configure(text=title, state="disabled" if self.update_transfer_active else "normal")
                self.update_download.pack(side="left")
            else:
                self.update_transfer_panel.pack_forget()
                self.update_download.pack_forget()
                self.update_status.set(f"v{self.update_available.version} 缺少自动更新校验信息。")
        else:
            self.update_download.pack_forget()
            self.update_transfer_panel.pack_forget()

    def open_update_download(self):
        update = self.update_available
        if not update or not update.size or self.update_transfer_active or self.update_pending:
            return
        if not getattr(sys, "frozen", False):
            self.update_transfer_status.set("请在已打包的客户端中运行自动更新。")
            return
        if not self.can_restart_for_update():
            self.update_transfer_status.set("请在离开房间或结束当前操作后更新。")
            return
        binary = Path(sys.executable).resolve()
        self.update_transfer_active = True
        self.update_progress.set(0)
        self.update_transfer_status.set("正在连接下载源…")
        self.update_button.configure(text="更新中")
        self.render_update_download()

        def report(stage, received, speed):
            self.update_transfer_results.put((stage, received, speed, None))

        def run():
            try:
                target = client_update.download(update, dota.STATE / "updates", report)
            except (OSError, ValueError):
                self.update_transfer_results.put(("error", 0, 0, "下载失败，点击「更新并重启」重试。"))
                return
            report("staging", update.size, 0)
            try:
                folder = client_update.stage_update(update, target, binary)
            except OSError:
                self.update_transfer_results.put(("error", update.size, 0, "无法解包或写入当前客户端目录。"))
                return
            self.update_transfer_results.put(("staged", update.size, 0, (folder, binary)))

        threading.Thread(target=run, daemon=True).start()

    def poll_update_transfer(self):
        while True:
            try:
                stage, received, speed, result = self.update_transfer_results.get_nowait()
            except Empty:
                return
            size = self.update_available.size
            self.update_progress.set(100 * received / size)
            if stage == "downloading":
                mib = 1024 * 1024
                self.update_transfer_status.set(f"{received / mib:.1f} / {size / mib:.1f} MB  ·  {speed / mib:.2f} MB/s")
            elif stage == "verifying":
                self.update_transfer_status.set("正在校验更新包…")
            elif stage == "retrying":
                self.update_transfer_status.set("连接中断或校验失败，正在重试…")
            elif stage == "staging":
                self.update_transfer_status.set("校验通过，正在准备安装…")
            elif stage == "staged":
                folder, binary = result
                if not self.can_restart_for_update():
                    shutil.rmtree(folder, ignore_errors=True)
                    self.update_failed("更新已下载。离开房间或结束当前操作后，可点击「更新并重启」。")
                    continue
                try:
                    process = client_update.start_install(folder, binary)
                except OSError:
                    shutil.rmtree(folder, ignore_errors=True)
                    self.update_failed("未能启动自动安装，点击「更新并重启」重试。")
                else:
                    self.update_install = process, folder, time.monotonic() + 15
                    self.update_transfer_status.set("正在安装并重启客户端…")
            elif stage == "error":
                self.update_failed(result)

    def can_restart_for_update(self):
        return not (self.room or self.detached_room or self.launch or self.joined_log
                    or self.map_cancel or self.reconnect_cancel or self.reconnect_relay)

    def cancel_update_install(self, message):
        process, folder, _ = self.update_install
        self.update_install = None
        try:
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=1)
        except (OSError, TimeoutExpired):
            pass
        if process.poll() is not None:
            shutil.rmtree(folder, ignore_errors=True)
        self.update_failed(message)

    def update_failed(self, message):
        self.update_transfer_active = False
        self.update_button.configure(text="新版可更新")
        self.update_transfer_status.set(message)
        self.render_update_download()

    def _initial_setup(self):
        try:
            game = dota.find_dota()
        except (ValueError, OSError):
            game = None
        return game

    def _initial_done(self, game):
        if game and not self.game_path.get():
            self.game_path.set(str(game))
        if self.automatic and self.selected_game():
            self.check_map()

    def open_steam(self):
        try:
            dota.open_steam()
            self.steam_status.set("请在 Steam 完成登录，平台会自动同步。")
        except (OSError, ValueError) as error:
            self.details.set(str(error))

    def offer_start_steam(self):
        if self.steam is not None:
            return
        self.steam_prompt_open = True
        try:
            if messagebox.askyesno("Steam 未登录", "要打开 Steam 吗？登录后平台会自动读取 SteamID 和昵称。",
                                   parent=self.root) and dota.steam_identity() is None:
                self.open_steam()
        finally:
            self.steam_prompt_open = False

    def poll_steam(self, now):
        if now < self.next_steam_poll:
            return
        self.next_steam_poll = now + 1.5
        identity = dota.steam_identity()
        game = self.selected_game()
        if not identity:
            self.console_binding_text.set("等待 Steam 登录")
        elif not game or not (game / "game/bin/win64/dota2.exe").is_file():
            self.console_binding_text.set("请选择 Dota 2 安装目录")
        else:
            binding = dota.console_binding(game, identity.account_id)
            self.console_binding_text.set(binding or "未绑定 · Dota 2 设置 → 快捷键 → 界面")
        previous = self.steam
        self.steam = identity
        room = self.room
        if room and room.phase == "lobby":
            room.profile_account = identity.account_id if identity else ""
            if identity and identity.nickname:
                room.name = identity.nickname[:MAX_PLAYER_NAME]
        if not self.steam_startup_checked:
            self.steam_startup_checked = True
            if identity is None:
                self.root.after_idle(self.offer_start_steam)
        if previous == identity:
            if identity is None and self.steam_status.get() == "正在读取 Steam 登录状态…":
                self.steam_status.set("未登录 Steam")
            return

        self.nickname.set(identity.nickname if identity else "")
        if (identity and identity.account_id) != (previous and previous.account_id):
            saved = reconnect.load(dota.STATE / "reconnect", identity.account_id) if identity else None
            self.reconnect_ticket = saved if saved and saved.peer else None
            self.host_ticket = (reconnect.load_host(dota.STATE / "host-reconnect", identity.account_id)
                                if identity else None)
            if identity and self.automatic:
                self.request_history(identity.account_id)
            self.update_history_caption()
            if self.history_view_account is None:
                self.render_history()
        if identity:
            self.steam_button.grid_remove()
            self.steam_status.set(f"SteamID64  {identity.steam_id64}" if identity.nickname
                                  else f"SteamID64  {identity.steam_id64}  ·  等待昵称…")
            self.steam_label.configure(fg="#81dcae" if identity.nickname else SUBTLE)
        else:
            self.steam_button.grid()
            self.steam_status.set("未登录 Steam")
            self.steam_label.configure(fg=SUBTLE)

        if room and room.phase == "lobby":
            if room.local_ready and (not identity or room.local_account != identity.account_id):
                room.set_ready("")
                self.details.set("Steam 账号已变化。请使用当前账号重新准备。")
            if identity and identity.nickname and room.owner and not room.local_ready:
                self.prepare_owner_after_check()

    def request_history(self, account, force=False):
        if account in self.history_pending or (account in self.history_cache and not force):
            return
        self.history_pending.add(account)

        def run():
            try:
                history = player_history.fetch(account)
            except (OSError, ValueError, KeyError, TypeError):
                self.history_results.put((account, None, "战绩暂时无法读取，请稍后刷新。"))
            else:
                status = "" if history else "战绩站没有找到这个 Dota 2 ID。"
                self.history_results.put((account, history, status))

        threading.Thread(target=run, daemon=True).start()

    def request_ladder(self):
        if self.ladder_loading:
            return
        self.ladder_loading = True

        def run():
            try:
                entries = player_history.fetch_ladder()
            except (OSError, ValueError, KeyError, TypeError):
                entries = None
            self.history_results.put((None, entries, ""))

        threading.Thread(target=run, daemon=True).start()

    def poll_history(self, now):
        try:
            account, data, status = self.history_results.get_nowait()
        except Empty:
            pass
        else:
            if account is None:
                self.ladder_loading = False
                self.ladder_error = data is None
                if data is not None:
                    self.ladder = data
                self.next_ladder_poll = now + (60 if data is not None else 30)
                self.update_history_caption()
                self.render_history()
            else:
                self.history_pending.discard(account)
                self.history_cache[account] = data, status
                if self.viewed_account() == account:
                    self.render_history()
        if self.automatic and (self.steam or self.room) and now >= self.next_ladder_poll:
            self.request_ladder()

    def ladder_label(self, account):
        if not account:
            return "—"
        if self.ladder is None:
            if not self.automatic and not self.ladder_loading and not self.ladder_error:
                return "未查询"
            return "天梯暂不可用" if self.ladder_error else "查询中…"
        entry = self.ladder.get(account)
        return entry.label if entry else "暂无天梯分"

    def update_history_caption(self):
        caption = "我的战绩"
        if self.steam:
            caption += f" · {self.ladder_label(self.steam.account_id)}"
        self.history_caption.set(caption)

    def viewed_account(self):
        if self.history_view_account is not None:
            return self.history_view_account
        return self.steam.account_id if self.steam else None

    def refresh_history(self):
        account = self.viewed_account()
        if not account:
            return
        self.request_history(account, force=True)
        self.request_ladder()
        self.render_history()

    def show_history(self, account=None):
        self.history_view_account = account
        account = self.viewed_account()
        if account:
            self.request_history(account)
            if not self.automatic:
                self.request_ladder()
        if not self.history_window or not self.history_window.winfo_exists():
            window = self.history_window = tk.Toplevel(self.root, bg=BG)
            window.geometry("810x650")
            window.minsize(680, 550)
            self.history_body = tk.Frame(window, bg=BG)
            self.history_body.pack(fill="both", expand=True, padx=20, pady=16)
        self.history_window.title(("我的战绩" if self.history_view_account is None else "玩家战绩") + " · 蓝宝石联机平台")
        self.history_window.deiconify()
        self.history_window.lift()
        self.render_history()

    def render_history(self):
        if not self.history_window or not self.history_window.winfo_exists():
            return
        body = self.history_body
        for child in body.winfo_children():
            child.destroy()
        account = self.viewed_account()
        history, status = self.history_cache.get(account, (None, ""))
        header = self._card(body)
        actions = tk.Frame(header, bg=CARD)
        actions.pack(side="right", anchor="n")
        refresh = ttk.Button(actions, text="刷新", command=self.refresh_history)
        refresh.pack(side="left", padx=(0, 6))
        if not account or account in self.history_pending:
            refresh.state(["disabled"])
        if account:
            ttk.Button(actions, text="打开战绩网站",
                       command=lambda: webbrowser.open(player_history.page_url(account))).pack(side="left")
        title = "我的战绩" if self.history_view_account is None else "玩家战绩"
        self._label(header, history.name if history else title, size=18, bold=True).pack(fill="x")
        if account:
            self._label(header, f"Dota 2 ID  {account}", fg=SUBTLE).pack(fill="x")
            self._label(header, f"天梯分  {self.ladder_label(account)}", size=18, bold=True, fg="#f1c675").pack(fill="x")
        if not history:
            message = "登录 Steam 后自动查询战绩。" if self.automatic else "登录 Steam 后点「刷新」查询战绩。"
            if account:
                message = "正在查询蓝宝石战绩…" if account in self.history_pending else status or "点「刷新」查询战绩。"
            self._label(body, message, bg=BG, fg=SUBTLE).pack(fill="x")
            return

        overview = self._card(body)
        stats = (("总场次", history.total if history.total is not None else "—"),
                 ("胜率", history.win_rate), ("KDA", history.kda), ("旧天梯分", history.old_score))
        for index, (label, value) in enumerate(stats):
            overview.columnconfigure(index, weight=1, uniform="summary")
            self._label(overview, str(value), size=16, bold=True).grid(row=0, column=index, sticky="w")
            self._label(overview, label, fg=SUBTLE).grid(row=1, column=index, sticky="w")

        middle = tk.Frame(body, bg=BG)
        middle.pack(fill="x", pady=(0, 12))
        ladder = tk.Frame(middle, bg=CARD, padx=16, pady=10)
        ladder.pack(side="left", fill="both", expand=True, padx=(0, 6))
        self._label(ladder, "天梯", bold=True).pack(fill="x", pady=(0, 5))
        entry = (self.ladder or {}).get(account)
        self._label(ladder, entry.details if entry else self.ladder_label(account), fg=SUBTLE).pack(fill="x")
        heroes = tk.Frame(middle, bg=CARD, padx=16, pady=10)
        heroes.pack(side="left", fill="both", expand=True, padx=(6, 0))
        self._label(heroes, "常用英雄", bold=True).pack(fill="x", pady=(0, 5))
        for hero, games, win_rate, kda in history.heroes:
            self._label(heroes, f"{hero}  ·  {games} 场  ·  {win_rate}  ·  KDA {kda}", fg=SUBTLE).pack(fill="x")

        recent = tk.Frame(body, bg=CARD, padx=16, pady=10)
        recent.pack(fill="both", expand=True)
        self._label(recent, "最近对局", bold=True).pack(fill="x", pady=(0, 5))
        if not history.recent:
            status = "暂无对局" if history.total == 0 else "暂时无法读取对局记录，请稍后刷新。"
            self._label(heroes, status, fg=SUBTLE).pack(fill="x")
            self._label(recent, status, fg=SUBTLE).pack(fill="x")
            return
        headings = ("英雄", "结果", "K / D / A", "时长", "时间")
        table = ttk.Treeview(recent, columns=headings, show="headings", height=5)
        for column, width in zip(headings, (160, 48, 100, 68, 155)):
            table.heading(column, text=column)
            table.column(column, width=width, minwidth=width, anchor="center" if column != "英雄" else "w")
        scroll = ttk.Scrollbar(recent, orient="vertical", command=table.yview)
        table.configure(yscrollcommand=scroll.set)
        table.tag_configure("win", foreground="#81dcae")
        table.tag_configure("loss", foreground="#ff9b9d")
        for row in history.recent:
            table.insert("", "end", values=row, tags=("win" if row[1] == "胜" else "loss",))
        scroll.pack(side="right", fill="y")
        table.pack(side="left", fill="both", expand=True)

    def selected_game(self):
        path = self.game_path.get().strip()
        return Path(path) if path else None

    def set_map_status(self, result):
        self.map_indicator.set(result.message)
        self.map_label.configure(fg="#f1b35f" if result.state in ("outdated", "damaged", "missing") else
                                 "#81dcae" if result.state == "ready" else SUBTLE)
        if self.map_dialog:
            self.map_detail.set(result.message)
            self.map_download_button.configure(state="disabled" if result.state == "ready" else "normal")

    def check_map(self):
        game = self.selected_game()
        if not game or self.busy:
            return
        self.map_indicator.set("正在核对 Steam 工坊版本…")
        if self.map_dialog:
            self.map_detail.set("正在核对 Steam 工坊版本…")

        def done(result):
            if self.selected_game() == game:
                self.set_map_status(result)
                if result.state == "ready":
                    self.prepare_owner_after_check()

        self.work(lambda: workshop.map_status(game, relay_endpoint=self.relay_endpoint), done)

    def prepare_owner_after_check(self):
        room = self.room
        if room and room.owner and room.phase == "lobby" and not room.local_ready and not self.busy:
            self.prepare_room_map(room)

    def manage_map(self):
        if not self.selected_game():
            self.details.set("请先选择 Dota 2 安装目录。")
            return
        self.show_map_dialog(self.map_indicator.get())
        self.check_map()

    def show_map_dialog(self, message):
        if self.map_dialog:
            self.map_detail.set(message)
            self.map_dialog.lift()
            return
        dialog = tk.Toplevel(self.root)
        self.map_dialog = dialog
        dialog.title("蓝宝石地图管理")
        dialog.configure(bg=CARD)
        dialog.resizable(False, False)
        dialog.transient(self.root)
        dialog.protocol("WM_DELETE_WINDOW", self.close_map_dialog)
        dialog.bind("<Escape>", lambda _event: self.close_map_dialog())
        panel = tk.Frame(dialog, bg=CARD, padx=23, pady=18)
        panel.pack(fill="both", expand=True)
        self._label(panel, "蓝宝石公版工坊地图", bold=True, size=15).pack(fill="x", pady=(0, 8))
        self.map_detail.set(message)
        status = self._label(panel, variable=self.map_detail, fg="#f1b35f")
        status.configure(wraplength=425, width=48)
        status.pack(fill="x", pady=(0, 12))
        self.map_progress_bar = ttk.Progressbar(panel, mode="indeterminate")
        actions = tk.Frame(panel, bg=CARD)
        actions.pack(fill="x")
        self.map_download_button = ttk.Button(actions, text="平台下载 / 更新",
                                              style="Accent.TButton", command=self.download_map)
        self.map_download_button.pack(side="left", padx=(0, 8))
        ttk.Button(actions, text="前往 Steam 工坊", command=self.open_workshop).pack(side="left", padx=(0, 8))
        self.map_check_button = ttk.Button(actions, text="重新检查", command=self.check_map)
        self.map_check_button.pack(side="left")
        self.map_close_button = ttk.Button(panel, text="关闭", command=self.close_map_dialog)
        self.map_close_button.pack(anchor="e", pady=(12, 0))

    def close_map_dialog(self):
        if self.map_cancel is not None:
            self.map_cancel.set()
            self.map_detail.set("正在取消平台下载…")
        elif self.map_dialog:
            self.map_dialog.destroy()
            self.map_dialog = None

    def open_workshop(self):
        webbrowser.open(workshop.WORKSHOP_URL)
        self.map_detail.set("请在 Steam 工坊页面订阅或更新地图。Steam 下载完成后，回到这里点「重新检查」。")

    def download_map(self):
        game = self.selected_game()
        if not game or self.busy or self.map_cancel is not None:
            return
        if self.room and (self.room.phase != "lobby" or self.room.local_ready):
            self.map_detail.set("请先取消准备或离开当前对局，再下载地图。")
            return
        cancel = threading.Event()
        self.map_cancel = cancel
        self.map_detail.set("正在准备下载…")
        self.map_progress_bar.pack(fill="x", pady=(12, 0), before=self.map_close_button)
        self.map_progress_bar.start(14)
        self.map_close_button.configure(text="取消下载")
        self.map_download_button.configure(state="disabled")
        self.map_check_button.configure(state="disabled")

        def finish(result=None, error=None):
            self.map_cancel = None
            while not self.workshop_progress.empty():
                self.workshop_progress.get_nowait()
            if self.map_dialog:
                self.map_progress_bar.stop()
                self.map_progress_bar.pack_forget()
                self.map_close_button.configure(text="关闭")
                self.map_download_button.configure(state="normal")
                self.map_check_button.configure(state="normal")
            if result:
                self.set_map_status(result)
                self.details.set("地图已通过版本校验。")
                self.prepare_owner_after_check()
            else:
                self.map_detail.set(str(error) if error else "已取消下载。可重新下载，或前往 Steam 工坊。")
            if self.closing:
                self.root.after_idle(self.close)

        def download():
            return workshop.download_map(game, cancel, self.workshop_progress.put,
                                         relay_endpoint=self.relay_endpoint)

        self.work(download, finish, lambda error: finish(error=error))

    def browse(self):
        selected = filedialog.askdirectory(title="选择 dota 2 beta 安装目录", initialdir=self.game_path.get() or None)
        if selected:
            self.game_path.set(selected)

    def work(self, function, complete, on_error=None):
        self.busy = True

        def run():
            try:
                self.results.put((complete, function(), None))
            except Exception as error:
                self.results.put((on_error, None, error))

        threading.Thread(target=run, daemon=True).start()

    def _save(self):
        self.settings.pop("discoverable", None)
        self.settings.pop("address", None)
        self.settings["dota"] = self.game_path.get().strip()
        try:
            dota.save_settings(self.settings)
        except OSError:
            pass

    def poll_room_list(self, *, manual=False):
        if not self.relay_endpoint:
            return
        try:
            success, rooms = self.directory_results.get_nowait()
        except Empty:
            pass
        else:
            self.directory_pending = False
            self.public_rooms = rooms
            self.relay_status.set("已连接" if success else "暂时无法连接公网中继")
        now = time.monotonic()
        if self.room or self.directory_pending or (not manual and (not self.automatic or now < self.next_directory_poll)):
            return
        if manual:
            self.relay_status.set("正在刷新…")
            self.details.set("正在连接公网大厅。")
        self.next_directory_poll = now + 3
        self.directory_pending = True

        def fetch():
            try:
                rooms = tuple(ListedRoom(**entry) for entry in relay.directory(self.relay_endpoint))
            except (OSError, ValueError, TypeError, KeyError):
                self.directory_results.put((False, ()))
            else:
                self.directory_results.put((True, rooms))

        threading.Thread(target=fetch, daemon=True).start()

    def create(self):
        self.open_public_room(target=int(self.count.get()))

    def join(self, room_code=None):
        self.open_public_room(code=room_code if room_code is not None else self.code.get())

    def open_public_room(self, target=None, code=None):
        if self.room or self.busy:
            return
        if not self.steam or not self.steam.nickname:
            self.details.set("请先登录 Steam，等待昵称同步。")
            return
        if not self.relay_endpoint:
            self.details.set("请配置公网中继服务后再联机。")
            return
        name, account = self.steam.nickname, self.steam.account_id
        request = {"op": "create", "target": target, "name": name} if target is not None else {
            "op": "join", "code": code.strip()}
        self.details.set("正在连接公网房间。")

        def open_room():
            transport = relay.RelaySocket(self.relay_endpoint, request)
            return Room(name, transport, target=target, profile_account=account)

        def done(room):
            if not self.steam or self.steam.account_id != account:
                room.close()
                self.details.set("Steam 账号已切换，请重新进入房间。")
                return
            self.room = room
            self.code.set(room.code)
            self._save()
            if room.owner:
                self.details.set("房间已建立。全员准备后点「开始」，平台测速后选主。")
                self.prepare_room_map(room)
            else:
                self.details.set("正在连接创建房间的玩家。")

        self.work(open_room, done, lambda error: self.details.set(f"无法进入公网房间。{error}"))

    def selected_listed_room(self):
        selection = self.table.selection()
        return self.room_items.get(selection[0]) if selection else None

    def join_selected(self, event=None):
        if self.room or self.busy:
            return
        if event is not None and event.type == tk.EventType.ButtonPress:
            row = self.table.identify_row(event.y)
            listed = self.room_items.get(row)
        else:
            listed = self.selected_listed_room()
        if listed and listed.joinable:
            self.join(listed.code)

    def player_account(self, player):
        member = self.room.members.get(player, {})
        for key in ("profile", "account"):
            account = member.get(key)
            if valid_steam_account(account):
                return account
        return None

    def open_player_row(self, event=None):
        if not self.room:
            return
        if event is None:
            row = next(iter(self.table.selection()), "")
        elif self.table.identify_region(event.x, event.y) == "cell":
            row = self.table.identify_row(event.y)
        else:
            return
        account = self.player_account(row)
        if account:
            self.show_history(account)

    def activate_row(self, _event):
        if self.room:
            self.open_player_row()
        else:
            self.join_selected()

    def _copy(self, value):
        self.root.clipboard_clear()
        self.root.clipboard_append(value)

    def copy_code(self):
        if self.room:
            self._copy(self.room.code)
            self.details.set("房间码已复制。")

    def render_join_command(self):
        room = self.room
        command = ""
        if not room:
            status = "加入房间后，在这里查看进图指令。"
        elif room.phase == "failed":
            status = room.error or "本轮已经结束。"
        elif room.sock.closed:
            status = "公网中继连接已断开。"
        elif room.recovering_until:
            status = "等待本地主机重连。"
        elif room.phase != "ready" or room.host not in room.members:
            status = "等待本地主机就绪。"
        elif room.host == room.id:
            status = "你是本局主机，队员可在各自的客户端复制指令。"
        else:
            try:
                _, password, _, address = dota.connect_args(
                    room.connect_game(fresh=self.refresh_join_proxy), room.game_password)
                command = f"{dota.CLEAR_LOCAL_SERVER_PASSWORD}; password {password}; connect {address}"
                status = command
            except (OSError, ValueError) as error:
                status = str(error)
        self.refresh_join_proxy = False
        if self.join_command_text.get() != status:
            self.join_command_text.set(status)
        self.copy_join_button.state(("!disabled",) if command else ("disabled",))
        return command

    def copy_join_command(self):
        command = self.render_join_command()
        if not command:
            return
        room = self.room
        game = self.checked_game
        self._copy(command)
        self.details.set("进图指令已复制。请在本机 Dota 2 控制台粘贴并按回车，保持蓝宝石打开。")
        if self.launch:
            if self.launch.room is room and self.launch.round == room.round:
                self.watch_join(self.launch.log, room.round, room=room, manual=True)
            return
        if not game or self.busy or room.round == self.joined_round:
            return
        if not dota.dota_running():
            self.details.set("进图指令已复制。请打开 Dota 2，在主菜单打开控制台并粘贴。")
            return
        try:
            if dota.active_steam_account(require_running=True) != room.local_account:
                raise ValueError("请使用准备时的 Steam 账号进图。")
            log = dota.GameLog(game)
            hwnd = dota.dota_window.game_window(game / "game/bin/win64/dota2.exe")
            log.running_pid = dota.dota_window.process_id(hwnd)
            if log.current_game_in_progress(dota.dota_window.process_started(log.running_pid)):
                raise ValueError("Dota 2 还在其他对局。请回到主菜单再复制。")
            log.connect_address = command.rsplit(" ", 1)[1].encode("ascii")
        except (OSError, ValueError, tk.TclError) as error:
            self.details.set(str(error))
            return
        self.watch_join(log, room.round, room=room, manual=True)

    def discard_host_roster(self):
        if self.host_roster_file:
            try:
                self.host_roster_file.unlink(missing_ok=True)
            except OSError:
                pass
            self.host_roster_file = None

    def leave(self, message="已离开房间。", keep_match=False):
        room = self.room
        preserve_host = (room and room.phase == "ready" and room.host == room.id
                         and room.host_recovery and room.match_state not in MATCH_ENDED)
        if not preserve_host:
            self.discard_host_roster()
        if self.dispatch_cancel:
            self.dispatch_cancel.set()
        if self.reconnect_cancel:
            self.reconnect_cancel.set()
        if room:
            if keep_match and not room.sock.closed:
                room.detached = True
                self.detached_room = room
            else:
                room.close()
            if not keep_match and not preserve_host:
                self.forget_reconnect(room.round)
        self.room = None
        self.auto_round = ""
        if keep_match and not room.sock.closed and self.launch and self.launch.room is room and not self.launch.host:
            self.launch = replace(self.launch, room=None)
        else:
            self.launch = None
        if not keep_match:
            self.close_reconnect_relay()
            self.joined_round = ""
            self.joined_log = None
        self.code.set("")
        self.details.set(message)

    def leave_disconnected(self, message, keep_match=False):
        self.leave(message, keep_match)
        self.root.after_idle(lambda: messagebox.showwarning("房间已断开", message, parent=self.root))

    def forget_reconnect(self, round_id):
        host_ticket = self.host_ticket
        if host_ticket and host_ticket.round_id == round_id:
            self.clear_host_ticket(host_ticket)
        ticket = self.reconnect_ticket
        if ticket and ticket.round_id == round_id:
            try:
                reconnect.forget(dota.STATE / "reconnect", ticket.account)
            except OSError:
                pass
            self.reconnect_ticket = None

    def clear_host_ticket(self, ticket):
        try:
            reconnect.forget(dota.STATE / "host-reconnect", ticket.account)
        except OSError:
            pass
        if self.host_ticket == ticket:
            self.host_ticket = None

    def available_host_reconnect(self):
        ticket = self.host_ticket
        return (ticket if ticket and not self.room and self.steam and self.relay_endpoint
                and self.steam.account_id == ticket.account else None)

    def reconnect_host(self, ticket):
        self.details.set("正在确认原 Dota 2 主机并重新连接公网房间。")
        name = self.steam.nickname

        def done(result):
            if not self.steam or self.steam.account_id != ticket.account:
                if result[0]:
                    result[0].close()
                return
            room, log = result
            if not room:
                self.clear_host_ticket(ticket)
                self.details.set("原 Dota 2 对局已关闭。房间已返回准备。")
                return
            self.room = room
            self.code.set(room.code)
            self.checked_game = log.game
            self.auto_round = room.round
            self.host_roster_file = log.game / "game/dota/scripts/thd_platform" / f"roster_{room.round}.txt"
            self.details.set("本地主机已恢复。队友可以重连本局。")

        self.work(lambda: reconnect.restore_host(self.relay_endpoint, ticket, name), done,
                  lambda error: self.details.set(str(error)))

    def finish_detached_match(self, round_id):
        self.forget_reconnect(round_id)
        self.close_reconnect_relay()
        self.joined_round = ""
        self.joined_log = None
        self.details.set(MATCH_ENDED["finished"])

    def close_reconnect_relay(self):
        if self.reconnect_relay:
            self.reconnect_relay.close()
            self.reconnect_relay = None

    def ready(self):
        room = self.room
        if not room:
            self.join_selected()
            return
        if self.busy:
            return
        if room.owner and (room.phase == "failed" or
                           room.phase == "ready" and room.match_state != "playing" and not room.host_recovery):
            self.discard_host_roster()
            self.forget_reconnect(room.round)
            room.reset()
            self.launch = None
            self.details.set("房间已重置。所有玩家可以重新准备。")
            self.prepare_room_map(room)
            return
        if room.phase != "lobby":
            return
        if room.owner:
            room.start()
            return
        if room.local_ready:
            room.set_ready("")
            self.details.set("已取消准备。")
            return
        self.prepare_room_map(room)

    def prepare_room_map(self, room):
        if not self.selected_game():
            self.details.set("请先选择 Dota 2 安装目录。")
            return
        path = self.selected_game()
        self._save()
        self.details.set("正在检查地图版本。首次准备还需创建联机地图副本。")

        def prepare():
            result = workshop.map_status(path, relay_endpoint=self.relay_endpoint)
            if result.state != "ready":
                return result, None, ""
            account = dota.active_steam_account(require_running=True)
            return result, dota.prepare_game(path, result.source), account

        def done(prepared):
            if self.selected_game() != path or self.room is not room or room.phase != "lobby":
                return
            result, fingerprint, account = prepared
            self.set_map_status(result)
            if not fingerprint:
                self.details.set(result.message)
                self.show_map_dialog(result.message)
                return
            if not self.steam or account != self.steam.account_id:
                self.details.set("Steam 账号已变化。请等待同步后重新准备。")
                return
            self.checked_game = path
            room.set_ready(fingerprint, account)
            self.details.set("请先回到 Dota 2 主菜单。全员准备后可开始。" if room.owner else
                             "已准备。请让 Dota 2 停在主菜单，房主开始后将自动加入。")

        self.work(prepare, done)

    def retry(self):
        room = self.room
        if not room or self.launch or self.busy:
            return
        is_host = room.host == room.id
        if room.phase != ("starting" if is_host else "ready"):
            return
        self.start_game(room)

    def remember_reconnect(self, room):
        if room.round == self.reconnect_recorded_round:
            return
        ticket = reconnect.Ticket.from_room(room)
        if ticket:
            self.reconnect_recorded_round = room.round
            self.save_reconnect(ticket)

    def save_reconnect(self, ticket):
        self.reconnect_ticket = ticket
        try:
            reconnect.save(dota.STATE / "reconnect", ticket)
        except OSError:
            self.details.set("无法保存对局记录。本次保持客户端运行时仍可重试。")

    def available_reconnect(self):
        ticket = self.reconnect_ticket
        room = self.room
        if (not ticket or not self.steam or self.steam.account_id != ticket.account or self.joined_log
                or room and room.recovering_until):
            return None
        if room and (room.round != ticket.round_id or room.phase not in ("ready", "disconnected")
                     or room.phase == "ready" and not ticket.joined):
            return None
        return ticket

    def reconnect_game(self):
        if host_ticket := self.available_host_reconnect():
            if not self.busy and not self.launch:
                self.reconnect_host(host_ticket)
            return
        ticket = self.available_reconnect()
        if self.busy or self.launch or not ticket:
            return
        game = self.selected_game()
        if not game:
            self.details.set("请先选择这场对局使用的 Dota 2 安装目录。")
            return
        self.details.set("正在确认保存的 Dota 2 对局…")
        cancelled = self.reconnect_cancel = threading.Event()

        def connect():
            if not dota.prepared_for_reconnect(game, ticket.fingerprint):
                raise ValueError("这场对局的蓝宝石地图副本已变更或丢失，无法使用原版本重连。")
            if dota.active_steam_account(require_running=True) != ticket.account:
                raise ValueError("请用原对局的 Steam 账号重连。")
            link, address, password = reconnect.confirm_public(self.relay_endpoint, ticket, cancelled)
            try:
                return link, dota.dispatch_game(game, dota.connect_args(address, password), False, cancelled)
            except Exception:
                link.close()
                raise

        def done(result=None, error=None):
            self.reconnect_cancel = None
            if cancelled.is_set() or (self.room and (self.room.round != ticket.round_id
                                                     or self.room.phase not in ("ready", "disconnected"))):
                if result:
                    result[0].close()
                return
            if error:
                self.details.set(str(error))
                return
            self.joined_log = None
            self.close_reconnect_relay()
            self.reconnect_relay, log = result
            self.watch_join(log, ticket.round_id, ticket=ticket)

        self.work(connect, done, lambda error: done(error=error))

    def start_game(self, room):
        is_host = room.host == room.id
        expected_phase = "starting" if is_host else "ready"
        if room.phase != expected_phase or room.recovering_until:
            return
        self.auto_round = room.round
        if not self.checked_game or room.host not in room.members:
            self.details.set("本机地图或房间地址不可用。")
            return
        round_id = room.round
        game = self.checked_game
        roster = room.waiting_roster if is_host else ()
        expected_account = room.local_account
        self.details.set("正在准备 Dota 2 本地主机。" if is_host else "正在进入 Dota 2 房间。")
        cancelled = threading.Event()
        self.dispatch_cancel = cancelled

        def launch():
            if dota.active_steam_account(require_running=True) != expected_account:
                raise ValueError("Steam 账号已切换。请使用准备时的账号后重试。")
            args = (dota.host_args(room.target, room.game_password, f"sapphire_{round_id}") if is_host
                    else dota.connect_args(room.connect_game(), room.game_password))
            roster_file = dota.write_waiting_roster(game, round_id, roster) if is_host else None
            try:
                return dota.dispatch_game(game, args, is_host, cancelled), roster_file
            except Exception:
                if roster_file:
                    roster_file.unlink(missing_ok=True)
                raise

        def done(result):
            log, roster_file = result
            self.dispatch_cancel = None
            if self.room is not room or room.round != round_id or room.phase != expected_phase:
                if roster_file:
                    roster_file.unlink(missing_ok=True)
                return
            self.host_roster_file = roster_file
            self.joined_log = None
            if is_host:
                self.launch = Launch(room, round_id, True, log, time.monotonic() + 130)
                self.details.set("等待 Dota 2 本地主机完成加载。")
            else:
                self.watch_join(log, round_id, room=room)

        def failed(error):
            self.dispatch_cancel = None
            if self.room is room and room.round == round_id and room.phase == expected_phase:
                self.details.set(str(error))

        self.work(launch, done, failed)

    def watch_join(self, log, round_id, room=None, ticket=None, *, manual=False):
        timeout = 90 if manual or log.live_log_expected else 25
        self.launch = Launch(room, round_id, False, log, time.monotonic() + timeout, ticket, manual)
        if not manual:
            self.details.set("正在重连 Dota 2 对局。" if ticket and ticket.joined else "正在连接本场 Dota 2 对局。")

    def join_retry_label(self, ticket):
        if ticket and ticket.joined:
            return "重连本局" if self.room else "重连上一局"
        return "重试进入 Dota 2" if self.room and self.room.phase == "ready" else "继续进入对局"

    def poll_game(self):
        job = self.launch
        room = self.room
        if not job:
            return
        if job.room is not None and (room is not job.room or room.round != job.round
                                     or room.phase in ("failed", "disconnected")):
            self.launch = None
            return
        if job.ticket and room and (room.round != job.round or room.phase not in ("ready", "disconnected")):
            self.launch = None
            return
        if job.host and job.log.host_ready():
            self.launch = None
            job.log.monitor_host()
            room.sock.serve_game(dota.GAME_PORT)
            room.finish_host(True, is_active=job.log.host_active, status=job.log.host_status,
                             players=lambda: job.log.connected_accounts)
            try:
                if ticket := reconnect.HostTicket.from_room(room, job.log):
                    self.host_ticket = ticket
                    reconnect.save(dota.STATE / "host-reconnect", ticket)
            except (OSError, ValueError):
                self.details.set("主机已启动，但无法保存主机重连记录。")
                return
            self.details.set("主机已启动，正在等待队友进入蓝宝石地图。")
        elif not job.host and (job.log.client_joined() or room and room.round == job.round
                               and room.connected_accounts is not None
                               and room.local_account in room.connected_accounts):
            self.launch = None
            if job.room is None and room is None and job.log.client_finished():
                self.finish_detached_match(job.round)
                return
            self.joined_round = job.round
            job.log.monitor_client()
            job.log.observed.clear()
            self.joined_log = job.log
            ticket = job.ticket or self.reconnect_ticket
            if ticket and ticket.round_id != job.round:
                ticket = None
            self.details.set("已重新进入蓝宝石对局。" if ticket and ticket.joined else "已进入蓝宝石地图。")
            if ticket and not ticket.joined:
                self.save_reconnect(replace(ticket, joined=True))
        elif not job.host and job.log.client_failed():
            self.launch = None
            self.refresh_join_proxy = job.room is not None
            if job.ticket:
                self.close_reconnect_relay()
            label = self.join_retry_label(job.ticket)
            if job.manual:
                if job.log.dashboard_failed():
                    self.details.set(f"如仍黑屏，在 Dota 2 控制台执行 {dota.RETURN_TO_DASHBOARD}")
                else:
                    self.details.set("Dota 2 连接失败。回到主菜单后，可重新复制进图指令。")
            else:
                self.recover_failed_connection(job.log, f"Dota 2 连接失败。可点击「{label}」再试。", label)
        elif time.monotonic() >= job.deadline:
            self.launch = None
            if job.host:
                room.finish_host(False, "未能确认 Dota 2 主机已完成 Steam 认证，请重新匹配。")
            else:
                self.refresh_join_proxy = job.room is not None
                if job.ticket:
                    self.close_reconnect_relay()
                label = self.join_retry_label(job.ticket)
                if job.manual:
                    self.details.set("暂未确认进入地图。若仍未入场，可重新复制进图指令。")
                elif job.log.connect_address and not job.log.client_connect_started():
                    self.details.set(f"还未确认进入地图。请让 Dota 2 停在主菜单，点击「{label}」重试。")
                else:
                    self.details.set(f"平台未确认进入地图。若仍未入场，请点「{label}」。")
        elif job.host and job.log.host_map_loaded():
            self.details.set("地图已加载，正在等待 Dota 2 主机完成 Steam 服务器认证…")

    def recover_failed_connection(self, log, message, label):
        self.details.set(message)
        cancelled = self.reconnect_cancel = threading.Event()

        def finished(error=None):
            self.reconnect_cancel = None
            if error and not cancelled.is_set():
                self.details.set(f"Dota 2 连接失败。若画面仍为黑屏，请先退出 Dota 2，再点「{label}」。")

        self.work(lambda: dota.clear_connect_password(log.game, log, cancelled),
                  lambda _: finished(), finished)

    def render_room_list(self):
        listed = sorted(self.public_rooms, key=lambda item: (item.owner.casefold(), item.id))
        items = {f"room-{item.id}": item for item in listed}
        if items != self.room_items:
            previous = self.table.get_children()
            for key in previous:
                if key not in items:
                    self.table.delete(key)
            for index, (key, item) in enumerate(items.items()):
                values = (f"{item.owner} 的房间", f"{item.players} / {item.capacity}", item.status, "")
                tag = ("room_playing" if item.phase == "ready" else "room_preparing" if item.preparing else
                       "room_open" if item.joinable else "room_closed")
                tags = (tag,)
                if self.table.exists(key):
                    if self.table.item(key, "values") != values:
                        self.table.item(key, values=values, tags=tags)
                    if self.table.index(key) != index:
                        self.table.move(key, "", index)
                else:
                    self.table.insert("", index, iid=key, values=values, tags=tags)
            self.room_items = items
        self.summary.set(f"公网大厅  ·  {len(items)} 间房")
        if self.relay_status.get() == "已连接":
            info = ("双击可加入的房间，也可以输入房间码。" if items else "暂未发现房间。可以创建房间，或输入房间码。")
            if self.details.get() in ("正在连接公网大厅。", "已离开房间。",
                                      "双击可加入的房间，也可以输入房间码。",
                                      "暂未发现房间。可以创建房间，或输入房间码。"):
                self.details.set(info)

    def render(self):
        room = self.room
        has_room = room is not None
        phase = room.phase if room else ""
        mode = "players" if room else "rooms"
        if mode != self.table_mode:
            self.table_mode = mode
            self.rows = None
            self.room_items = {}
            self.table.delete(*self.table.get_children())
            headings = ("玩家", "状态", "网络测评") if room else ("房间", "人数", "状态")
            for key, title in zip(("name", "status", "network"), headings):
                self.table.heading(key, text=title, anchor="w")
            if room:
                self.table.configure(displaycolumns=("name", "rating", "status", "network"))
                self.refresh_rooms.pack_forget()
                self.player_hint.pack(side="right")
            else:
                self.table.configure(displaycolumns=("name", "status", "network"))
                self.player_hint.pack_forget()
                self.refresh_rooms.pack(side="right")
        rows = {}
        if room:
            status = ("等待主机重连" if room.recovering_until else
                      "游戏进行中" if room.match_state == "playing" else PHASES[phase])
            if room.recovering_until:
                status += f" {max(0, int(room.recovering_until - time.monotonic() + 0.999))} 秒"
            path = ("UDP 已连通" if room.sock.udp_registered else "UDP 连接中") if room.sock.uses_udp else "WSS 转发"
            self.summary.set(f"{status}  ·  {len(room.members)} / {room.target or '—'}  ·  {path}")
            for player, member in room.members.items():
                name = member["name"] + ("  （你）" if player == room.id else "")
                state = "已准备" if member["ready"] else "未准备"
                if room.host == player:
                    state = "本地主机"
                stat = room.scores.get(player)
                network = f"最差延迟 {stat[1]:.0f} ms · 未响应 {stat[0]}/12" if stat else "—"
                rows[player] = (name, state, network, self.ladder_label(self.player_account(player)))
        if room and self.rows != rows:
            previous = self.rows or {}
            for player in previous.keys() - rows.keys():
                self.table.delete(player)
            for player, values in rows.items():
                if player not in previous:
                    self.table.insert("", "end", iid=player, values=values)
                elif previous[player] != values:
                    self.table.item(player, values=values)
            self.rows = rows
        elif not room:
            self.render_room_list()
        can_enter = not (has_room or self.busy) and bool(self.relay_endpoint and self.steam and self.steam.nickname)
        self.create_button.configure(state="normal" if can_enter else "disabled")
        self.refresh_rooms.configure(state="normal" if self.relay_endpoint and not room and not self.directory_pending
                                     else "disabled")
        self.join_button.configure(state="normal" if can_enter else "disabled")
        self.copy_button.configure(state="normal" if has_room else "disabled")
        self.leave_button.configure(state="normal" if has_room else "disabled")
        is_host = has_room and room.host == room.id
        redo = has_room and room.owner and (phase == "failed" or phase == "ready"
                                           and room.match_state != "playing" and not room.host_recovery)
        if not room:
            action = "加入选中房间"
            selected = self.selected_listed_room()
            available = can_enter and bool(selected and selected.joinable)
        elif room.owner:
            action = "返回准备" if redo else "开始"
            available = redo or room.can_start
        else:
            action = "取消准备" if room and room.local_ready else "准备"
            available = phase == "lobby" and bool(self.steam and self.steam.nickname)
        self.ready_button.configure(text=action, state="normal" if available and not self.busy else "disabled")
        can_launch = ((phase == "starting" and is_host)
                      or (phase == "ready" and not is_host and not room.recovering_until))
        ticket = self.available_reconnect()
        host_ticket = self.available_host_reconnect()
        show_reconnect = bool((host_ticket or ticket) and not self.launch)
        show_retry = (can_launch and not show_reconnect and room.round == self.auto_round
                      and room.round != self.joined_round and not self.launch and not self.busy)
        if show_retry and not self.retry_button.winfo_manager():
            self.retry_button.pack(side="left")
        elif not show_retry and self.retry_button.winfo_manager():
            self.retry_button.pack_forget()
        self.retry_button.configure(text="重试建立主机" if is_host else "重试进入 Dota 2")
        self.render_join_command()
        if show_reconnect:
            if not self.reconnect_button.winfo_manager():
                self.reconnect_button.pack(side="left", padx=(0, 8))
            label = "恢复本地主机" if host_ticket else self.join_retry_label(ticket)
            self.reconnect_button.configure(text=label, state="disabled" if self.busy else "normal")
        elif self.reconnect_button.winfo_manager():
            self.reconnect_button.pack_forget()
        if room and (phase, room.error) != self.rendered_phase:
            previous_phase, previous_error = self.rendered_phase or ("", "")
            self.rendered_phase = (phase, room.error)
            if room.error:
                self.details.set(room.error)
            elif (phase == "lobby" and not room.owner
                  and (previous_phase != phase or self.details.get() == previous_error)):
                self.details.set("已准备，等待房主开始。" if room.local_ready else
                                 "已加入房间。点击「准备」，然后等待房主开始。")
            elif phase == "probe":
                path = "UDP 中继" if room.sock.uses_udp else "WSS 中继"
                self.details.set(f"正在测量经 {path} 的双向延迟、未响应次数和抖动。")
            elif phase == "starting" and not is_host:
                self.details.set("正在等待本地主机完成地图加载。")
        elif not room:
            self.rendered_phase = None

    def tick(self):
        try:
            complete, result, error = self.results.get_nowait()
        except Empty:
            pass
        else:
            self.busy = False
            if error and not complete:
                self.details.set(str(error))
            elif error:
                complete(error)
            elif complete:
                complete(result)
        if self.map_dialog and self.map_cancel and not self.map_cancel.is_set():
            try:
                self.map_detail.set(self.workshop_progress.get_nowait())
            except Empty:
                pass
        if self.room:
            room = self.room
            previous_round = room.round
            previous_phase = room.phase
            room.tick()
            if previous_phase == "probe" and room.phase != "probe":
                self.record_network_probe(room, previous_round)
            if room.match_state == "finished":
                self.leave(MATCH_ENDED["finished"])
            elif room.match_state == "abandoned":
                self.leave_disconnected(MATCH_ENDED["abandoned"])
            elif room.phase == "disconnected":
                keep_match = (previous_phase == "ready" and room.host in room.members
                              and (room.sock.closed or not room.coordinator_is_host()))
                reason = room.error or "与房间的连接已中断。"
                self.leave_disconnected(f"{reason}\n已返回大厅。", keep_match)
            else:
                if previous_round and room.phase == "lobby":
                    self.discard_host_roster()
                    self.forget_reconnect(previous_round)
                    self.close_reconnect_relay()
                    self.joined_round = ""
                    self.joined_log = self.launch = None
                    self.details.set("本局已中止，可以重新准备。")
                    self.prepare_owner_after_check()
                self.remember_reconnect(room)
                if self.dispatch_cancel and (room.phase in ("failed", "lobby") or room.recovering_until):
                    self.dispatch_cancel.set()
                if not self.busy and not self.launch and room.round and self.auto_round != room.round:
                    self.start_game(room)
        if self.detached_room:
            detached = self.detached_room
            detached.tick()
            if detached.match_state in MATCH_ENDED:
                detached.close()
                self.detached_room = None
            elif detached.sock.closed:
                self.detached_room = None
        if (self.launch or self.joined_log) and not self.busy and time.monotonic() >= self.next_log_poll:
            self.next_log_poll = time.monotonic() + 0.5
            if self.launch:
                self.poll_game()
            elif self.room is None and self.joined_log.client_finished():
                self.finish_detached_match(self.joined_round)
            elif (self.joined_log.client_left() or not self.joined_log.live_log_expected and self.room
                  and self.room.round == self.joined_round and self.room.connected_accounts is not None
                  and self.room.local_account not in self.room.connected_accounts):
                log, self.joined_log = self.joined_log, None
                self.refresh_join_proxy = self.room is not None
                self.close_reconnect_relay()
                label = self.join_retry_label(self.available_reconnect())
                self.recover_failed_connection(log, f"Dota 2 已离开对局。主机仍在时，可以点击「{label}」。", label)
        now = time.monotonic()
        self.poll_steam(now)
        self.poll_history(now)
        if self.poll_update():
            return
        self.poll_room_list()
        self.render()
        self.root.after(25, self.tick)

    def record_network_probe(self, room, round_id):
        destination = os.environ.get("SAPPHIRE_NETWORK_REPORT")
        if not destination:
            return
        peers = {}
        for peer in room.members.keys() - {room.id}:
            samples = room.samples.get(peer, {})
            peers[peer] = [round(samples[index], 1) if index in samples else None for index in range(PROBE_COUNT)]
        report = {"round": round_id, "peer": room.id, "transport": "UDP" if room.sock.uses_udp else "WSS",
                  "sent": room.probe_index, "rtt_ms": peers}
        try:
            with Path(destination).open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(report) + "\n")
        except OSError:
            pass

    def close(self):
        if not self.room or self.room.host != self.room.id or self.room.phase != "ready":
            self.discard_host_roster()
        if self.dispatch_cancel:
            self.dispatch_cancel.set()
        if self.reconnect_cancel:
            self.reconnect_cancel.set()
        if self.map_cancel is not None:
            self.closing = True
            self.map_cancel.set()
            self.details.set("正在取消地图下载并关闭客户端…")
            return
        self._save()
        if self.room:
            self.room.close()
        if self.detached_room:
            self.detached_room.close()
        self.close_reconnect_relay()
        self.root.destroy()


if __name__ == "__main__":
    if "--self-test" in sys.argv:
        from selftest import run
        run()
    elif "--install" in sys.argv or Path(sys.executable).stem == "SapphireSetup":
        from setup_client import install
        install()
    else:
        root = tk.Tk()
        root.withdraw()
        # The updater waits for the first usable window, including this local notice.
        root.after_idle(client_update.mark_startup)
        choice = privacy_notice.choose(root)
        if choice is None:
            root.destroy()
        else:
            App(root, automatic=choice)
            root.deiconify()
            root.mainloop()
