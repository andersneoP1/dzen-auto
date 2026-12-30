"""Только фикстуры наблюдений. Ни одной настоящей заявки или публикации."""

from pathlib import Path
from sqlite3 import Connection

import httpx
import pytest

from dzen.analytics import metrika
from dzen.analytics.reporting import digest, report, window
from dzen.analytics.traffic import adjust, import_rows
from dzen.automation.releases import parse_date
from dzen.automation.settings import setting
from dzen.config import Settings
from dzen.queue import Blocked, Deferred
from dzen.research import plan

NOW = parse_date("2026-03-15 10:00")
START = parse_date("2026-03-01 10:00")


def observations(db: Connection) -> list[dict]:
    data = []
    with db:
        for i in range(1, 9):
            category, slug = ("CRM", "crm") if i % 2 else ("Интеграции", "integration")
            db.execute(
                "INSERT INTO topics(title,signature,category,score,state) VALUES(?,?,?,10,?)",
                (f"Тест {i}", str(i), category, "accepted" if i < 7 else "planned"),
            )
            db.execute(
                "INSERT INTO sources(topic_id,url,title,body) VALUES(?,?,?,?)",
                (i, f"https://example.org/{i}", "Тест", "Тестовый источник"),
            )
            if i >= 7:
                continue
            db.execute(
                "INSERT INTO articles(topic_id,format,state,created,demo) VALUES(?,'Тест','accepted',?,0)",
                (i, START),
            )
            db.execute(
                """INSERT INTO publications(article_id,pub_key,demo,base_hash,state,adapter,url,published,updated)
                VALUES(?,?,0,'stub','published','manual',?,?,?)""",
                (i, f"{slug}-{i}", f"https://dzen.ru/a/fixture_{i}", START, START),
            )
            for j in range(2, 9):
                data.append(
                    {
                        "date": f"2026-03-{j:02}",
                        "utm_source": "dzen",
                        "utm_medium": "article",
                        "utm_content": f"{slug}-{i}",
                        "utm_campaign": slug,
                        "visits": 10,
                        "conversions": 2 if i % 2 else 0,
                    }
                )
    return data


def test_observation_periods_no_missing_zeros(db: Connection, tmp_path: Path) -> None:
    data = observations(db)
    cfg = Settings(tmp_path)
    assert window("day", NOW)[0] == parse_date("2026-03-15")
    assert window("week", NOW, True) == (parse_date("2026-03-02"), parse_date("2026-03-09"))
    assert window("month", parse_date("2028-03-01"), True) == (
        parse_date("2028-02-01"),
        parse_date("2028-03-01"),
    )
    assert window("month", parse_date("2027-01-03"), True)[0] == parse_date("2026-12-01")
    assert import_rows(db, cfg, data, NOW) == 84
    assert import_rows(db, cfg, data, NOW) == 0
    full = report(db, cfg, "month", NOW)
    assert full["totals"]["published"] == full["totals"]["accepted"] == 6
    assert full["by_format"]["Тест"]["visits"] == 420
    assert full["by_category"]["CRM"]["conversions"] == 42
    assert full["totals"]["leads"] is full["totals"]["clicks"] is None
    assert [r["conversion_rate"] for r in full["topics"]] == [0.2] * 3 + [0.0] * 3
    weekly = report(db, cfg, "week", NOW, previous=True)
    assert weekly["totals"]["published"] == weekly["totals"]["created"] == 0
    assert weekly["totals"]["visits"] == 420
    assert "н/д" in digest(db, cfg, "day", NOW)
    assert import_rows(db, cfg, [data[0] | {"visits": 11, "clicks": 13, "leads": 0}], NOW) == 3
    assert report(db, cfg, "month", NOW)["totals"]["leads"] == 0


def test_validation_and_atomic_corrections(db: Connection, tmp_path: Path) -> None:
    row = observations(db)[0]
    cfg = Settings(tmp_path)
    for extra in (
        {"visits": True},
        {"leads": -1},
        {"visits": 0},
        {"date": "2026-02-28"},
        {"date": "2026-03-16"},
        {"date": 123},
        {"utm_source": "other"},
        {"utm_medium": "banner"},
        {"utm_content": "crm-99"},
        {"utm_campaign": "integration"},
        {"phone": "private"},
    ):
        with pytest.raises(Blocked):
            import_rows(db, cfg, [row | extra], NOW)
    with pytest.raises(Blocked):
        import_rows(db, cfg, [row, row], NOW)
    with pytest.raises(Blocked):
        import_rows(db, Settings(tmp_path, demo=True), [row], NOW)
    assert import_rows(db, cfg, [row], NOW) == 2
    with pytest.raises(Blocked):
        import_rows(db, cfg, [row | {"visits": 1, "conversions": None, "clicks": 99}], NOW)
    with pytest.raises(Blocked):
        import_rows(db, cfg, [row], NOW, origin="metrika:2")
    assert db.execute("SELECT sum(value) FROM traffic").fetchone()[0] == 12


def test_adjustment_has_evidence_floor_and_does_not_change_base(
    db: Connection, tmp_path: Path
) -> None:
    cfg = Settings(tmp_path)
    data = observations(db)
    before = {r["id"]: r["rank"] for r in plan(db)}
    import_rows(db, cfg, data[:-1], NOW)
    assert not adjust(db, cfg, NOW)
    import_rows(db, cfg, data, NOW)
    assert not adjust(db, cfg, parse_date("2026-03-08 23:59"))
    changes = adjust(db, cfg, NOW)
    assert sorted(c["boost"] for c in changes) == [-2, 2]
    assert all(c["visits"] == 210 and c["sample"] == 3 for c in changes)
    updated = {r["id"]: r["rank"] for r in plan(db)}
    assert updated[7] == before[7] + 2 and updated[8] == before[8] - 2
    assert updated[1] == before[1] and all(r["score"] == 10 for r in plan(db))
    setting(db, cfg, 1, "adaptive", "0")
    assert before == {r["id"]: r["rank"] for r in plan(db)}
    assert not adjust(db, cfg, NOW)


def test_metrika_read_only_pagination(
    db: Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = Settings(tmp_path)
    data = observations(db)
    counter = metrika.Counter(777, "dummy-not-a-token", 987)
    assert counter.token not in repr(counter)
    monkeypatch.setattr(metrika, "LIMIT", 1)
    monkeypatch.setattr(metrika.time, "time", lambda: NOW)

    def answer(req: httpx.Request) -> httpx.Response:
        assert not db.in_transaction
        assert req.method == "GET" and str(req.url).split("?")[0] == metrika.URL
        assert req.headers[
            "authorization"
        ] == "OAuth " + counter.token and counter.token not in str(req.url)
        assert req.url.params["timezone"] == "+03:00"
        assert req.url.params["metrics"] == "ym:s:visits,ym:s:goal987visits"
        r = db.execute("SELECT result FROM meter_requests ORDER BY id DESC LIMIT 1").fetchone()
        assert r[0] == "reserved"
        row = data[int(req.url.params["offset"]) - 1]
        return httpx.Response(
            200,
            json={
                "total_rows": 2,
                "sampled": False,
                "data": [
                    {
                        "dimensions": [{"name": row[k]} for k in metrika.FIELDS],
                        "metrics": [10.0, 2.0],
                    }
                ],
            },
        )

    for i in (4, 0):
        assert (
            metrika.sync(
                db, cfg, counter, "2026-03-02", "2026-03-03", transport=httpx.MockTransport(answer)
            )
            == i
        )
    assert db.execute("SELECT count(*) FROM meter_requests").fetchone()[0] == 4
    assert db.execute("SELECT count(*) FROM usage").fetchone()[0] == 0
    totals = report(db, cfg, "month", NOW)["totals"]
    assert totals["visits"] == 20 and totals["conversions"] == 4 and totals["leads"] is None


@pytest.mark.parametrize("failure", ["redirect", "sampled", "network", "partial", "429"])
def test_failed_meter_sync(
    db: Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    observations(db)
    cfg = Settings(tmp_path)
    counter = metrika.Counter(777, "dummy")
    monkeypatch.setattr(metrika.time, "time", lambda: NOW)

    def answer(req: httpx.Request) -> httpx.Response:
        assert req.url.host == "api-metrika.yandex.net"
        if failure == "network":
            raise httpx.ReadTimeout("fake")
        if failure == "429":
            return httpx.Response(429, headers={"retry-after": "3600"})
        if failure == "redirect":
            return httpx.Response(302, headers={"location": "https://example.org"})
        return httpx.Response(
            200,
            json={
                "total_rows": int(failure == "partial"),
                "data": [],
                "sampled": failure == "sampled",
            },
        )

    with pytest.raises(Deferred if failure == "429" else Blocked):
        metrika.sync(
            db, cfg, counter, "2026-03-01", "2026-03-12", transport=httpx.MockTransport(answer)
        )
    assert db.execute("SELECT count(*) FROM traffic").fetchone()[0] == 0
    if failure == "429":
        with pytest.raises(Deferred):
            metrika.reserve(db, NOW + 3599)
    assert db.execute("SELECT count(*) FROM meter_requests").fetchone()[0] == 1
