"""Real-time Research Telemetry Collector & Exporter for Riley.

Captures objective per-turn latency, retrieval strategy, Conversation Friction Index (CFI),
prosody adaptation, multi-slot fast-track savings, cognitive-load reduction, hallucination
interceptions, and browser-measured TTFA & barge-in cut latencies.

Exports directly to JSON or CSV for quantitative research paper analysis.
"""
from __future__ import annotations

import collections
import csv
import datetime as dt
import io
import json
import os
import statistics
import threading
from pathlib import Path
from typing import Any

_TELEMETRY_PATH = Path(__file__).resolve().parent.parent / "data" / "research_telemetry.jsonl"


def _percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = int(round((p / 100.0) * (len(ordered) - 1)))
    idx = max(0, min(len(ordered) - 1, idx))
    return round(ordered[idx], 2)


class TelemetryStore:
    def __init__(self, maxlen: int = 1000) -> None:
        self._lock = threading.Lock()
        self._turns: collections.deque[dict[str, Any]] = collections.deque(maxlen=maxlen)
        self._client_events: collections.deque[dict[str, Any]] = collections.deque(maxlen=maxlen)
        self._load_recent()

    @staticmethod
    def _disk_enabled() -> bool:
        return not bool(os.environ.get("PYTEST_CURRENT_TEST"))

    def _load_recent(self) -> None:
        if not self._disk_enabled() or not _TELEMETRY_PATH.exists():
            return
        try:
            lines = _TELEMETRY_PATH.read_text(encoding="utf-8").splitlines()[-400:]
            for line in lines:
                if not line.strip():
                    continue
                row = json.loads(line)
                if row.get("kind") == "client":
                    self._client_events.append(row)
                else:
                    self._turns.append(row)
        except Exception:
            pass

    def _append_disk(self, row: dict[str, Any]) -> None:
        if not self._disk_enabled():
            return
        try:
            _TELEMETRY_PATH.parent.mkdir(parents=True, exist_ok=True)
            with _TELEMETRY_PATH.open("a", encoding="utf-8") as f:
                f.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
        except Exception:
            pass

    def record_turn(self, event: dict[str, Any]) -> dict[str, Any]:
        row = {
            "kind": "turn",
            "timestamp": dt.datetime.now(dt.timezone.utc).isoformat(),
            **event,
        }
        with self._lock:
            self._turns.append(row)
        self._append_disk(row)
        return row

    def record_client_event(self, event: dict[str, Any]) -> dict[str, Any]:
        row = {
            "kind": "client",
            "timestamp": dt.datetime.now(dt.timezone.utc).isoformat(),
            **event,
        }
        with self._lock:
            self._client_events.append(row)
        self._append_disk(row)
        return row

    def summary(self) -> dict[str, Any]:
        with self._lock:
            turns = list(self._turns)
            clients = list(self._client_events)

        turn_lat = [float(t["turn_latency_ms"]) for t in turns if t.get("turn_latency_ms") is not None]
        ret_lat = [float(t["retrieval_latency_ms"]) for t in turns if t.get("retrieval_latency_ms") is not None]
        cfis = [float(t["cfi"]) for t in turns if t.get("cfi") is not None]
        cog_red = [float(t["cognitive_load_reduction_pct"]) for t in turns if float(t.get("cognitive_load_reduction_pct") or 0) > 0]
        ttfas = [float(c["ttfa_ms"]) for c in clients if c.get("ttfa_ms") is not None]
        barges = [float(c["barge_in_cut_ms"]) for c in clients if c.get("barge_in_cut_ms") is not None]

        strat_counts = collections.Counter(t["retrieval_strategy"] for t in turns if t.get("retrieval_strategy"))
        prosody_counts = collections.Counter(t["prosody_mode"] for t in turns if t.get("prosody_mode"))
        lang_counts = collections.Counter(t["language_mode"] for t in turns if t.get("language_mode"))

        from app.db.async_logger import audit_queue
        from app.provider_search import get_geo_mirror_health

        return {
            "total_turns": len(turns),
            "unique_sessions": len({t.get("session_id") or t.get("call_id") for t in turns if t.get("session_id") or t.get("call_id")}),
            "turn_latency_ms": {
                "mean": round(statistics.mean(turn_lat), 2) if turn_lat else 0.0,
                "p50": _percentile(turn_lat, 50),
                "p95": _percentile(turn_lat, 95),
            },
            "retrieval_latency_ms": {
                "mean": round(statistics.mean(ret_lat), 2) if ret_lat else 0.0,
                "p50": _percentile(ret_lat, 50),
                "p95": _percentile(ret_lat, 95),
            },
            "ttfa_ms": {
                "count": len(ttfas),
                "mean": round(statistics.mean(ttfas), 2) if ttfas else 0.0,
                "p95": _percentile(ttfas, 95),
            },
            "barge_in_cut_ms": {
                "count": len(barges),
                "mean": round(statistics.mean(barges), 2) if barges else 0.0,
                "p95": _percentile(barges, 95),
            },
            "friction": {
                "mean_cfi": round(statistics.mean(cfis), 3) if cfis else 0.0,
                "max_cfi": round(max(cfis), 3) if cfis else 0.0,
                "high_friction_turns": sum(1 for v in cfis if v >= 0.35),
            },
            "fast_track": {
                "turns_saved_total": sum(int(t.get("fast_track_turns_saved") or 0) for t in turns),
                "multislot_utterances": sum(1 for t in turns if int(t.get("slots_extracted_count") or 0) >= 2),
            },
            "cognitive_load": {
                "condensed_listings": len(cog_red),
                "mean_word_reduction_pct": round(statistics.mean(cog_red), 1) if cog_red else 0.0,
            },
            "safety": {
                "hallucinations_intercepted": sum(1 for t in turns if t.get("hallucination_intercepted")),
                "verified_bookings_saved": sum(1 for t in turns if t.get("booking_verified")),
                "medicine_requests_refused": sum(1 for t in turns if t.get("medicine_refused")),
            },
            "retrieval_strategies": [{"label": k, "total": v} for k, v in strat_counts.most_common()],
            "prosody_modes": [{"label": k, "total": v} for k, v in prosody_counts.most_common()],
            "languages": [{"label": k, "total": v} for k, v in lang_counts.most_common()],
            "audit_queue": audit_queue.stats(),
            "geo_mirrors": get_geo_mirror_health(),
            "recent_turns": turns[-25:][::-1],
        }

    def export_rows(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._turns) + list(self._client_events)

    def export_csv(self) -> str:
        rows = self.export_rows()
        fields = [
            "timestamp", "kind", "call_id", "task_type", "intake_stage", "booking_stage",
            "language_mode", "turn_latency_ms", "retrieval_latency_ms", "retrieval_strategy",
            "cfi", "prosody_mode", "speech_rate", "slots_extracted_count",
            "fast_track_turns_saved", "cognitive_load_reduction_pct",
            "hallucination_intercepted", "booking_verified", "ttfa_ms", "barge_in_cut_ms",
        ]
        buf = io.StringIO()
        writer = csv.DictWriter(buf, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow(row)
        return buf.getvalue()


telemetry_store = TelemetryStore()
