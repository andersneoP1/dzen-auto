import os
from collections.abc import Iterator
from pathlib import Path
from sqlite3 import Connection

import pytest

if os.name == "nt":
    scratch = Path(__file__).resolve().parents[1] / "var" / "tests"
    scratch.mkdir(parents=True, exist_ok=True)
    os.environ.setdefault("PYTEST_DEBUG_TEMPROOT", str(scratch))

from dzen.db import connect


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Connection]:
    conn = connect(tmp_path)
    yield conn
    conn.close()
