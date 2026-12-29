# Fix: hotel search stuck in "I found N hotels" loop

## Root cause
After the rating question, web.py injected a system message "Call search_csv_hotels NOW".
That message stayed in the conversation, so on every later turn (including "I choose <hotel>")
the model called search_csv_hotels again and llm_engine returned the same "I found N hotel
records..." text. The user could never get past the list.

## Fix
- `app/hotel_flow.py` (new): spoken result text + hotel choice matching (number, "second one", name, fuzzy name).
- `api/web.py`: hotel search now runs in code (no LLM decision) at the rating step; new `hotel_select`
  stage waits for the caller's choice. Caller can also say a new PIN or "rating 4.5" to re-search.
  After a choice -> "What are your check-in and check-out dates?" and the LLM continues with
  search_csv_hotels disabled. Removed the per-turn re-injection of the hotel list.
- `app/llm/llm_engine.py`: `disabled_tools` option (tool hidden from model and blocked if called).
- `app/llm/prompts.py`: rule that hotel search is never repeated after a choice.
- `tests/test_hotel_flow_no_loop.py`: regression tests.

## Unchanged limits
CSV has no coordinates/addresses/inventory: exact-PIN matches, sample prices, simulated calendar only.
