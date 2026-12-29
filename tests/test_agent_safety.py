from app.llm.llm_engine import LLMEngine, _is_confirmation, _is_denial, MUTATING_TOOLS


def test_confirmation_phrases_are_explicit():
    assert _is_confirmation("yes please")
    assert _is_confirmation("go ahead")
    assert not _is_confirmation("maybe later")
    assert not _is_confirmation("I need to ask my partner")


def test_declines_are_detected():
    assert _is_denial("no")
    assert _is_denial("no thanks")
    assert not _is_denial("not sure, tell me more")


def test_only_booking_writes_are_gated():
    assert MUTATING_TOOLS == {"book_appointment", "cancel_appointment", "reschedule_appointment", "create_calendar_booking"}
    engine = LLMEngine()
    assert engine._pending_actions == {}


def test_write_tool_waits_for_confirmation_before_execution(monkeypatch):
    import asyncio
    import app.llm.llm_engine as module

    engine = LLMEngine()
    executed = []

    def fake_book(service_name, staff_id, date, time, customer_id, call_id):
        executed.append((service_name, staff_id, date, time))
        return {"status": "booked", "appointment_id": "appt-test", "start_time": f"{date}T{time}:00"}

    monkeypatch.setitem(module.TOOL_IMPLEMENTATIONS, "book_appointment", fake_book)

    async def fake_chat(_client, _messages):
        return {"message": {"role": "assistant", "tool_calls": [{
            "function": {"name": "book_appointment", "arguments": {
                "service_name": "Dental Cleaning", "staff_id": "staff_001",
                "date": "2099-01-05", "time": "09:00"
            }}
        }]}}

    async def fake_stream(_client, messages):
        yield "Please confirm the appointment details."

    monkeypatch.setattr(engine, "_chat_once", fake_chat)
    monkeypatch.setattr(engine, "_stream_final_answer", fake_stream)

    async def run():
        conversation = [{"role": "system", "content": "system"}, {"role": "user", "content": "Book a cleaning"}]
        first_reply = "".join([token async for token in engine.generate_reply(conversation, "cust", "call-test")])
        assert "confirm" in first_reply.lower()
        assert executed == []
        assert "call-test" in engine._pending_actions

        conversation.extend([
            {"role": "assistant", "content": first_reply},
            {"role": "user", "content": "yes please"},
        ])
        second_reply = "".join([token async for token in engine.generate_reply(conversation, "cust", "call-test")])
        assert second_reply
        assert len(executed) == 1
        assert "call-test" not in engine._pending_actions

    asyncio.run(run())


def test_bundled_knowledge_base_has_no_fictional_provider_or_policy_data():
    from app.kb.knowledge_loader import kb
    assert kb.staff == []
    assert kb.services == []
    assert kb.policies_faq.get("policies") == {}
    assert kb.policies_faq.get("faq") == []


def test_legacy_sample_provider_and_faq_tools_are_not_exposed_to_llm():
    from app.llm.tools import TOOL_SCHEMAS
    exposed = {tool["function"]["name"] for tool in TOOL_SCHEMAS}
    assert not ({"check_availability", "book_appointment", "cancel_appointment",
                 "reschedule_appointment", "search_booking_options", "lookup_policy_or_faq"} & exposed)
