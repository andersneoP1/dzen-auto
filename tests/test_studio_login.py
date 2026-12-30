from pathlib import Path
from unittest.mock import Mock

import pytest

from dzen.queue import Blocked
from dzen.studio import login
from dzen.studio.login import Access, access

MENU = ("Главное", "Статистика", "Публикации", "Комментарии", "Монетизация")
CABINET = "https://dzen.ru/profile/editor/channel"
TITLE = "Студия Дзена"


def page(url: str, labels: tuple[str, ...], title: str = TITLE) -> Mock:
    document = Mock(spec_set=["url", "title", "get_by_text"])
    document.url = url
    document.title.return_value = title

    def find(pattern):
        locator = Mock()
        locator.filter.return_value.count.return_value = sum(
            bool(pattern.search(label)) for label in labels
        )
        return locator

    document.get_by_text.side_effect = find
    return document


@pytest.mark.parametrize(
    ("url", "labels", "title", "expected"),
    [
        (CABINET, MENU, TITLE, Access.READY),
        ("https://dzen.ru/studio", MENU, TITLE, Access.READY),
        ("https://dzen.ru/studio-fake", MENU, TITLE, Access.UNKNOWN),
        ("https://dzen.ru/a/example", MENU, TITLE, Access.UNKNOWN),
        ("https://dzen.ru.evil.example/studio", MENU, TITLE, Access.SIGN_IN),
        ("http://dzen.ru/studio", MENU, TITLE, Access.SIGN_IN),
        (CABINET, MENU, "Дзен", Access.UNKNOWN),
        (CABINET, MENU[:2], TITLE, Access.UNKNOWN),
        (CABINET, MENU + ("Войти",), TITLE, Access.SIGN_IN),
        (CABINET, MENU + ("Выберите канал",), TITLE, Access.SIGN_IN),
        (CABINET, MENU + ("Подтвердите, что вы не робот",), TITLE, Access.CHALLENGE),
    ],
)
def test_studio_requires_navigation_and_trusted_origin(url, labels, title, expected):
    document = page(url, labels, title)
    assert access(document) is expected
    if not url.startswith("https://dzen.ru/"):
        document.get_by_text.assert_not_called()
        document.title.assert_not_called()


def test_debug_recording_cannot_open_profile(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("PWDEBUG", "1")
    with pytest.raises(Blocked, match="отладочную"):
        login.login(check=True)


def test_separate_profile_cannot_be_redirected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    assert login.PROFILE == login.ROOT / "local" / "studio-profile"
    monkeypatch.setattr(login, "PROFILE", tmp_path / "inside" / ".." / "outside")
    with pytest.raises(Blocked, match="профиля"):
        login.login(check=True)
