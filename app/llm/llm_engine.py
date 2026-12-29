"""Ollama orchestration with bounded tool execution and explicit human confirmation.

Mutating actions (book/cancel/reschedule) are staged on the first tool request and
executed only after a clear affirmative response from the caller. All tools are
allow-listed and each tool loop is bounded to prevent runaway agent behaviour.
"""
from __future__ import annotations
import asyncio
import functools
import inspect
import json
import logging
from typing import AsyncGenerator, Callable

import httpx

from app.config import settings
from app.hotel_flow import format_hotel_reply
from app.llm.prompts import build_system_prompt
from app.llm.tools import TOOL_SCHEMAS, TOOL_IMPLEMENTATIONS, CONTEXT_AWARE_TOOLS

logger = logging.getLogger("llm_engine")
MUTATING_TOOLS = {"book_appointment", "cancel_appointment", "reschedule_appointment", "create_calendar_booking"}
_CONFIRM_WORDS = {"yes", "yeah", "yep", "yup", "sure", "correct", "confirm", "confirmed", "proceed", "book it", "save it", "please do", "go ahead", "that's right", "that is right", "sounds good", "do it", "okay", "ok"}
_DENY_WORDS = {"no", "nope", "nah", "cancel that", "don't", "do not", "not now", "stop", "never mind", "nevermind"}


def _is_confirmation(text: str) -> bool:
    cleaned = " ".join(text.lower().strip().replace(".", " ").replace("!", " ").replace(",", " ").split())
    return cleaned in _CONFIRM_WORDS or any(cleaned.startswith(w + " ") for w in ("yes", "yeah", "yep", "sure", "confirm", "proceed", "go ahead", "please do", "okay", "ok"))


def _is_denial(text: str) -> bool:
    cleaned = " ".join(text.lower().strip().replace(".", " ").replace("!", " ").split())
    return cleaned in _DENY_WORDS or any(cleaned.startswith(w + " ") for w in ("no", "nope", "nah", "cancel that", "never mind", "nevermind"))


class LLMEngine:
    def __init__(self) -> None:
        self.base_url = settings.ollama_base_url.rstrip("/")
        self.model = settings.llm_model
        self._pending_actions: dict[str, dict] = {}

    def clear_pending_action(self, call_id: str) -> None:
        """Drop staged writes when a call ends or a session is discarded."""
        self._pending_actions.pop(call_id, None)

    def _build_context_tools(self, customer_id: str, call_id: str) -> dict[str, Callable]:
        bound = dict(TOOL_IMPLEMENTATIONS)
        for name in CONTEXT_AWARE_TOOLS:
            bound[name] = functools.partial(TOOL_IMPLEMENTATIONS[name], customer_id=customer_id, call_id=call_id)
        return bound

    async def _chat_once(self, client: httpx.AsyncClient, messages: list[dict], disabled_tools: frozenset = frozenset()) -> dict:
        resp = await client.post(
            f"{self.base_url}/api/chat",
            json={"model": self.model, "messages": messages,
                  "tools": [t for t in TOOL_SCHEMAS if t.get("function", {}).get("name") not in disabled_tools], "stream": False,
                  "options": {"temperature": settings.llm_temperature, "num_predict": settings.llm_max_tokens}},
            timeout=settings.llm_timeout_seconds,
        )
        resp.raise_for_status()
        payload = resp.json()
        if not isinstance(payload, dict) or not isinstance(payload.get("message", {}), dict):
            raise ValueError("Ollama returned an unexpected response format")
        return payload

    async def _stream_final_answer(self, client: httpx.AsyncClient, messages: list[dict]) -> AsyncGenerator[str, None]:
        async with client.stream(
            "POST", f"{self.base_url}/api/chat",
            json={"model": self.model, "messages": messages, "stream": True,
                  "options": {"temperature": settings.llm_temperature, "num_predict": settings.llm_max_tokens}},
            timeout=settings.llm_timeout_seconds,
        ) as resp:
            resp.raise_for_status()
            async for line in resp.aiter_lines():
                if not line:
                    continue
                try:
                    chunk = json.loads(line)
                except json.JSONDecodeError:
                    logger.warning("Ignoring malformed Ollama stream line")
                    continue
                token = chunk.get("message", {}).get("content", "")
                if token:
                    yield token
                if chunk.get("done"):
                    break

    @staticmethod
    def _latest_user_text(conversation: list[dict]) -> str:
        for message in reversed(conversation):
            if message.get("role") == "user":
                return str(message.get("content", ""))
        return ""

    async def generate_reply(self, conversation: list[dict], customer_id: str, call_id: str,
                             on_tool_call: Callable[[str, dict, dict], None] | None = None,
                             disabled_tools: set[str] | None = None) -> AsyncGenerator[str, None]:
        disabled = frozenset(disabled_tools or ())
        tools_bound = self._build_context_tools(customer_id, call_id)
        messages = list(conversation)
        latest_user = self._latest_user_text(conversation)
        pending = self._pending_actions.get(call_id)

        # Resolve a pending write only after the caller explicitly approves it.
        if pending and _is_confirmation(latest_user):
            self._pending_actions.pop(call_id, None)
            try:
                impl = tools_bound[pending["name"]]
                result = await asyncio.to_thread(impl, **pending["args"])
            except Exception as exc:  # fail closed; never claim success
                logger.exception("Confirmed action failed: %s", pending["name"])
                result = {"error": "The action could not be completed. Please check availability and try again."}
            if on_tool_call:
                on_tool_call(pending["name"], pending["args"], result)
            instruction = {"role": "system", "content": "The caller explicitly confirmed the pending action. Its real tool result is below. Do not call any more tools for this turn. Tell the caller the actual outcome; never claim success if the result contains an error. Tool result: " + json.dumps(result)}
            if messages:
                messages.insert(1 if messages[0].get("role") == "system" else 0, instruction)
            else:
                messages = [instruction]
            async with httpx.AsyncClient() as client:
                try:
                    async for token in self._stream_final_answer(client, messages):
                        yield token
                except (httpx.HTTPError, ValueError) as exc:
                    logger.exception("Could not generate confirmation response")
                    yield "I've processed your confirmation, but I couldn't generate a response. Please check the booking status before trying again."
            return

        # A clear rejection cancels the staged action and prevents a same-turn write.
        rejected_pending = bool(pending and _is_denial(latest_user))
        if rejected_pending:
            self._pending_actions.pop(call_id, None)
            messages.insert(1 if messages and messages[0].get("role") == "system" else 0,
                            {"role": "system", "content": "The caller declined the pending action. Do not execute any booking, cancellation, or rescheduling tool during this turn."})

        hotel_search_result = None
        async with httpx.AsyncClient() as client:
            for _ in range(max(1, settings.llm_max_tool_iterations)):
                try:
                    if disabled:
                        result = await self._chat_once(client, messages, disabled)
                    else:
                        result = await self._chat_once(client, messages)
                except (httpx.HTTPError, ValueError) as exc:
                    logger.exception("Ollama request failed")
                    yield "I'm having trouble reaching my local AI service right now. Please try again in a moment."
                    return
                message = result.get("message", {})
                tool_calls = message.get("tool_calls") or []
                if not tool_calls:
                    try:
                        async for token in self._stream_final_answer(client, messages):
                            yield token
                    except (httpx.HTTPError, ValueError):
                        logger.exception("Ollama response streaming failed")
                        yield "I'm sorry, I couldn't finish that response. Please try again."
                    return

                messages.append(message)
                staged_this_turn = False
                for call in tool_calls:
                    fn = call.get("function", {})
                    fn_name = fn.get("name", "")
                    raw_args = fn.get("arguments", {})
                    try:
                        args = raw_args if isinstance(raw_args, dict) else json.loads(raw_args or "{}")
                        if not isinstance(args, dict):
                            raise ValueError("Tool arguments must be a JSON object")
                    except (json.JSONDecodeError, TypeError, ValueError):
                        tool_result = {"error": "Invalid tool arguments. Ask the caller for the missing or corrected details."}
                        args = {}
                    else:
                        impl = tools_bound.get(fn_name)
                        if fn_name in disabled:
                            tool_result = {"error": f"'{fn_name}' is already done for this conversation. Do not call it again; continue with the next step."}
                        elif impl is None:
                            tool_result = {"error": f"Unknown tool '{fn_name}'. This tool is not permitted."}
                        elif fn_name in MUTATING_TOOLS and rejected_pending:
                            tool_result = {"status": "not_executed", "reason": "The caller declined the action."}
                        elif fn_name in MUTATING_TOOLS:
                            try:
                                inspect.signature(impl).bind(**args)
                            except TypeError as exc:
                                tool_result = {"error": f"Missing or invalid required tool arguments: {exc}. Ask the caller for the missing details; do not guess."}
                            else:
                                # Stage only one write per turn; never let multiple tool calls queue writes.
                                existing = self._pending_actions.get(call_id)
                                if existing:
                                    tool_result = {"status": "confirmation_required", "action": existing["name"],
                                                   "details": existing["args"], "message": "An action is already awaiting confirmation. Do not replace it; ask the caller to confirm or decline it."}
                                else:
                                    self._pending_actions[call_id] = {"name": fn_name, "args": args}
                                    staged_this_turn = True
                                    tool_result = {"status": "confirmation_required", "action": fn_name,
                                                   "details": args, "message": "No change has been made. Summarize these details and ask the caller to explicitly confirm. Execute only after a separate affirmative reply."}
                        else:
                            try:
                                tool_result = await asyncio.to_thread(impl, **args)
                            except Exception:
                                logger.exception("Tool execution failed: %s", fn_name)
                                tool_result = {"error": "The tool failed safely. Do not claim the requested action succeeded."}
                    if fn_name == "search_csv_hotels" and fn_name not in disabled:
                        hotel_search_result = tool_result
                    if on_tool_call:
                        try:
                            on_tool_call(fn_name, args, tool_result)
                        except Exception:
                            logger.exception("Tool audit callback failed")
                    messages.append({"role": "tool", "content": json.dumps(tool_result, default=str), "name": fn_name})
                if hotel_search_result is not None:
                    yield format_hotel_reply(hotel_search_result)
                    return
                if staged_this_turn:
                    try:
                        async for token in self._stream_final_answer(client, messages):
                            yield token
                    except (httpx.HTTPError, ValueError):
                        logger.exception("Could not generate confirmation prompt")
                        yield "I have not made any changes. Please confirm whether you want me to proceed with those details."
                    return

            yield "I'm having trouble completing that request safely. No further actions were taken. Please try again or ask for a team member."


def new_conversation(customer_name: str | None, today_str: str, task_context: str | None = None) -> list[dict]:
    return [{"role": "system", "content": build_system_prompt(customer_name, today_str, task_context)}]


llm_engine = LLMEngine()
