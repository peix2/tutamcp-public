"""
Testy jednostkowe wyboru kalendarza (multi-calendar) — bez dostępu do sieci.

Fake klient odwzorowuje układ pól Tuty ustalony spike'iem na prawdziwym koncie:
- user.96 = memberships; groupType "9" = kalendarz, "3" = customer
- membership: 27 = zaszyfrowany klucz grupy, 29 = [group_id], 30 = [[list, elem]] groupInfo
- groupInfo: 984 = session key (owner = customer group), 21 = nazwa (zaszyfrowana session key)
- calendargrouproot: 954 = short events list, 955 = long events list

Uruchamianie:
    /usr/bin/python3.11 run.py tests/test_calendars.py
"""

import asyncio
import base64
import os
import sys
import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest import mock

_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO not in sys.path:
    sys.path.insert(0, _REPO)

from tutamcp import calendars as cal_mod
from tutamcp.calendars import (
    Calendar,
    calendar_for_list,
    fetch_events,
    load_calendars,
    resolve_calendar,
)

try:
    import tuta.api  # noqa: F401
    HAVE_TUTA = True
except ImportError:
    HAVE_TUTA = False


# ---------------------------------------------------------------------------
# Fake crypto: enc(key, pt) = key + b"|" + pt ; dec odrzuca zły klucz
# ---------------------------------------------------------------------------

def enc(key: bytes, plaintext: bytes) -> str:
    return base64.b64encode(key + b"|" + plaintext).decode()


def fake_decrypt(key: bytes, data: bytes, remove_padding: bool = True) -> bytes:
    prefix = key + b"|"
    if not data.startswith(prefix):
        raise ValueError("wrong key")
    return data[len(prefix):]


USER_KEY, CUSTOMER_KEY = b"UK", b"CK"
KEY1, KEY2 = b"K1", b"K2"
SESSION1, SESSION2 = b"S1", b"S2"
GROUP1, GROUP2 = "G1", "G2"


def make_user(with_customer: bool = True) -> dict:
    memberships = [
        {"1030": "5", "27": enc(USER_KEY, b"MAILKEY"), "29": ["GM"]},
    ]
    if with_customer:
        memberships.append({"1030": "3", "27": enc(USER_KEY, CUSTOMER_KEY), "29": ["GC"]})
    memberships += [
        {"1030": "9", "27": enc(USER_KEY, KEY1), "29": [GROUP1],
         "30": [["GIL", "GI1"]], "2246": "0"},
        {"1030": "9", "27": enc(USER_KEY, KEY2), "29": [GROUP2],
         "30": [["GIL", "GI2"]], "2246": "1"},
    ]
    return {"96": memberships}


def make_ev(list_id: str, elem_id: str, summary: str = "x") -> SimpleNamespace:
    return SimpleNamespace(
        list_id=list_id, elem_id=elem_id, uid="u-" + elem_id, summary=summary,
        start=datetime(2026, 1, 2, 10), end=datetime(2026, 1, 2, 11), all_day=False,
        location="", description="", rrule=None, recurrence_id=None, sequence=0,
    )


class FakeClient:
    def __init__(self, with_customer: bool = True):
        self.user = make_user(with_customer)
        self.infos = {
            "GI1": {"984": enc(CUSTOMER_KEY, SESSION1), "21": enc(SESSION1, b"")},
            "GI2": {"984": enc(CUSTOMER_KEY, SESSION2), "21": enc(SESSION2, b"Yuki")},
        }
        self.roots = {
            GROUP1: {"954": "S-1", "955": ["L-1"]},
            GROUP2: {"954": ["S-2"], "955": "L-2"},
        }
        # list_id -> raw events (zaszyfrowane kluczem kalendarza)
        self.raw_events = {
            "S-1": [{"935": ["S-1", "e1"], "key": KEY1}],
            "L-1": [],
            "S-2": [{"935": ["S-2", "e2"], "key": KEY2}],
            "L-2": [{"935": ["L-2", "e3"], "key": KEY2}],
        }
        self.created = []
        self.deleted = []
        self.info_requests = 0
        self.fail_roots = {}   # group_id -> wyjątek rzucany przy pobieraniu calendargrouproot
        self.fail_lists = {}   # list_id -> wyjątek rzucany przy pobieraniu eventów listy
        self.fail_create = None
        self.fail_delete = None
        self.fail_infos = {}   # groupinfo elem_id -> wyjątek

    def _url(self, app, service, *ids):
        return "/".join([app, service, *ids])

    async def _get(self, url, token="", params=None):
        parts = url.split("/")
        if parts[:2] == ["sys", "user"]:
            return self.user
        if parts[:2] == ["sys", "groupinfo"]:
            self.info_requests += 1
            if parts[3] in self.fail_infos:
                raise self.fail_infos[parts[3]]
            return self.infos[parts[3]]
        raise AssertionError(f"unexpected _get {url}")

    async def _get_tutanota(self, url, token="", params=None):
        parts = url.split("/")
        if parts[1] == "calendargrouproot":
            if parts[2] in self.fail_roots:
                raise self.fail_roots[parts[2]]
            return self.roots[parts[2]]
        if parts[1] == "calendarevent" and len(parts) == 3:
            if parts[2] in self.fail_lists:
                raise self.fail_lists[parts[2]]
            return list(self.raw_events[parts[2]])
        if parts[1] == "calendarevent" and len(parts) == 4:
            for raw in self.raw_events[parts[2]]:
                if raw["935"][1] == parts[3]:
                    return raw
        raise AssertionError(f"unexpected _get_tutanota {url}")

    def _decrypt_calendar_event(self, raw, key):
        if raw["key"] != key:
            return None
        return make_ev(raw["935"][0], raw["935"][1])

    async def create_calendar_event_api(self, session, group_key, group_id,
                                        short_list, long_list, ev, key_version):
        if self.fail_create is not None:
            raise self.fail_create
        self.created.append((group_id, group_key, short_list, long_list, key_version))
        return (short_list, "new-" + group_id)

    async def delete_calendar_event_api(self, session, list_id, elem_id):
        if self.fail_delete is not None:
            raise self.fail_delete
        self.deleted.append((list_id, elem_id))

    async def get_calendar_group_key(self, session):  # legacy: tylko pierwszy kalendarz
        raise AssertionError("legacy single-calendar API must not be used")


SESSION = SimpleNamespace(user_id="U", user_group_key=USER_KEY, access_token="t")


def run(coro):
    return asyncio.run(coro)


class CalendarsTestCase(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(cal_mod, "_aes_decrypt", fake_decrypt)
        patcher.start()
        self.addCleanup(patcher.stop)


# ---------------------------------------------------------------------------
# load_calendars
# ---------------------------------------------------------------------------

class TestLoadCalendars(CalendarsTestCase):
    def test_returns_all_calendar_memberships_in_order(self):
        cals = run(load_calendars(FakeClient(), SESSION))
        self.assertEqual([c.id for c in cals], [GROUP1, GROUP2])

    def test_first_calendar_is_default(self):
        cals = run(load_calendars(FakeClient(), SESSION))
        self.assertEqual([c.is_default for c in cals], [True, False])

    def test_decrypts_group_keys_and_versions(self):
        cals = run(load_calendars(FakeClient(), SESSION))
        self.assertEqual([c.group_key for c in cals], [KEY1, KEY2])
        self.assertEqual([c.key_version for c in cals], ["0", "1"])

    def test_reads_event_lists_from_group_root(self):
        cals = run(load_calendars(FakeClient(), SESSION))
        self.assertEqual((cals[0].short_list, cals[0].long_list), ("S-1", "L-1"))
        self.assertEqual((cals[1].short_list, cals[1].long_list), ("S-2", "L-2"))

    def test_names_decrypted_via_customer_key(self):
        cals = run(load_calendars(FakeClient(), SESSION))
        self.assertIsNone(cals[0].name)  # pusta nazwa = domyślny kalendarz "Private"
        self.assertEqual(cals[1].name, "Yuki")

    def test_names_are_none_without_customer_membership(self):
        cals = run(load_calendars(FakeClient(with_customer=False), SESSION))
        self.assertEqual([c.name for c in cals], [None, None])
        self.assertEqual(len(cals), 2)

    def test_no_calendar_membership_returns_empty_list(self):
        client = FakeClient()
        client.user = {"96": [m for m in client.user["96"] if m["1030"] != "9"]}
        self.assertEqual(run(load_calendars(client, SESSION)), [])

    def test_with_names_false_skips_group_info_requests(self):
        client = FakeClient()
        cals = run(load_calendars(client, SESSION, with_names=False))
        self.assertEqual(client.info_requests, 0)
        self.assertEqual([c.name for c in cals], [None, None])
        self.assertEqual([c.id for c in cals], [GROUP1, GROUP2])

    def test_calendar_with_undecryptable_key_is_skipped(self):
        client = FakeClient()
        client.user["96"][-1]["27"] = enc(b"WRONG", KEY2)
        skipped = []
        cals = run(load_calendars(client, SESSION, skipped=skipped))
        self.assertEqual([c.id for c in cals], [GROUP1])
        self.assertEqual([s["id"] for s in skipped], [GROUP2])

    def test_calendar_with_failing_root_is_skipped(self):
        client = FakeClient()
        client.fail_roots[GROUP2] = RuntimeError("403")
        cals = run(load_calendars(client, SESSION))
        self.assertEqual([c.id for c in cals], [GROUP1])

    def test_default_is_not_reassigned_when_real_default_is_skipped(self):
        client = FakeClient()
        client.fail_roots[GROUP1] = RuntimeError("403")
        cals = run(load_calendars(client, SESSION))
        self.assertEqual([(c.id, c.is_default) for c in cals], [(GROUP2, False)])

    def test_session_error_in_name_lookup_is_not_swallowed(self):
        class Expired(Exception):
            status_code = 440

        client = FakeClient()
        client.fail_infos["GI2"] = Expired("expired")
        with self.assertRaises(Expired):
            run(load_calendars(client, SESSION))

    def test_session_errors_are_not_swallowed(self):
        class Expired(Exception):
            status_code = 440

        client = FakeClient()
        client.fail_roots[GROUP2] = Expired("expired")
        with self.assertRaises(Expired):
            run(load_calendars(client, SESSION))


# ---------------------------------------------------------------------------
# resolve_calendar / calendar_for_list (czyste funkcje)
# ---------------------------------------------------------------------------

def _cal(cid: str, default: bool = False, short: str = "", long: str = "") -> Calendar:
    return Calendar(id=cid, group_key=b"k", key_version="0", short_list=short,
                    long_list=long, name=None, is_default=default)


class TestResolveCalendar(unittest.TestCase):
    def setUp(self):
        self.cals = [_cal("A", True), _cal("B")]

    def test_none_resolves_to_default(self):
        cal, err = resolve_calendar(self.cals, None)
        self.assertEqual(cal.id, "A")
        self.assertIsNone(err)

    def test_known_id_resolves(self):
        cal, err = resolve_calendar(self.cals, "B")
        self.assertEqual(cal.id, "B")
        self.assertIsNone(err)

    def test_unknown_id_returns_error_listing_valid_ids(self):
        cal, err = resolve_calendar(self.cals, "ZZ")
        self.assertIsNone(cal)
        self.assertIn("ZZ", err["error"])
        self.assertIn("A", err["error"])
        self.assertIn("B", err["error"])

    def test_no_calendars_returns_error(self):
        cal, err = resolve_calendar([], None)
        self.assertIsNone(cal)
        self.assertIn("error", err)

    def test_missing_default_is_an_error_not_another_calendar(self):
        cal, err = resolve_calendar([_cal("B")], None)  # żaden nie jest is_default
        self.assertIsNone(cal)
        self.assertIn("calendar_id", err["error"])

    def test_missing_default_error_includes_skip_reason(self):
        skipped = [{"id": "A", "error": "403 denied"}]
        cal, err = resolve_calendar([_cal("B")], None, skipped)
        self.assertIsNone(cal)
        self.assertIn("403 denied", err["error"])

    def test_skipped_id_returns_skip_reason_instead_of_unknown(self):
        skipped = [{"id": "A", "error": "403 denied"}]
        cal, err = resolve_calendar([_cal("B")], "A", skipped)
        self.assertIsNone(cal)
        self.assertIn("403 denied", err["error"])
        self.assertNotIn("Unknown", err["error"])


class TestCalendarForList(unittest.TestCase):
    def test_matches_short_and_long_list(self):
        cals = [_cal("A", short="S1", long="L1"), _cal("B", short="S2", long="L2")]
        self.assertEqual(calendar_for_list(cals, "S2").id, "B")
        self.assertEqual(calendar_for_list(cals, "L1").id, "A")

    def test_unknown_list_returns_none(self):
        self.assertIsNone(calendar_for_list([_cal("A", short="S1")], "nope"))

    def test_empty_list_id_never_matches_unset_lists(self):
        self.assertIsNone(calendar_for_list([_cal("A")], ""))


# ---------------------------------------------------------------------------
# fetch_events
# ---------------------------------------------------------------------------

class TestFetchEvents(CalendarsTestCase):
    def test_fetches_short_and_long_lists_of_one_calendar(self):
        client = FakeClient()
        cals = run(load_calendars(client, SESSION))
        events = run(fetch_events(client, SESSION, cals[1]))
        self.assertEqual(sorted(e.elem_id for e in events), ["e2", "e3"])

    def test_does_not_leak_events_from_other_calendar(self):
        client = FakeClient()
        cals = run(load_calendars(client, SESSION))
        events = run(fetch_events(client, SESSION, cals[0]))
        self.assertEqual([e.elem_id for e in events], ["e1"])


# ---------------------------------------------------------------------------
# Narzędzia MCP (wymagają pakietu tuta — CalendarEvent)
# ---------------------------------------------------------------------------

class FakeMCP:
    def __init__(self):
        self.tools = {}

    def tool(self):
        def deco(fn):
            self.tools[fn.__name__] = fn
            return fn
        return deco


class FakeSM:
    def __init__(self, client):
        self.client = client

    async def call(self, fn):
        return await fn(self.client, SESSION)


@unittest.skipUnless(HAVE_TUTA, "wymaga pakietu tuta (TUTAPROXY_PATH)")
class TestCalendarTools(CalendarsTestCase):
    def setUp(self):
        super().setUp()
        from tutamcp.tools_calendar import register_calendar_tools
        self.client = FakeClient()
        self.mcp = FakeMCP()
        register_calendar_tools(self.mcp, cfg=None, sm=FakeSM(self.client))
        self.t = self.mcp.tools

    def test_list_calendars_tool(self):
        res = run(self.t["tuta_calendar_list_calendars"]())
        self.assertEqual(res["count"], 2)
        first, second = res["calendars"]
        self.assertEqual((first["id"], first["is_default"]), (GROUP1, True))
        self.assertEqual((second["id"], second["name"]), (GROUP2, "Yuki"))
        self.assertNotIn("group_key", first)  # klucze nigdy w odpowiedzi

    def test_create_defaults_to_first_calendar(self):
        run(self.t["tuta_calendar_create_event"](
            summary="a", start="2026-01-02T10:00:00", end="2026-01-02T11:00:00"))
        self.assertEqual(self.client.created[0][0], GROUP1)

    def test_create_targets_chosen_calendar(self):
        res = run(self.t["tuta_calendar_create_event"](
            summary="a", start="2026-01-02T10:00:00", end="2026-01-02T11:00:00",
            calendar_id=GROUP2))
        self.assertEqual(self.client.created, [(GROUP2, KEY2, "S-2", "L-2", "1")])
        self.assertEqual(res["calendar_id"], GROUP2)

    def test_create_unknown_calendar_errors_without_api_call(self):
        res = run(self.t["tuta_calendar_create_event"](
            summary="a", start="2026-01-02T10:00:00", end="2026-01-02T11:00:00",
            calendar_id="nope"))
        self.assertIn("error", res)
        self.assertEqual(self.client.created, [])

    def test_list_events_without_filter_covers_all_calendars_and_tags_them(self):
        res = run(self.t["tuta_calendar_list_events"]())
        by_elem = {e["elem_id"]: e["calendar_id"] for e in res["events"]}
        self.assertEqual(by_elem, {"e1": GROUP1, "e2": GROUP2, "e3": GROUP2})

    def test_list_events_filtered_by_calendar(self):
        res = run(self.t["tuta_calendar_list_events"](calendar_id=GROUP1))
        self.assertEqual([e["elem_id"] for e in res["events"]], ["e1"])

    def test_list_events_unknown_calendar_errors(self):
        res = run(self.t["tuta_calendar_list_events"](calendar_id="nope"))
        self.assertIn("error", res)

    def test_delete_without_calendar_id_still_works(self):
        res = run(self.t["tuta_calendar_delete_event"](list_id="S-2", elem_id="e2"))
        self.assertEqual(res["status"], "deleted")
        self.assertEqual(self.client.deleted, [("S-2", "e2")])

    def test_delete_with_matching_calendar_id(self):
        run(self.t["tuta_calendar_delete_event"](
            list_id="S-2", elem_id="e2", calendar_id=GROUP2))
        self.assertEqual(self.client.deleted, [("S-2", "e2")])

    def test_delete_with_mismatching_calendar_id_refuses(self):
        res = run(self.t["tuta_calendar_delete_event"](
            list_id="S-2", elem_id="e2", calendar_id=GROUP1))
        self.assertIn("error", res)
        self.assertEqual(self.client.deleted, [])

    def test_update_keeps_event_in_its_original_calendar(self):
        res = run(self.t["tuta_calendar_update_event"](
            list_id="S-2", elem_id="e2", summary="renamed"))
        self.assertEqual(res["status"], "updated")
        self.assertEqual(self.client.deleted, [("S-2", "e2")])
        self.assertEqual(self.client.created[0][0], GROUP2)
        self.assertEqual(res["calendar_id"], GROUP2)

    def test_update_can_move_event_to_other_calendar(self):
        run(self.t["tuta_calendar_update_event"](
            list_id="S-2", elem_id="e2", calendar_id=GROUP1))
        self.assertEqual(self.client.created[0][0], GROUP1)

    def test_update_unknown_calendar_errors_before_deleting(self):
        res = run(self.t["tuta_calendar_update_event"](
            list_id="S-2", elem_id="e2", calendar_id="nope"))
        self.assertIn("error", res)
        self.assertEqual(self.client.deleted, [])

    def test_update_failed_create_keeps_original_event(self):
        from tuta.api import TutaAPIError
        self.client.fail_create = TutaAPIError(403, "read only")
        res = run(self.t["tuta_calendar_update_event"](
            list_id="S-2", elem_id="e2", calendar_id=GROUP1))
        self.assertIn("error", res)
        self.assertEqual(self.client.deleted, [])  # stary event nietknięty

    def test_update_failed_delete_after_create_reports_duplicate(self):
        from tuta.api import TutaAPIError
        self.client.fail_delete = TutaAPIError(500, "boom")
        res = run(self.t["tuta_calendar_update_event"](
            list_id="S-2", elem_id="e2", summary="renamed"))
        # nie "error": model nie powinien ponawiać (to utworzyłoby trzecią kopię)
        self.assertNotIn("error", res)
        self.assertEqual(res["status"], "updated_with_duplicate")
        self.assertEqual(res["new_elem_id"], "new-" + GROUP2)
        self.assertEqual((res["old_list_id"], res["old_elem_id"]), ("S-2", "e2"))
        self.assertIn("warning", res)
        self.assertEqual(len(self.client.created), 1)

    def test_create_without_calendar_id_errors_when_default_calendar_failed(self):
        self.client.fail_roots[GROUP1] = RuntimeError("403 denied")
        res = run(self.t["tuta_calendar_create_event"](
            summary="a", start="2026-01-02T10:00:00", end="2026-01-02T11:00:00"))
        self.assertIn("error", res)
        self.assertEqual(self.client.created, [])  # nie ląduje we współdzielonym kalendarzu

    def test_list_events_explicit_skipped_calendar_reports_reason(self):
        self.client.fail_roots[GROUP2] = RuntimeError("403 denied")
        res = run(self.t["tuta_calendar_list_events"](calendar_id=GROUP2))
        self.assertIn("403 denied", res["error"])

    def test_delete_with_skipped_calendar_id_reports_reason(self):
        self.client.fail_roots[GROUP2] = RuntimeError("403 denied")
        res = run(self.t["tuta_calendar_delete_event"](
            list_id="S-2", elem_id="e2", calendar_id=GROUP2))
        self.assertIn("403 denied", res["error"])
        self.assertEqual(self.client.deleted, [])

    def test_update_of_event_in_skipped_calendar_reports_reason(self):
        self.client.fail_roots[GROUP2] = RuntimeError("403 denied")
        res = run(self.t["tuta_calendar_update_event"](
            list_id="S-2", elem_id="e2", summary="x"))
        self.assertIn("403 denied", res["error"])
        self.assertEqual(self.client.deleted, [])

    def test_list_events_returns_loaded_calendars_and_reports_failed_one(self):
        self.client.fail_lists["S-2"] = RuntimeError("403")
        res = run(self.t["tuta_calendar_list_events"]())
        self.assertEqual([e["elem_id"] for e in res["events"]], ["e1"])
        self.assertEqual([s["calendar_id"] for s in res["skipped_calendars"]], [GROUP2])

    def test_list_events_explicit_calendar_failure_is_an_error(self):
        from tuta.api import TutaAPIError
        self.client.fail_lists["S-2"] = TutaAPIError(403, "denied")
        res = run(self.t["tuta_calendar_list_events"](calendar_id=GROUP2))
        self.assertIn("error", res)

    def test_list_events_skips_broken_calendar_at_load(self):
        self.client.fail_roots[GROUP2] = RuntimeError("403")
        res = run(self.t["tuta_calendar_list_events"]())
        self.assertEqual([e["elem_id"] for e in res["events"]], ["e1"])

    def test_delete_does_not_fetch_calendar_names(self):
        run(self.t["tuta_calendar_delete_event"](
            list_id="S-2", elem_id="e2", calendar_id=GROUP2))
        self.assertEqual(self.client.info_requests, 0)

    def test_list_calendars_fetches_names(self):
        run(self.t["tuta_calendar_list_calendars"]())
        self.assertGreater(self.client.info_requests, 0)


if __name__ == "__main__":
    unittest.main()
