"""Отсев явных контактов и секретных параметров до обращения к модели."""

import re

PRIVATE = re.compile(
    r"[\w.+-]+@[\w.-]+\.[a-zа-я]{2,}|(?<!\d)(?:\+7|8)[ ()\-]*\d{3}[ ()\-]*\d{3}[ \-]*\d{2}[ \-]*\d{2}(?!\d)"
    r"|(?:[?&]|\b)(?:access_token|api[_-]?key|token|password|secret|signature|session|auth|key)\s*=[^&\s]+"
    r"|\bBearer\s+[\w.\-]{8,}",
    re.I,
)
