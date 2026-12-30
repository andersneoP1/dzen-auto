"""Точка входа pythonw для явно включённого владельцем запуска при входе в Windows."""

import os
import subprocess
import sys
from pathlib import Path

if __name__ == "__main__":
    subprocess.run(
        [sys.executable, "-m", "dzen.runtime", "run"],
        cwd=Path(__file__).resolve().parents[1],
        check=False,
        env=dict(os.environ, PYTHONUTF8="1", PYTHONNOUSERSITE="1", PYTHONPATH=""),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
