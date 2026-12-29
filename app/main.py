"""
Application entrypoint for Riley local voice agent and web dashboard.
No telephony provider is used; audio runs through the local microphone/speakers
or the browser voice interface.

Run with:
    uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
"""
from __future__ import annotations

import logging
import uuid
from pathlib import Path

from fastapi.staticfiles import StaticFiles

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, RedirectResponse
from pydantic import BaseModel, Field

from app.config import settings
from api.web import router as web_router

logging.basicConfig(level=settings.log_level)

app = FastAPI(title="Riley Local Voice Agent", version="2.0.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://127.0.0.1:8000",
        "http://localhost:8000",
        "http://127.0.0.1:3000",
        "http://localhost:3000",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.include_router(web_router)


@app.get("/health")
async def health():
    return {"status": "ok", "env": settings.app_env}


# ---------------------------------------------------------------
# Debug endpoint: exercise the LLM + tool-calling pipeline over
# plain text, without microphone audio. Useful for local testing
# and for a text-chat fallback channel.
# ---------------------------------------------------------------

class DebugChatRequest(BaseModel):
    session_id: str = Field(default_factory=lambda: f"debug-{uuid.uuid4()}")
    message: str = Field(min_length=1, max_length=4000)


_debug_sessions: dict[str, "TextOnlySession"] = {}


class TextOnlySession:
    """Same orchestration as CallSession but skips audio entirely."""

    def __init__(self, session_key: str) -> None:
        import datetime as dt
        import uuid

        from app.db.supabase_client import repo
        from app.llm.llm_engine import new_conversation

        customer = repo.get_or_create_customer(session_key)
        self.customer_id = customer["id"]

        call_row = repo.start_call(
            self.customer_id,
            call_sid=f"local-debug-{uuid.uuid4()}"
        )

        # IMPORTANT
        self.call_id = call_row["id"]

        from zoneinfo import ZoneInfo
        try:
            clinic_tz = ZoneInfo(settings.default_timezone)
        except Exception:
            clinic_tz = ZoneInfo("Asia/Kolkata")
        today_str = dt.datetime.now(clinic_tz).strftime("%Y-%m-%d (%A)")
        self.conversation = new_conversation(
            customer.get("full_name"),
            today_str,
    )

    async def send(self, message: str) -> str:
        from app.db.supabase_client import repo
        from app.llm.llm_engine import llm_engine

        self.conversation.append(
            {
                "role": "user",
                "content": message,
            }
        )

        repo.log_chat_turn(
            self.call_id,
            self.customer_id,
            "user",
            message,
        )

        def on_tool_call(name, args, result):
            repo.log_chat_turn(
                self.call_id,
                self.customer_id,
                "tool",
                f"{name}({args})",
                tool_name=name,
                tool_args=args,
                tool_result=result,
            )

        full_reply = ""

        async for token in llm_engine.generate_reply(
            self.conversation,
            self.customer_id,
            self.call_id,
            on_tool_call=on_tool_call,
        ):
            full_reply += token

        self.conversation.append(
            {
                "role": "assistant",
                "content": full_reply,
            }
        )

        repo.log_chat_turn(
            self.call_id,
            self.customer_id,
            "assistant",
            full_reply,
        )

        return full_reply


@app.post("/debug/chat")
async def debug_chat(req: DebugChatRequest):
    if settings.app_env.lower() == "production":
        from fastapi import HTTPException
        raise HTTPException(status_code=404, detail="Not found")
    if not req.session_id.strip() or not req.message.strip():
        from fastapi import HTTPException
        raise HTTPException(status_code=422, detail="session_id and message must not be empty")
    session = _debug_sessions.get(req.session_id)

    if session is None:
        session = TextOnlySession(req.session_id)
        _debug_sessions[req.session_id] = session

    reply = await session.send(req.message)

    return {
        "reply": reply,
    }


# Riley Stitch application pages. The voice assistant is the primary home screen.
_stitch_dir = Path(__file__).resolve().parent.parent / "web" / "stitch_pages"
_STITCH_ROUTES = {
    "/": "voice.html",
    "/people": "people.html",
    "/bookings": "bookings.html",
    "/insights": "insights.html",
    "/brain": "brain.html",
}
_ROUTE_ALIASES = {
    "/voice": "/",
    "/customers": "/people",
    "/conversations": "/people",
    "/analytics": "/insights",
    "/knowledge": "/brain",
    "/settings": "/brain",
}

@app.get("/", include_in_schema=False)
async def riley_home():
    return FileResponse(_stitch_dir / "voice.html")

for _route, _filename in list(_STITCH_ROUTES.items())[1:]:
    app.add_api_route(_route, lambda filename=_filename: FileResponse(_stitch_dir / filename),
                      methods=["GET"], include_in_schema=False)

for _alias, _target in _ROUTE_ALIASES.items():
    app.add_api_route(_alias, lambda target=_target: RedirectResponse(url=target, status_code=302),
                      methods=["GET"], include_in_schema=False)

# Serve the no-build HTML/CSS/JS dashboard from the same local FastAPI process.
_web_dir = Path(__file__).resolve().parent.parent / "web"
if _web_dir.exists():
    app.mount("/", StaticFiles(directory=str(_web_dir), html=True), name="web-dashboard")
