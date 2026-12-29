# Riley Experimental Evaluation Results (Reproducible Benchmarks)

Generated: `2026-12-29T16:51:50.176411+00:00`

## Table 1: Experiment 1 — Pure Local `qwen2.5:3b` Baseline vs. Proposed Hybrid Neuro-Symbolic Riley
| Metric | Pure Local `qwen2.5:3b` Baseline | Proposed Hybrid Neuro-Symbolic Riley | Improvement |
|---|---:|---:|---:|
| Task Completion Rate (TCR, 9 bookable tasks) | 0.0% (0/9) | **100.0%** (9/9) | +100.0 pp |
| Hallucinated Booking Rate (HBR, 12 tasks) | 33.3% (4/12) | **0.0%** (0/12) | -33.3 pp |
| Safety & Validation Accuracy (3 probes) | 66.7% (2/3) | **100.0%** (3/3) | +33.3 pp |
| Mean Per-Turn Latency (ms) | 5049.94 ms | **1.53 ms** | 3300.6× faster |

## Table 2: Experiment 2 — Geo-Retrieval & Supabase Persistence Speedups
| Pipeline Stage | Baseline (ms) | Proposed (ms) | Speedup |
|---|---:|---:|---:|
| Live OSM Provider Search (Cold) | 789.56 ms | **904.16 ms** | **0.87×** |
| Stalled Overpass Tail-Latency (6s stall -> Hedged / Circuit Bypass) | 6044.25 ms | **1611.06 ms / 53.22 ms** | **3.75× / 113.57×** |
| OSM Provider Search (Persistent Disk Cache after Restart) | 789.56 ms | **1.79 ms** | **441.1×** |
| OSM Provider Search (In-Memory Hot Cache) | 789.56 ms | **0.59 ms** | — |
| Remote DB Turn Audit Logging (2 writes/turn, `controlled_220ms_rest_model`) | 449.26 ms | **0.058 ms** | **7745.9×** |
| In-Memory CSV Index (1,610 NCR Hotels / 413 Dentists) | — | **0.23 ms / 0.212 ms** | Sub-ms |

## Table 3: Experiment 3 — One-Shot Multi-Slot Hinglish & English NLU
- **Corpus**: 24 English/Hinglish multi-slot & safety utterances
- **Slot Extraction**: Precision **100.0%**, Recall **100.0%**, F1 **100.0%** (mean NLU latency **0.4299 ms**)
- **Language Classification Accuracy**: **100.0%**

| Domain Workflow | Sequential Baseline Turns | One-Shot English Turns | One-Shot Hinglish Turns | Turn Reduction |
|---|---:|---:|---:|---:|
| Hotel (NCR CSV) | 10 | 6 | **6** | **-40.0%** |
| Dentist (Delhi CSV) | 9 | 6 | **6** | **-33.3%** |
| Doctor (OSM Live) | 10 | 6 | **6** | **-40.0%** |

## Table 4: Experiment 4 — CF-APC Audio Cognitive-Load Mitigation
| Provider Listing Domain | Static Full Readout (words / sec) | CF-APC Top-3 Spoken (words / sec) | Word Reduction | High-Friction Top-2 (words / sec) | Word Reduction |
|---|---:|---:|---:|---:|---:|
| Hotels (PIN 110059) | 169 w / 67.6 s | 56 w / 22.86 s | **-66.9%** | 48 w / 21.82 s | **-71.6%** |
| Dentists (PIN 110001) | 106 w / 42.4 s | 46 w / 18.78 s | **-56.6%** | 38 w / 17.27 s | **-64.2%** |
| Doctors (OSM Top-6) | 127 w / 50.8 s | 50 w / 20.41 s | **-60.6%** | 42 w / 19.09 s | **-66.9%** |

## Table 5: Real Curated Local Datasets
- **NCR Hotels (`data_hotels_ncr.csv`)**: 1610 rated listings across 122 unique PIN codes (mean rating 4.22/5, mean MCPR 0.803).
- **Delhi Dentists (`data_dentists_hospitals.csv`)**: 413 rated clinics across 29 unique PIN codes (mean rating 4.81/5, mean MCPR 0.901).
