"""Bits of Windows the app needs: its own window, file pickers, showing a file in Explorer.
Works from WSL too, where Windows programs can be started directly."""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

from ..util import log, to_windows_path

_PS = "/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"
_FILTER = "Audio|*.mp3;*.flac;*.wav;*.aiff;*.aif;*.m4a;*.mp4;*.ogg;*.opus;*.alac;*.aac"


def _powershell() -> str | None:
    return shutil.which("powershell.exe") or (_PS if Path(_PS).exists() else None)


def _run(script: str, timeout: float | None = 60) -> str:
    exe = _powershell()
    if not exe:
        raise RuntimeError("Windows isn't reachable from here.")
    script = "[Console]::OutputEncoding=[Text.Encoding]::UTF8; " + script
    flags = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
    p = subprocess.run([exe, "-NoProfile", "-STA", "-Command", script], stdin=subprocess.DEVNULL,
                       capture_output=True, timeout=timeout, **flags)
    if p.returncode != 0:
        raise RuntimeError(p.stderr.decode("utf-8", "replace").strip()[-300:] or "PowerShell failed")
    return p.stdout.decode("utf-8", "replace").strip()


def _quote(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def open_window(url: str) -> None:
    """An Edge window without tabs or address bar; any browser if Edge is missing."""
    q = _quote(url)
    try:
        _run(f"try {{ Start-Process msedge -ArgumentList ('--app=' + {q}),'--window-size=1480,940' -ErrorAction Stop }} "
             f"catch {{ Start-Process {q} }}")
    except Exception as e:  # noqa: BLE001
        log.info("Open this address in your browser: %s (%s)", url, e)


def pick(kind: str) -> list[str]:
    """Show a Windows file or folder dialog. Empty list when it's closed."""
    owner = ("Add-Type -AssemblyName System.Windows.Forms; "
             "$o = New-Object Windows.Forms.Form -Property @{TopMost=$true; ShowInTaskbar=$false}; ")
    if kind == "folder":
        body = ("$d = New-Object Windows.Forms.FolderBrowserDialog; $d.Description = 'Choose a music folder'; "
                "if ($d.ShowDialog($o) -eq 'OK') { $d.SelectedPath }")
    else:
        body = (f"$d = New-Object Windows.Forms.OpenFileDialog; $d.Multiselect = $true; $d.Filter = '{_FILTER}'; "
                "if ($d.ShowDialog($o) -eq 'OK') { $d.FileNames }")
    return [ln.strip() for ln in _run(owner + body, timeout=None).splitlines() if ln.strip()]


def reveal(path: str | Path) -> None:
    win = to_windows_path(path)                  # file names can't contain double quotes on Windows
    _run(f"Start-Process explorer.exe -ArgumentList ('/select,\"' + {_quote(win)} + '\"')")
