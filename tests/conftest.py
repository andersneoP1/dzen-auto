import os
import socket
from collections.abc import Iterator
from pathlib import Path
from sqlite3 import Connection

import httpx
import pytest
from aiogram.client.session.aiohttp import AiohttpSession

if os.name == "nt":
    scratch = Path(__file__).resolve().parents[1] / "var" / "tests"
    scratch.mkdir(parents=True, exist_ok=True)
    os.environ.setdefault("PYTEST_DEBUG_TEMPROOT", str(scratch))

from dzen.db import connect


@pytest.fixture(autouse=True)
def offline(monkeypatch: pytest.MonkeyPatch) -> None:
    """Разрешаем mock-транспорты и внутреннюю пару сокетов asyncio в Windows."""
    lookup = socket.getaddrinfo
    connect_socket = socket.socket.connect
    connect_ex = socket.socket.connect_ex

    def deny(*args: object, **kwargs: object) -> None:
        pytest.fail("Запрещён реальный транспорт в pytest")

    def getaddrinfo(host: object, *args: object, **kwargs: object) -> list:
        if host not in ("127.0.0.1", "::1", None):
            deny()
        return lookup(host, *args, **kwargs)

    def verify(address: object) -> None:
        if isinstance(address, tuple) and address[0] not in ("127.0.0.1", "::1"):
            deny()

    def local_connect(channel: socket.socket, address: object) -> None:
        verify(address)
        connect_socket(channel, address)

    def local_connect_ex(channel: socket.socket, address: object) -> int:
        verify(address)
        return connect_ex(channel, address)

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    monkeypatch.setattr(socket.socket, "connect", local_connect)
    monkeypatch.setattr(socket.socket, "connect_ex", local_connect_ex)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", deny)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", deny)
    monkeypatch.setattr(AiohttpSession, "make_request", deny)


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Connection]:
    conn = connect(tmp_path)
    yield conn
    conn.close()
