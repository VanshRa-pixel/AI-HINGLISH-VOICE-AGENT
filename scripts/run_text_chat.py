"""
Fastest way to test the agent end-to-end: pure text, no microphone/speaker,
no telephony. Exercises the exact same LLM + tool-calling + Supabase logging
path as the voice pipeline (see app/main.py's TextOnlySession), just typed
in a terminal instead of spoken.

Usage:
    python scripts/run_text_chat.py
    python scripts/run_text_chat.py --caller-id "+15551234567"

Type 'quit' or Ctrl+C to end.
"""
from __future__ import annotations

import argparse
import asyncio
import sys

sys.path.insert(0, ".")

from app.main import TextOnlySession


async def main(caller_id: str) -> None:
    session = TextOnlySession(caller_id)
    print(f"\n💬 Text chat started (caller: {caller_id}). Type 'quit' to end.\n")
    print("Agent: Hi, thanks for calling! I'm Riley, your virtual assistant. How can I help you today?\n")

    while True:
        try:
            user_input = input("You: ").strip()
        except (KeyboardInterrupt, EOFError):
            break
        if user_input.lower() in {"quit", "exit"}:
            break
        if not user_input:
            continue

        reply = await session.send(user_input)
        print(f"Agent: {reply}\n")

    print("\n📴 Chat ended. Conversation and booking records saved to the configured database.\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Text-only terminal chat with the voice agent")
    parser.add_argument("--caller-id", default="+10000000000")
    args = parser.parse_args()
    asyncio.run(main(args.caller_id))
