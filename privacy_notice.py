"""Local privacy notice and the user's optional network preference."""

import json
from tkinter import messagebox, scrolledtext
import tkinter as tk

import dota


def load_choice():
    """None means no valid decision yet. Never interpret a string as consent."""
    try:
        value = json.loads((dota.STATE / "privacy.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if isinstance(value, dict) and isinstance(value.get("automatic"), bool):
        return value["automatic"]
    return None


def save_choice(automatic):
    dota.STATE.mkdir(parents=True, exist_ok=True)
    path = dota.STATE / "privacy.json"
    path.write_text(json.dumps({"automatic": automatic}), encoding="utf-8")


def choose(root, *, install_dir=None, settings=False):
    """Show the bundled policy. Only an explicit save can enable background requests."""
    previous = load_choice()
    if previous is not None and not settings and install_dir is None:
        return previous
    try:
        policy = (dota.ASSETS / "PRIVACY.md").read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as error:
        messagebox.showerror("隐私设置", f"无法读取隐私政策，请使用完整的客户端。\n{error}", parent=root)
        return None

    window = tk.Toplevel(root, bg="#141f35", padx=20, pady=16)
    window.title("蓝宝石联机平台 · 隐私设置")
    window.iconbitmap(str(dota.APP_ICON))
    if settings:
        window.transient(root)
    font = ("Microsoft YaHei UI", 10)
    colors = dict(bg="#141f35", fg="#eef4ff")
    automatic = tk.BooleanVar(window, value=previous is True)
    result = None

    def confirm():
        nonlocal result
        try:
            save_choice(automatic.get())
        except OSError as error:
            messagebox.showerror("隐私设置", f"无法保存选择。\n{error}", parent=window)
            return
        result = automatic.get()
        window.destroy()

    if install_dir is not None:
        tk.Label(window, text=f"将为当前用户安装客户端，创建桌面和开始菜单快捷方式及卸载项。\n{install_dir}",
                 font=font, justify="left", wraplength=620, **colors).pack(anchor="w", pady=(0, 10))
    buttons = tk.Frame(window, bg=colors["bg"])
    buttons.pack(side="bottom", fill="x", pady=(10, 0))
    label = "安装" if install_dir is not None else ("保存" if settings else "继续")
    tk.Button(buttons, text=label, width=10, font=font, command=confirm).pack(side="right")
    tk.Button(buttons, text="取消", width=10, font=font, command=window.destroy).pack(side="right", padx=8)
    tk.Label(window, text="关闭后仍可手动联网。已发出的请求和已加入的房间不受影响。可在主界面更改设置。",
             font=font, justify="left", wraplength=620, **colors).pack(side="bottom", anchor="w")
    tk.Checkbutton(window, text="允许自动联网查询战绩、天梯、工坊版本、客户端更新和大厅",
                   variable=automatic, anchor="w", font=font, selectcolor="#233653", **colors
                   ).pack(side="bottom", anchor="w", pady=(12, 2))
    text = scrolledtext.ScrolledText(window, width=68, height=16, font=font, wrap="char",
                                    bg="#0c1324", fg="#eef4ff", padx=12, pady=10, relief="flat")
    text.insert("1.0", policy)
    text.configure(state="disabled")
    text.pack(fill="both", expand=True)
    window.bind("<Escape>", lambda _event: window.destroy())
    window.grab_set()
    root.wait_window(window)
    return result
