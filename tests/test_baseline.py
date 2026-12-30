import re
import sqlite3
import sys
from pathlib import Path
from urllib.parse import unquote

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
            assert link.split(":8765/")[1] == ""
        elif not link.startswith("https://"):
            assert (ROOT / link).is_file(), link
    assert readme.count("```mermaid") >= 3


def test_no_example_credentials() -> None:
    for row in (ROOT / ".env.example").read_text(encoding="utf-8").splitlines():
        if re.search(r"(?:TOKEN|KEY|ACCOUNT_ID)=", row):
            assert row.endswith("=")


def test_local_manual_links_and_diagrams() -> None:
    pages = [*ROOT.glob("*.md"), *(ROOT / "docs").glob("*.md")]
    for path in pages:
        content = path.read_text(encoding="utf-8")
        assert content.count("```") % 2 == 0, path
        for href in re.findall(r"\]\(([^)]+)\)", content):
            if href.startswith(("https://", "http://")):
                continue
            relative, _, fragment = unquote(href).partition("#")
            target = (path.parent / relative).resolve() if relative else path
            assert target.is_relative_to(ROOT) and target.exists(), (path, href)
            if fragment and target.suffix == ".md":
                headings = re.findall(r"^#+ (.+)$", target.read_text(encoding="utf-8"), re.M)
                anchors = {re.sub(r"[^\w -]", "", h.lower()).replace(" ", "-") for h in headings}
                assert fragment in anchors, (path, href)
