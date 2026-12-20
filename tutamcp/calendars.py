"""
Wybór kalendarza w koncie Tuta (multi-calendar).

Każdy kalendarz (własny lub współdzielony) to osobne członkostwo użytkownika
z groupType "9", z własnym kluczem grupy i własnym calendargrouproot
(listy eventów: 954 = short, 955 = long). Klient tutaproxy zna tylko pierwsze
takie członkostwo, więc tutaj iterujemy po wszystkich.

Nazwa kalendarza: groupInfo (membership.30) → session key (groupInfo.984,
zaszyfrowany kluczem grupy-właściciela = customer group, groupType "3") →
nazwa (groupInfo.21). Bez klucza customer (np. konto bez uprawnień admina)
nazwa jest niedostępna → None. Pusta nazwa = domyślny kalendarz "Private".
"""

from __future__ import annotations

import base64
import logging
from dataclasses import dataclass
from typing import Any, Optional

logger = logging.getLogger(__name__)

_GROUP_TYPE_CUSTOMER = "3"
_GROUP_TYPE_CALENDAR = "9"
_EVENT_PAGE_SIZE = 200
_MAX_EVENT_PAGES = 50  # jak w TutaClient.get_calendar_events: max 10 000 eventów na listę
_FIRST_ELEMENT_ID = "AAAAAAAAAAAA"


def _aes_decrypt(key: bytes, data: bytes, remove_padding: bool = True) -> bytes:
    """Cienki wrapper na tuta.crypto (import leniwy — testy podmieniają ten symbol)."""
    from tuta.crypto import aes_decrypt_tuta

    return aes_decrypt_tuta(key, data, remove_padding=remove_padding)


@dataclass(frozen=True)
class Calendar:
    id: str  # group_id kalendarza — to jest calendar_id w API narzędzi
    group_key: bytes = b""
    key_version: str = "0"
    short_list: str = ""
    long_list: str = ""
    name: Optional[str] = None
    is_default: bool = False

    def to_public_dict(self) -> dict[str, Any]:
        """Reprezentacja dla modelu — bez kluczy."""
        return {"id": self.id, "name": self.name, "is_default": self.is_default}


def _last(value: Any) -> Any:
    """Tuta zwraca referencje jako listy [.., id]; bierzemy ostatni element."""
    if isinstance(value, list):
        return value[-1] if value else ""
    return value or ""


def _decrypt_group_key(wrap_key: bytes, membership: dict) -> bytes:
    return _aes_decrypt(wrap_key, base64.b64decode(membership.get("27", "")), remove_padding=False)


def _customer_key(user_data: dict, user_group_key: bytes) -> Optional[bytes]:
    for m in user_data.get("96", []):
        if m.get("1030") == _GROUP_TYPE_CUSTOMER:
            try:
                return _decrypt_group_key(user_group_key, m)
            except Exception:
                logger.debug("calendars: nie udało się odszyfrować klucza customer", exc_info=True)
    return None


async def _calendar_name(client, session, membership: dict, customer_key: Optional[bytes]) -> Optional[str]:
    """Nazwa kalendarza albo None (brak klucza / błąd / pusta = domyślny)."""
    if customer_key is None:
        return None
    ref = _last(membership.get("30"))
    if not (isinstance(ref, list) and len(ref) == 2):
        return None
    try:
        info = await client._get(
            client._url("sys", "groupinfo", ref[0], ref[1]), token=session.access_token
        )
        session_key = _aes_decrypt(customer_key, base64.b64decode(info["984"]), remove_padding=False)
        name = _aes_decrypt(session_key, base64.b64decode(info["21"])).decode("utf-8")
    except Exception as e:
        if is_session_error(e):
            raise
        logger.debug("calendars: nie udało się odczytać nazwy kalendarza", exc_info=True)
        return None
    return name or None


_SESSION_ERROR_CODES = (401, 440)


def is_session_error(exc: BaseException) -> bool:
    """401/440 muszą dotrzeć do SessionManager (re-login + retry), nie wolno ich połykać."""
    return getattr(exc, "status_code", None) in _SESSION_ERROR_CODES


async def _load_one(client, session, membership: dict, customer_key: Optional[bytes],
                    with_names: bool, is_default: bool) -> Calendar:
    group_id = _last(membership.get("29", ""))
    group_key = _decrypt_group_key(session.user_group_key, membership)
    root = await client._get_tutanota(
        client._url("tutanota", "calendargrouproot", group_id),
        token=session.access_token,
    )
    name = await _calendar_name(client, session, membership, customer_key) if with_names else None
    return Calendar(
        id=group_id,
        group_key=group_key,
        key_version=str(membership.get("2246", "0") or "0"),
        short_list=_last(root.get("954", "")),
        long_list=_last(root.get("955", "")),
        name=name,
        is_default=is_default,
    )


async def load_calendars(
    client, session, with_names: bool = True, skipped: Optional[list] = None
) -> list[Calendar]:
    """
    Zwraca wszystkie działające kalendarze konta; pierwszy (kolejność Tuty) jest domyślny.

    Kalendarz, którego nie da się wczytać (zły klucz, 403/404 na calendargrouproot),
    jest pomijany i logowany — jeden zepsuty współdzielony kalendarz nie może
    blokować pozostałych. Jego ID trafia do `skipped` (jeśli podano). Błędy sesji
    (401/440) są propagowane. `with_names=False` oszczędza request groupInfo
    na kalendarz — nazwy są potrzebne tylko do listowania kalendarzy.
    """
    user = await client._get(
        client._url("sys", "user", session.user_id), token=session.access_token
    )
    customer_key = _customer_key(user, session.user_group_key) if with_names else None

    calendars: list[Calendar] = []
    memberships = [m for m in user.get("96", []) if m.get("1030") == _GROUP_TYPE_CALENDAR]
    for position, membership in enumerate(memberships):
        try:
            # domyślny = pierwsze członkostwo Tuty; gdy nie da się go wczytać,
            # żaden inny kalendarz (np. współdzielony) nie przejmuje tej roli
            calendars.append(await _load_one(
                client, session, membership, customer_key, with_names,
                is_default=position == 0,
            ))
        except Exception as e:
            if is_session_error(e):
                raise
            group_id = _last(membership.get("29", ""))
            logger.warning("calendars: pomijam kalendarz %s: %s", group_id, e)
            if skipped is not None:
                skipped.append({"id": group_id, "error": str(e)})
    return calendars


def skip_note(skipped: Optional[list[dict]]) -> str:
    """Tekst z powodami pominięcia kalendarzy (pusty, gdy nic nie pominięto)."""
    if not skipped:
        return ""
    return " Skipped calendars: " + "; ".join(f"{s['id']} ({s['error']})" for s in skipped) + "."


def resolve_calendar(
    calendars: list[Calendar], calendar_id: Optional[str],
    skipped: Optional[list[dict]] = None,
) -> tuple[Optional[Calendar], Optional[dict]]:
    """
    None → kalendarz domyślny (błąd, jeśli ten nie dał się wczytać — nie podstawiamy
    innego); ID pominiętego kalendarza → błąd z powodem pominięcia; nieznane ID →
    błąd z listą poprawnych ID.
    """
    if not calendars:
        return None, {"error": "The account has no usable calendar." + skip_note(skipped)}
    if calendar_id is None:
        for cal in calendars:
            if cal.is_default:
                return cal, None
        valid = ", ".join(c.id for c in calendars)
        return None, {
            "error": "The default calendar could not be loaded; pass calendar_id explicitly. "
                     f"Available: {valid}." + skip_note(skipped)
        }
    for cal in calendars:
        if cal.id == calendar_id:
            return cal, None
    for s in skipped or []:
        if s["id"] == calendar_id:
            return None, {
                "error": f"Calendar {calendar_id!r} could not be loaded: {s['error']}"
            }
    valid = ", ".join(c.id for c in calendars)
    return None, {
        "error": f"Unknown calendar_id {calendar_id!r}. "
                 f"Available: {valid} (see tuta_calendar_list_calendars)."
    }


def calendar_for_list(calendars: list[Calendar], list_id: str) -> Optional[Calendar]:
    """Kalendarz, do którego należy lista eventów (short lub long)."""
    if not list_id:
        return None
    for cal in calendars:
        if list_id in (cal.short_list, cal.long_list):
            return cal
    return None


async def fetch_events(client, session, calendar: Calendar) -> list:
    """Pobiera i odszyfrowuje wszystkie eventy jednego kalendarza."""
    events = []
    for list_id in (calendar.short_list, calendar.long_list):
        if not list_id:
            continue
        start = _FIRST_ELEMENT_ID
        for _ in range(_MAX_EVENT_PAGES):
            page = await client._get_tutanota(
                client._url("tutanota", "calendarevent", list_id),
                token=session.access_token,
                params={"start": start, "count": str(_EVENT_PAGE_SIZE), "reverse": "false"},
            )
            if not isinstance(page, list) or not page:
                break
            for raw in page:
                ev = client._decrypt_calendar_event(raw, calendar.group_key)
                if ev:
                    events.append(ev)
            if len(page) < _EVENT_PAGE_SIZE:
                break
            start = _last(page[-1].get("935", "")) or _FIRST_ELEMENT_ID
    return events
