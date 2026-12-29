"""Regression: the hotel flow must not loop on 'I found N hotels' after a hotel is chosen."""
import asyncio
import pytest

from app.hotel_flow import match_hotel_choice, format_hotel_reply

OPTS = [
    {"name": "Hotel Twamev Dwarka", "id": "csvhotel:a", "rating": 4.2},
    {"name": "Hotel O by OYO Small Town", "id": "csvhotel:b", "rating": 3.9},
    {"name": "The Grand Uddhav", "id": "csvhotel:c", "rating": 4.0},
]


@pytest.mark.parametrize("text,idx", [
    ("I choose Hotel Twamev Dwarka", 0), ("2", 1), ("number 3", 2), ("the second one", 1),
    ("first", 0), ("grand uddhav", 2), ("I choose The Grand Uddhav", 2), ("twamev", 0),
])
def test_choice_matching(text, idx):
    assert match_hotel_choice(text, OPTS) is OPTS[idx]


@pytest.mark.parametrize("text", ["110059", "rating 4", "lower rating", "hello", "9"])
def test_non_choices_return_none(text):
    assert match_hotel_choice(text, OPTS) is None


def test_format_mentions_how_to_choose_and_names():
    out = format_hotel_reply({"postal_code": "110059", "count": 3, "options": OPTS})
    assert "Hotel Twamev Dwarka" in out and "number or name" in out


def _session(monkeypatch):
    import api.web as web

    class FakeRepo:
        def get_or_create_customer(self, k): return {"id": "c1", "full_name": None, "phone_number": None}
        def start_call(self, *a, **k): return {"id": "call1"}
        def log_chat_turn(self, *a, **k): pass
        def end_call(self, *a, **k): pass
    import app.db.supabase_client as sc
    monkeypatch.setattr(sc, "repo", FakeRepo())
    return web.WebChatSession("test")


def test_full_hotel_flow_does_not_loop(monkeypatch):
    import app.llm.llm_engine as eng

    async def fake_generate(*a, **k):      # LLM must NOT be used for search/selection
        raise AssertionError("LLM called during deterministic hotel steps")
        yield ""
    monkeypatch.setattr(eng.llm_engine, "generate_reply", fake_generate)
    s = _session(monkeypatch)

    async def run():
        assert "guests" in await s.send("I need a hotel")
        assert "PIN" in await s.send("2")
        assert "rating" in await s.send("110059")
        listing = await s.send("3")
        assert "Which hotel would you like" in listing and s.intake_stage == "hotel_select"
        assert s.cards and s.cards[0]["type"] == "providers"
        # asking again must NOT re-run the search / repeat the 'I found' text
        again = await s.send("hmm")
        assert "I found" not in again and s.intake_stage == "hotel_select"
        name = s.hotel_options[0]["name"]
        reply = await s.send("I choose " + name)
        assert "I found" not in reply and "check-in" in reply and name in reply
        assert s.intake_stage == "ready" and s.selected_hotel["name"] == name
        assert any("Do NOT search for hotels again" in m.get("content", "") for m in s.conversation)
    asyncio.run(run())


def test_can_change_pin_or_rating_before_choosing(monkeypatch):
    s = _session(monkeypatch)

    async def run():
        await s.send("hotel"); await s.send("2"); await s.send("110059"); await s.send("3")
        first_count = len(s.hotel_options)
        out = await s.send("rating 4.5")
        assert s.rating_preference == 4.5 and s.intake_stage == "hotel_select"
        assert all(h["rating"] >= 4.5 for h in s.hotel_options)
        out = await s.send("110078")
        assert s.postal_code == "110078" and s.intake_stage == "hotel_select"
    asyncio.run(run())


# ---------------------------------------------------------------- dentist flow (supplied CSV in the database)
def test_dentist_flow_picks_from_list_then_books_and_saves_summary(tmp_path, monkeypatch):
    from pathlib import Path
    import app.llm.llm_engine as eng
    import app.booking_calendar as bc
    import app.db.supabase_client as sc
    import app.llm.tools as tools
    import app.call_summary as cs
    from app.config import settings
    import api.web as web

    db_file = str(Path(tmp_path) / "dentist_flow.sqlite3")
    monkeypatch.setattr(settings, "storage_backend", "sqlite")
    monkeypatch.setattr(settings, "sqlite_path", db_file)
    sqlite_repo = sc.SQLiteRepo(db_file)
    monkeypatch.setattr(sc, "repo", sqlite_repo)
    monkeypatch.setattr(tools, "repo", sqlite_repo)
    monkeypatch.setattr(bc.calendar_service, "path", Path(db_file))
    bc.calendar_service.__init__()

    s = web.WebChatSession("test-dentist-session")
    saved = {}
    orig_save = cs.save_booking_record
    def spy_save(call_id, booking_id, summary, repo=None):
        orig_save(call_id, booking_id, summary, repo)
        saved.update(b=booking_id, s=summary)
    monkeypatch.setattr(cs, "save_booking_record", spy_save)
    monkeypatch.setattr(s, "_refresh_call_summary", lambda: asyncio.sleep(0))

    async def fail_if_llm_called(*a, **k):
        raise AssertionError("Deterministic dentist booking flow must not rely on LLM tool-calling")
        yield ""
    monkeypatch.setattr(eng.llm_engine, "generate_reply", fail_if_llm_called)

    async def run():
        assert "PIN" in await s.send("I need a dentist")
        assert "rating" in await s.send("110001")
        listing = await s.send("4.5")
        assert "Which dentist would you like" in listing and s.intake_stage == "dentist_select"
        assert s.cards and s.cards[0]["type"] == "providers"
        again = await s.send("hmm")
        assert "I found" not in again and s.intake_stage == "dentist_select"
        name = s.dentist_options[0]["name"]
        reply = await s.send("I choose " + name)
        assert "date and time" in reply and s.intake_stage == "ready"
        assert any("Do NOT search for dentists again" in m.get("content", "") for m in s.conversation)
        assert "full name" in (await s.send("tomorrow 11 am")).lower()
        assert "10-digit" in (await s.send("Asha Rao")).lower()
        assert "is that correct" in (await s.send("9876543210")).lower()
        assert "should i save this booking" in (await s.send("yes")).lower()
        final = await s.send("yes")
        assert "saved to riley's calendar" in final.lower()
        card = next(c for c in s.cards if c["type"] == "booking")
        assert card["calendar_saved"] and name in card["summary"] and card["record_url"].endswith(f"/{saved['b']}/record")
        assert bc.calendar_service.get_booking(saved["b"])["status"] == "demo_confirmed"
    asyncio.run(run())


def test_dentist_pin_not_in_list_falls_back_to_locality_question(monkeypatch):
    s = _session(monkeypatch)

    async def run():
        await s.send("dentist")
        reply = await s.send("400001")          # not a Delhi PIN: not in the supplied list
        assert "locality" in reply.lower() and s.intake_stage == "locality"
    asyncio.run(run())
