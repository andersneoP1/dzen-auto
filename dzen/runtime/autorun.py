"""Только явный выбор владельца. Текущая учётная запись Windows, без прав администратора."""

import argparse
import os
import subprocess
import sys
from pathlib import Path

from ..config import ROOT
from ..queue import Blocked

KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
ENTRY = "DzenAutoEditor"


def command(root: Path) -> str:
    python = root / ".venv" / "Scripts" / "pythonw.exe"
    launcher = root / "scripts" / "launch_runtime.py"
    value = subprocess.list2cmdline([str(python), str(launcher)])
    if len(value) > 260:
        raise Blocked("Слишком длинный путь для автозапуска")
    if not python.is_file() or not launcher.is_file():
        raise Blocked("Проверьте установку через install.bat")
    return value


def configure(action: str) -> str:
    if os.name != "nt":
        raise Blocked("Автозапуск доступен только в Windows")
    import winreg

    target = command(ROOT)
    with winreg.OpenKey(
        winreg.HKEY_CURRENT_USER, KEY, 0, winreg.KEY_QUERY_VALUE | winreg.KEY_SET_VALUE
    ) as key:
        try:
            current = winreg.QueryValueEx(key, ENTRY)[0]
        except FileNotFoundError:
            current = None
        if current not in (None, target):
            raise Blocked("Имя автозапуска уже занято другой установкой")
        if action == "enable":
            winreg.SetValueEx(key, ENTRY, 0, winreg.REG_SZ, target)
            return "Включено для следующего входа пользователя"
        if action == "disable" and current == target:
            winreg.DeleteValue(key, ENTRY)
            return "Автозапуск отключён"
        return "Включено" if current else "Отключено"


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("enable", "disable", "status"))
    try:
        print(configure(parser.parse_args().action))
    except (OSError, Blocked) as exc:
        sys.exit(str(exc) if isinstance(exc, Blocked) else "Проверьте доступ к автозапуску")
