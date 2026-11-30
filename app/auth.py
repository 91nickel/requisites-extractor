"""Bitrix user identity from request headers."""

from base64 import b64decode
from binascii import Error as Base64Error
import re


def actor(headers):
    """Return the authenticated Terra user or None when the caller is anonymous."""
    ids = headers.get_all("X-Contract-User-ID", [])
    names = headers.get_all("X-Contract-User-Name", [])
    if not ids and not names:
        return None
    if (len(ids) != 1 or not re.fullmatch(r"[1-9][0-9]{0,14}", ids[0])
            or len(names) != 1 or len(names[0]) > 1024):
        raise ValueError("Неверные данные пользователя.")
    try:
        name = b64decode(names[0], validate=True).decode()
    except (Base64Error, UnicodeError, ValueError):
        raise ValueError("Неверные данные пользователя.") from None
    if not name or any(ord(char) < 32 for char in name):
        raise ValueError("Неверные данные пользователя.")
    return {"source": "bitrix", "id": int(ids[0]), "name": name}
