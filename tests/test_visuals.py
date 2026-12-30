import base64
import json
from dataclasses import replace
from pathlib import Path
from sqlite3 import Connection

import httpx
import pytest

from dzen.config import Settings
from dzen.demo import SampleWriter, seed
from dzen.providers import Router
from dzen.quality import process, verified
from dzen.queue import Blocked
from dzen.visuals import SAMPLE_DIR, attach, cloud, concepts, files, illustrate, optimize


def test_assets(db: Connection, tmp_path: Path) -> None:
    seed(db)
    cfg = Settings(tmp_path, demo=True)
    for i in range(3):
        aid = process(db, SampleWriter(), str(i), demo=True)
        assert illustrate(db, cfg, aid).is_file()
        result = files(db, cfg, aid)
        assert set(result) == {"cover", "detail"}
        assert all(path.read_bytes()[8:12] == b"WEBP" for row, path in result.values())
        assert all(row["alt"] and row["width"] >= 720 for row, path in result.values())
    illustrate(db, cfg, aid)
    assert db.execute("SELECT count(*) FROM assets").fetchone()[0] == 6
    result["cover"][1].write_bytes(b"bad")
    with pytest.raises(Blocked):
        files(db, cfg, aid)


def test_rejections(db: Connection, tmp_path: Path) -> None:
    seed(db)
    cfg = Settings(tmp_path, demo=True)
    aid = process(db, SampleWriter(), "demo", demo=True)
    brief, other = concepts(verified(db, aid))
    data = (SAMPLE_DIR / "booking-cover.webp").read_bytes()
    for origin, rights in (("sample", False), ("stock", True), ("codex", True)):
        with pytest.raises(Blocked):
            attach(db, cfg, aid, brief, data, origin, rights=rights)
    attach(db, cfg, aid, brief, data, "sample", rights=True)
    with pytest.raises(Blocked):
        attach(db, cfg, aid, other, data, "sample", rights=True)
    with pytest.raises(Blocked):
        optimize(b"bad")


def test_workers(db: Connection, tmp_path: Path) -> None:
    seed(db)
    b = concepts(verified(db, process(db, SampleWriter(), "demo", demo=True)))[0]
    cfg = Settings(
        tmp_path,
        keys={"account": "a" * 32, "cloudflare": "test"},
        confirmed=frozenset({"cloudflare"}),
    )
    with pytest.raises(Blocked):
        cloud(db, cfg, b)

    def mock(req: httpx.Request) -> httpx.Response:
        assert req.url.host == "api.cloudflare.com"
        assert req.url.path.endswith("/ai/run/@cf/black-forest-labs/flux-1-schnell")
        return httpx.Response(
            200, json={"success": True, "result": {"image": base64.b64encode(b"example").decode()}}
        )

    assert cloud(db, replace(cfg, cf_rights=True), b, httpx.MockTransport(mock)) == b"example"


def test_inspection_is_local_only(db: Connection, tmp_path: Path) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "127.0.0.1" and "authorization" not in request.headers
        assert json.loads(request.content)["messages"][0]["images"]
        schema = json.loads(request.content)["format"]
        assert schema["required"] == ["matched", "artifacts"]
        assert all(schema["properties"][k] == {"type": "boolean"} for k in schema["required"])
        assert schema["additionalProperties"] is False
        assert not db.in_transaction
        return httpx.Response(200, json={"message": {"content": "{}"}})

    router = Router(db, Settings(tmp_path), httpx.MockTransport(respond))
    with pytest.raises(Blocked):
        router.inspect("Сверьте иллюстрацию", b"fixture")
    image = (SAMPLE_DIR / "crm-cover.webp").read_bytes()
    assert router.inspect("Сверьте иллюстрацию", image).provider == "ollama"
    assert db.execute("SELECT task FROM usage").fetchone()[0] == "inspect"
    with pytest.raises(Blocked):
        router.ask("inspect", "Неизвестный маршрут")


def test_control_artwork_is_not_the_previous_series(db: Connection) -> None:
    from dzen.assignments import CONTROL
    from dzen.providers import allowed

    seen = set()
    for item in CONTROL:
        with db:
            row = db.execute("SELECT ? slot, ? topic, 0 demo", (item.slot, item.title)).fetchone()
        briefs = concepts(row)
        assert [b.role for b in briefs] == ["cover", "detail"]
        for brief in briefs:
            assert brief.prompt not in seen and "No labels" in brief.prompt
            assert allowed("cloudflare", brief.role, {"prompt": brief.prompt, "steps": 4})
            seen.add(brief.prompt)
        assert concepts(row) == briefs


def test_transfer_keeps_technical_proof_separate(db: Connection, tmp_path: Path) -> None:
    from dzen.automation.adapters import bundle, editor_text
    from dzen.publishing import assemble, compose
    from tests.fixtures import fixture_live

    cfg = fixture_live(db, tmp_path)
    current = assemble(db, cfg, 1)
    source = verified(db, 1)
    draft = json.loads(source["draft"])
    quote = draft["evidence"][0]
    assert current.schema_version == 2
    assert quote["quote"] not in editor_text(current)
    assert quote["url"] in editor_text(current)
    html = (bundle(current, tmp_path) / "preview.html").read_text(encoding="utf-8")
    assert html.index("</article>") < html.index(quote["quote"])
    row = db.execute("""SELECT a.id,a.created,a.demo,t.category,a.format, '{}' review
          FROM articles a JOIN topics t ON a.topic_id=t.id WHERE a.id=1""").fetchone()
    old = compose(row, draft, current.images, current.key, current.blocks[-1].url)
    assert old.schema_version == 1 and quote["quote"] in editor_text(old)
    assert "<details>" not in (bundle(old, tmp_path) / "preview.html").read_text(encoding="utf-8")
    assert bundle(old, tmp_path).name == old.fingerprint
