"""Явные подстановки только для копий с искусственными данными."""

from dataclasses import replace
from pathlib import Path
from sqlite3 import Connection

from dzen.config import Settings
from dzen.demo import SampleWriter, seed
from dzen.providers import Reply
from dzen.quality import process, verified
from dzen.visuals import SAMPLE_DIR, attach, concepts


class FixtureWriter(SampleWriter):
    def ask(self, task: str, prompt: str, *, exclude: str = "") -> Reply:
        answer = super().ask(task, prompt, exclude=exclude)
        return replace(
            answer,
            provider="gemini" if task == "review" else "groq",
            model="mock-review" if task == "review" else "mock-writer",
        )


def fixture_live(db: Connection, tmp_path: Path) -> Settings:
    """Изолированная имитация рабочего режима без ключей и сети."""
    cfg = Settings(tmp_path, contact_url="https://example.org")
    seed(db)
    for i, slug in enumerate(("crm", "booking"), 1):
        aid = process(db, FixtureWriter(), f"stub-{i}")
        for brief in concepts(verified(db, aid)):
            media = (SAMPLE_DIR / f"{slug}-{brief.role}.webp").read_bytes()
            attach(db, cfg, aid, brief, media, "codex", rights=True)
    return cfg
