"""Generate 5 publication-grade 300 DPI Matplotlib figures from experiment_summary.json.

Usage:
  /Users/vanshrajput/.gemini/antigravity/brain/af89c89e-78ae-427b-9239-e6ea367b4a00/scratch/docvenv/bin/python \
      scripts/generate_paper_figures.py
"""
from __future__ import annotations

import json
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

PROJECT_ROOT = Path(__file__).resolve().parent.parent
RESULTS_DIR = PROJECT_ROOT / "research_results"
FIG_DIR = RESULTS_DIR / "figures"
FIG_DIR.mkdir(parents=True, exist_ok=True)

# IEEE/Springer clean visual styling
plt.rcParams.update({
    "font.family": "DejaVu Sans",
    "font.size": 10.5,
    "axes.titlesize": 12,
    "axes.titleweight": "bold",
    "axes.labelsize": 10.5,
    "axes.edgecolor": "#cbd5e1",
    "axes.linewidth": 0.9,
    "grid.color": "#e2e8f0",
    "grid.linestyle": "--",
    "grid.alpha": 0.75,
    "figure.facecolor": "white",
    "axes.facecolor": "#fcfcff",
})

C_BASE = "#94a3b8"     # Neutral slate for baselines
C_VIOLET = "#6d28d9"   # Primary Riley proposed violet
C_MINT = "#0d9488"     # Secondary accent teal/mint
C_PINK = "#db2777"     # Friction / alert magenta
C_AMBER = "#d97706"    # Warm accent amber


def _bar_labels(ax, bars, fmt="{:.1f}", dy=1.5):
    for b in bars:
        h = b.get_height()
        ax.text(
            b.get_x() + b.get_width() / 2.0,
            h + dy,
            fmt.format(h),
            ha="center",
            va="bottom",
            fontsize=9.2,
            fontweight="bold",
            color="#1e293b",
        )


def fig1_neurosymbolic(data: dict) -> None:
    e1 = data["experiment_1_neurosymbolic_ablation"]
    b = e1["baseline_pure_qwen3b"]
    p = e1["proposed_neurosymbolic_riley"]

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(11.2, 4.4), gridspec_kw={"width_ratios": [1.55, 1.0]})

    metrics = ["Task Completion\nRate (TCR ↑)", "Safety & Validation\nAccuracy (↑)", "Hallucinated Booking\nRate (HBR ↓)"]
    base_vals = [b["task_completion_rate_pct"], b["safety_accuracy_pct"], b["hallucinated_booking_rate_pct"]]
    prop_vals = [p["task_completion_rate_pct"], p["safety_accuracy_pct"], p["hallucinated_booking_rate_pct"]]

    x = np.arange(len(metrics))
    w = 0.34
    bars1 = ax1.bar(x - w / 2, base_vals, w, label="Baseline: Pure Local qwen2.5:3b", color=C_BASE, edgecolor="#64748b")
    bars2 = ax1.bar(x + w / 2, prop_vals, w, label="Proposed: Hybrid Neuro-Symbolic Riley", color=C_VIOLET, edgecolor="#4c1d95")
    ax1.set_xticks(x)
    ax1.set_xticklabels(metrics)
    ax1.set_ylim(0, 128)
    ax1.set_ylabel("Percentage (%)")
    ax1.set_title("(a) Reliability & Safety Ablation (12 Live Scenarios)")
    ax1.grid(axis="y")
    ax1.set_axisbelow(True)
    ax1.legend(frameon=True, facecolor="white", edgecolor="#e2e8f0", loc="upper center", ncol=2, fontsize=8.4)
    _bar_labels(ax1, bars1, "{:.1f}%", dy=2.2)
    _bar_labels(ax1, bars2, "{:.1f}%", dy=2.2)

    lat_labels = ["Pure Local\nqwen2.5:3b", "Proposed Hybrid\nRiley"]
    lat_vals = [b["mean_turn_latency_ms"], p["mean_turn_latency_ms"]]
    bars3 = ax2.bar(lat_labels, lat_vals, width=0.46, color=[C_BASE, C_MINT], edgecolor=["#64748b", "#0f766e"])
    ax2.set_yscale("log")
    ax2.set_ylabel("Mean Turn Latency (ms, log scale)")
    ax2.set_title("(b) End-to-End Turn Latency")
    ax2.grid(axis="y")
    ax2.set_axisbelow(True)
    ymax = max(lat_vals) * 3.5 if max(lat_vals) > 0 else 100
    ax2.set_ylim(0.5, ymax)
    for bar, val in zip(bars3, lat_vals):
        ax2.text(
            bar.get_x() + bar.get_width() / 2.0,
            val * 1.22,
            f"{val:.1f} ms",
            ha="center",
            va="bottom",
            fontsize=9.5,
            fontweight="bold",
            color="#1e293b",
        )

    fig.suptitle("Experiment 1: Neuro-Symbolic Guardrails vs. Pure 3B Local LLM", fontsize=13.5, fontweight="bold", y=1.01)
    fig.tight_layout()
    fig.savefig(FIG_DIR / "fig1_neurosymbolic_ablation.png", dpi=300, bbox_inches="tight")
    plt.close(fig)


def fig2_latency_speedup(data: dict) -> None:
    e2 = data["experiment_2_latency_and_geo_racing"]
    stall = e2.get("tail_latency_stall_stress_ms") or {}

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(12.0, 4.6), gridspec_kw={"width_ratios": [1.5, 1.0]})

    geo_labels = [
        "Stalled Overpass\n(Sequential)",
        "Hedged Race\n(1.6s Hedge)",
        "Circuit-Breaker\nBypass",
        "Live Cold\nHedged OSM",
        "Persistent\nDisk Cache",
        "In-Memory\nHot Cache",
    ]
    geo_vals = [
        max(0.1, stall.get("sequential_stall_ms") or e2["sequential_overpass_baseline_ms"]["mean"]),
        max(0.1, stall.get("hedged_race_ms") or e2["proposed_hedged_cold_ms"]["mean"]),
        max(0.1, stall.get("circuit_breaker_bypass_ms") or e2["proposed_hedged_cold_ms"]["mean"]),
        max(0.1, e2["proposed_hedged_cold_ms"]["mean"]),
        max(0.1, e2["proposed_disk_cache_ms"]["mean"]),
        max(0.05, e2["proposed_ram_cache_ms"]["mean"]),
    ]
    colors1 = [C_BASE, C_PINK, C_AMBER, C_VIOLET, C_MINT, "#2563eb"]
    b1 = ax1.bar(geo_labels, geo_vals, width=0.56, color=colors1)
    ax1.set_yscale("log")
    ax1.set_ylabel("Retrieval Latency (ms, log scale)")
    ax1.set_title("(a) Geo-Discovery Tail-Latency Protection & Persistent Cache")
    ax1.grid(axis="y")
    ax1.set_axisbelow(True)
    ax1.tick_params(axis="x", labelsize=8.6)
    ax1.set_ylim(0.03, max(geo_vals) * 5.0)
    for bar, v in zip(b1, geo_vals):
        lbl = f"{v:.2f} ms" if v < 10 else f"{v:.0f} ms"
        ax1.text(bar.get_x() + bar.get_width() / 2, v * 1.28, lbl, ha="center", va="bottom", fontsize=8.4, fontweight="bold")

    sb = e2["supabase_turn_logging_ms"]
    csv_m = e2["csv_in_memory_index_ms"]
    db_labels = ["Remote DB Sync\nLog (Baseline)", "Async Audit\nQueue (Proposed)", "NCR Hotels\nCSV Index (1,610)", "Delhi Dentists\nCSV Index (413)"]
    db_vals = [
        max(0.005, sb["sync_baseline_mean"]),
        max(0.005, sb["async_queue_mean"]),
        max(0.005, csv_m["hotel_ncr_1610_mean"]),
        max(0.005, csv_m["dentist_delhi_413_mean"]),
    ]
    b2 = ax2.bar(db_labels, db_vals, width=0.52, color=[C_BASE, C_MINT, C_VIOLET, C_AMBER])
    ax2.set_yscale("log")
    ax2.set_ylabel("Critical-Path Latency (ms, log scale)")
    ax2.set_title("(b) Async Audit Write Queue & In-Memory CSV Index")
    ax2.grid(axis="y")
    ax2.set_axisbelow(True)
    ax2.tick_params(axis="x", labelsize=8.6)
    ax2.set_ylim(0.003, max(db_vals) * 5.5)
    for bar, v in zip(b2, db_vals):
        lbl = f"{v:.3f} ms" if v < 1 else (f"{v:.2f} ms" if v < 10 else f"{v:.0f} ms")
        ax2.text(bar.get_x() + bar.get_width() / 2, v * 1.32, lbl, ha="center", va="bottom", fontsize=8.4, fontweight="bold")

    fig.suptitle("Experiment 2: Speculative Hedged Geo-Racing, Persistent Cache & Async DB Write Queue", fontsize=13, fontweight="bold", y=1.01)
    fig.tight_layout()
    fig.savefig(FIG_DIR / "fig2_geo_latency_speedup.png", dpi=300, bbox_inches="tight")
    plt.close(fig)


def fig3_multislot_hinglish(data: dict) -> None:
    e3 = data["experiment_3_hinglish_multislot"]
    tb = e3["turns_to_book"]
    domains = list(tb.keys())
    seq_t = [tb[d]["sequential"]["turns"] for d in domains]
    en_t = [tb[d]["oneshot_en"]["turns"] for d in domains]
    hi_t = [tb[d]["oneshot_hinglish"]["turns"] for d in domains]

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(11.2, 4.4), gridspec_kw={"width_ratios": [1.45, 1.0]})
    x = np.arange(len(domains))
    w = 0.25
    b1 = ax1.bar(x - w, seq_t, w, label="Sequential Baseline (1 slot/turn)", color=C_BASE)
    b2 = ax1.bar(x, en_t, w, label="Proposed One-Shot (English)", color=C_VIOLET)
    b3 = ax1.bar(x + w, hi_t, w, label="Proposed One-Shot (Hinglish)", color=C_MINT)
    ax1.set_xticks(x)
    ax1.set_xticklabels(domains)
    ax1.set_ylim(0, max(seq_t) + 3.0)
    ax1.set_ylabel("User Turns to Complete Booking (↓)")
    ax1.set_title("(a) Turns-to-Book Across Booking Domains")
    ax1.grid(axis="y")
    ax1.set_axisbelow(True)
    ax1.legend(frameon=True, facecolor="white", edgecolor="#e2e8f0", fontsize=8.8)
    _bar_labels(ax1, b1, "{:.0f}", dy=0.25)
    _bar_labels(ax1, b2, "{:.0f}", dy=0.25)
    _bar_labels(ax1, b3, "{:.0f}", dy=0.25)

    nlu_metrics = ["Slot\nPrecision", "Slot\nRecall", "Slot\nF1-Score", "Language\nID Acc."]
    nlu_vals = [
        e3["slot_precision_pct"],
        e3["slot_recall_pct"],
        e3["slot_f1_pct"],
        e3["language_classification_accuracy_pct"],
    ]
    b4 = ax2.bar(nlu_metrics, nlu_vals, width=0.5, color=[C_VIOLET, "#7c3aed", C_MINT, C_AMBER])
    ax2.set_ylim(0, 116)
    ax2.set_ylabel("Accuracy / Score (%)")
    ax2.set_title(f"(b) Bilingual NLU Accuracy ({e3['corpus_size']} Utterances)")
    ax2.grid(axis="y")
    ax2.set_axisbelow(True)
    _bar_labels(ax2, b4, "{:.1f}%", dy=2.2)

    fig.suptitle("Experiment 3: One-Shot Multi-Slot Hinglish / Indian Code-Switched Intake", fontsize=13.2, fontweight="bold", y=1.01)
    fig.tight_layout()
    fig.savefig(FIG_DIR / "fig3_multislot_hinglish_turns.png", dpi=300, bbox_inches="tight")
    plt.close(fig)


def fig4_cfapc_prosody(data: dict) -> None:
    e4 = data["experiment_4_cfapc_prosody"]
    traj = e4["trajectory"]
    cog = e4["cognitive_load"]

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(11.8, 4.6), gridspec_kw={"width_ratios": [1.25, 1.0]})

    xs = np.arange(1, len(traj) + 1)
    cfis = [t["cfi"] for t in traj]
    rates = [t["speech_rate"] for t in traj]

    ax1_r = ax1.twinx()
    l1 = ax1.plot(xs, cfis, marker="o", linewidth=2.4, color=C_PINK, label="Conversation Friction Index (CFI)")
    ax1.fill_between(xs, cfis, alpha=0.14, color=C_PINK)
    l2 = ax1_r.plot(xs, rates, marker="s", linewidth=2.4, linestyle="--", color=C_VIOLET, label="CF-APC Speech Rate (×)")

    ax1.set_xticks(xs)
    ax1.set_xticklabels([f"T{i}" for i in xs])
    ax1.set_xlabel("Dialogue Turn (T3: Barge-In, T4: Invalid Input, T7: Phone Readback)")
    ax1.set_ylabel("Friction Index (CFI ∈ [0, 1])", color=C_PINK)
    ax1_r.set_ylabel("Adaptive Speech Rate (×)", color=C_VIOLET)
    ax1.set_ylim(-0.02, 0.72)
    ax1_r.set_ylim(0.76, 1.12)
    ax1.grid(True)
    ax1.set_title("(a) Dynamic CFI & Speech-Rate Trajectory")
    lines = l1 + l2
    labels = [l.get_label() for l in lines]
    ax1.legend(lines, labels, loc="upper right", frameon=True, facecolor="white", edgecolor="#e2e8f0", fontsize=8.5)

    doms = [c["domain"].replace(" (", "\n(") for c in cog]
    static_w = [c["static_words"] for c in cog]
    top3_w = [c["cfapc_top3_words"] for c in cog]
    top2_w = [c["cfapc_friction_top2_words"] for c in cog]

    x2 = np.arange(len(doms))
    w = 0.25
    b1 = ax2.bar(x2 - w, static_w, w, label="Static Full Readout", color=C_BASE)
    b2 = ax2.bar(x2, top3_w, w, label="CF-APC Concise Top-3", color=C_VIOLET)
    b3 = ax2.bar(x2 + w, top2_w, w, label="CF-APC High-Friction Top-2", color=C_MINT)
    ax2.set_xticks(x2)
    ax2.set_xticklabels(doms, fontsize=9)
    ax2.set_ylabel("Spoken Word Count (↓ Cognitive Load)")
    ax2.set_ylim(0, max(static_w) * 1.24)
    ax2.set_title("(b) Audio-Channel Cognitive Load Mitigation")
    ax2.grid(axis="y")
    ax2.set_axisbelow(True)
    ax2.legend(frameon=True, facecolor="white", edgecolor="#e2e8f0", fontsize=8.3)
    _bar_labels(ax2, b1, "{:.0f}", dy=2.5)
    _bar_labels(ax2, b2, "{:.0f}", dy=2.5)
    _bar_labels(ax2, b3, "{:.0f}", dy=2.5)

    fig.suptitle("Experiment 4: Context- & Friction-Adaptive Paraverbal Controller (CF-APC)", fontsize=13.2, fontweight="bold", y=1.01)
    fig.tight_layout()
    fig.savefig(FIG_DIR / "fig4_cfapc_prosody_cognitive_load.png", dpi=300, bbox_inches="tight")
    plt.close(fig)


def fig5_dataset_distribution(data: dict) -> None:
    ds = data["dataset_stats"]
    h_rat = ds["hotels"]["ratings"]
    d_rat = ds["dentists"]["ratings"]

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(11.0, 4.2))
    bins = np.arange(1.0, 5.25, 0.25)

    ax1.hist(h_rat, bins=bins, color=C_VIOLET, alpha=0.82, edgecolor="white")
    ax1.axvline(ds["hotels"]["mean_rating"], color=C_PINK, linestyle="--", linewidth=2, label=f"Mean = {ds['hotels']['mean_rating']}/5")
    ax1.set_title(f"(a) NCR Hotels ({ds['hotels']['total_rows']:,} listings · {ds['hotels']['unique_pins']} PINs)")
    ax1.set_xlabel("Verified Source Rating (out of 5)")
    ax1.set_ylabel("Number of Hotels")
    ax1.grid(axis="y")
    ax1.legend(frameon=True, facecolor="white")

    ax2.hist(d_rat, bins=bins, color=C_MINT, alpha=0.85, edgecolor="white")
    ax2.axvline(ds["dentists"]["mean_rating"], color=C_AMBER, linestyle="--", linewidth=2, label=f"Mean = {ds['dentists']['mean_rating']}/5")
    ax2.set_title(f"(b) Delhi Dentists ({ds['dentists']['total_rows']:,} clinics · {ds['dentists']['unique_pins']} PINs)")
    ax2.set_xlabel("Verified Source Rating (out of 5)")
    ax2.set_ylabel("Number of Clinics")
    ax2.grid(axis="y")
    ax2.legend(frameon=True, facecolor="white")

    fig.suptitle("Curated Local Provider Datasets: Rating & PIN-Code Coverage", fontsize=13.2, fontweight="bold", y=1.01)
    fig.tight_layout()
    fig.savefig(FIG_DIR / "fig5_dataset_distribution.png", dpi=300, bbox_inches="tight")
    plt.close(fig)


def main() -> None:
    summary_path = RESULTS_DIR / "experiment_summary.json"
    data = json.loads(summary_path.read_text(encoding="utf-8"))
    fig1_neurosymbolic(data)
    fig2_latency_speedup(data)
    fig3_multislot_hinglish(data)
    fig4_cfapc_prosody(data)
    fig5_dataset_distribution(data)
    print("Generated 5 publication-grade 300 DPI figures in:", FIG_DIR)


if __name__ == "__main__":
    main()
