import re
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_runtime() -> None:
    assert sys.version_info >= (3, 13)
    assert sqlite3.sqlite_version_info >= (3, 35)
    with sqlite3.connect(":memory:") as db:
        assert db.execute("SELECT json_valid('{}')").fetchone()[0] == 1


def test_local_readme_links() -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    for link in re.findall(r"\]\(([^)#]+)\)", readme):
        if link.startswith("http://127.0.0.1:8765/"):
            assert link.split(":8765/")[1] in ("", "rss.xml")
        elif not link.startswith("https://"):
            assert (ROOT / link).is_file(), link
    assert readme.count("```mermaid") >= 3


def test_no_example_credentials() -> None:
    for row in (ROOT / ".env.example").read_text(encoding="utf-8").splitlines():
        if re.search(r"(?:TOKEN|KEY|ACCOUNT_ID)=", row):
            assert row.endswith("=")
