"""Per-user Windows installer for the self-contained launcher."""

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tkinter as tk
from tkinter import messagebox
import winreg

from dota import APP_ICON, NO_WINDOW, STATE
from client_update import VERSION
import privacy_notice

TITLE = "蓝宝石联机平台"
APP_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\THDSapphire"
INSTALL_DIR = Path(os.environ["LOCALAPPDATA"]) / "Programs" / "THDSapphire"
SHORTCUT = Path(os.environ["APPDATA"]) / "Microsoft/Windows/Start Menu/Programs" / f"{TITLE}.lnk"
POWERSHELL = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"


def install_files():
    INSTALL_DIR.mkdir(parents=True, exist_ok=True)
    binary = INSTALL_DIR / "Sapphire.exe"
    staged = binary.with_suffix(".tmp")
    try:
        shutil.copy2(sys.executable, staged)
        staged.replace(binary)
    finally:
        staged.unlink(missing_ok=True)

    shortcut_env = {**os.environ, "SAPPHIRE_SHORTCUT": str(SHORTCUT), "SAPPHIRE_EXE": str(binary),
                    "SAPPHIRE_SHORTCUT_NAME": SHORTCUT.name}
    subprocess.run(
        [str(POWERSHELL), "-NoProfile", "-Command",
         "$ErrorActionPreference = 'Stop'; $shell = New-Object -ComObject WScript.Shell; "
         "$desktop = [Environment]::GetFolderPath('DesktopDirectory'); "
         "$paths = @($env:SAPPHIRE_SHORTCUT, (Join-Path $desktop $env:SAPPHIRE_SHORTCUT_NAME)); "
         "foreach ($path in $paths) { "
         "$shortcut = $shell.CreateShortcut($path); $shortcut.TargetPath = $env:SAPPHIRE_EXE; "
         "$shortcut.WorkingDirectory = Split-Path -Parent $env:SAPPHIRE_EXE; "
         "$shortcut.IconLocation = $env:SAPPHIRE_EXE + ',0'; "
         "$shortcut.Description = '蓝宝石联机平台'; $shortcut.Save() }"],
        check=True, creationflags=NO_WINDOW, timeout=15, env=shortcut_env,
    )

    # Run from user settings so the program directory can be removed during uninstall.
    STATE.mkdir(parents=True, exist_ok=True)
    uninstall = STATE / "uninstall.ps1"
    uninstall.write_text(
        """
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Windows.Forms
$answer = [System.Windows.Forms.MessageBox]::Show(
    'Uninstall the Sapphire client?', 'Sapphire', 'YesNo', 'Question')
if ($answer -ne 'Yes') { exit }
$installDir = Join-Path $env:LOCALAPPDATA 'Programs/THDSapphire'
$exe = Join-Path $installDir 'Sapphire.exe'
try {
    if (Test-Path -LiteralPath $exe) { Remove-Item -LiteralPath $exe }
    $shortcut = Join-Path $env:APPDATA 'Microsoft/Windows/Start Menu/Programs/蓝宝石联机平台.lnk'
    $desktop = Join-Path ([Environment]::GetFolderPath('DesktopDirectory')) '蓝宝石联机平台.lnk'
    $shell = New-Object -ComObject WScript.Shell
    foreach ($path in @($shortcut, $desktop)) {
        if ((Test-Path -LiteralPath $path) -and $shell.CreateShortcut($path).TargetPath -eq $exe) {
            Remove-Item -LiteralPath $path
        }
    }
    $key = 'HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\THDSapphire'
    if (Test-Path -LiteralPath $key) { Remove-Item -LiteralPath $key }
    if ((Test-Path -LiteralPath $installDir) -and -not (Get-ChildItem -LiteralPath $installDir -Force)) {
        Remove-Item -LiteralPath $installDir
    }
} catch {
    [void][System.Windows.Forms.MessageBox]::Show($_.Exception.Message, 'Sapphire')
    exit 1
}
""".replace("\\\\", "\\"),
        encoding="utf-8-sig",
    )
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, APP_KEY) as key:
        for name, value in {
            "DisplayName": TITLE, "DisplayVersion": VERSION, "Publisher": "蓝宝石",
            "DisplayIcon": str(binary), "InstallLocation": str(INSTALL_DIR),
            "UninstallString": f'"{POWERSHELL}" -NoProfile -File "{uninstall}"',
        }.items():
            winreg.SetValueEx(key, name, 0, winreg.REG_SZ, value)
        for name in ("NoModify", "NoRepair"):
            winreg.SetValueEx(key, name, 0, winreg.REG_DWORD, 1)
    return binary


def install():
    root = tk.Tk()
    root.iconbitmap(default=str(APP_ICON))
    root.withdraw()
    try:
        if not getattr(sys, "frozen", False):
            messagebox.showerror(TITLE, "请运行发布目录里的 SapphireSetup.exe。")
            return
        if privacy_notice.choose(root, install_dir=INSTALL_DIR) is None:
            return
        try:
            binary = install_files()
        except (OSError, subprocess.SubprocessError) as error:
            messagebox.showerror(TITLE, f"安装失败。请先关闭正在运行的蓝宝石客户端。\n\n{error}")
            return
        if messagebox.askyesno(TITLE, "安装完成。现在打开蓝宝石联机平台？"):
            subprocess.Popen([str(binary)], cwd=binary.parent,
                             env={**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"})
    finally:
        root.destroy()
