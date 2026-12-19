# A-Share Short-Term Quantitative Execution, Signal Purification & Multi-Dimensional Verification Engine (v2.4)

[English](README.md) | [简体中文](README.zh-CN.md)

> **Privacy & Anti-Self-Deception Statement**: All private chat IDs, broker credentials, API keys, and `.env` configurations have been stripped. This repository publishes **19 real, sanitized production Python modules, regression test suites (25/25 passing), and the dark-mode copilot terminal UI**, along with our complete reverse-engineered stock-selection methodology, causal backtest engine, and honest statistical verification results.

![A-Share Short-Term Quantitative Execution Terminal](docs/screenshots/01-copilot-dashboard.png)

---

## 1. Engineering Philosophy: Scientific Falsification Before Live Capital

Most retail quantitative projects fail because of **lookahead bias, unmodeled transaction costs, and curve-fitting**. Before risking real capital, this system ran **51 independent entry-rule experiments** across daily K-lines (14), indicator rules (8), ETF intraday (7), multi-factor (6), market cap (3), money flow (3), call auction (4), intraday patterns (5), and limit-up structures (4) — **all 51 were falsified** after deducting realistic A-share round-trip friction (`0.16%` + overnight drag `-0.31%/trade`).

Instead of forcing a curve-fit entry rule, v2.4 solves the real alpha problem through **four engineered layers**:
1. **Five-Pillar Theme & Seat-Advantage Selection Framework** (reverse-engineered from real high-odds short-term trading logs + 6-dim Walk-Forward Imitation Radar with `AUC = 0.888`, `Hit@5 = 83.3%`, `Hit@10 = 91.7%`).
2. **Four-Gate Semantic Signal Purification** (`engine/extract.py` + `engine/intraday_follow.py`), lifting actionable win rate from `40%` to `58%–60%`.
3. **Three-Stage Asymmetric Floor-Protected Exit Engine** (`13:00+` 100% sync; `<13:00` 50% anchor lock + 50% alpha monitor with SSE/SZSE `100%/200%` severe-deviation redline guard).
4. **Strict Zero-Lookahead Causal Backtest & 4-Gate Verification** (`engine/vs_brother.py` + `engine/verify.py` with unbiased `stdev` and **500x Monte Carlo placebo permutation testing**).

---

## 2. Complete Stock-Selection & Execution Logic (Five Pillars)

### 2.1 Five-Pillar Selection Framework (Reverse-Engineered)

| Pillar | Core Principle | Execution Rule |
|---|---|---|
| **1. Theme-First Priority** | Capital flows drive themes; chart patterns only rank candidates inside an active theme | Never screen stocks purely by K-line shapes; start from active main-line narratives |
| **2. Seat Height & Uniqueness** | Select only the highest consecutive-board leader, the sole non-homogenous ticker in a theme, or the **sole survivor** after peer divergence | Uniqueness = zero substitutes for capital = strongest bid support |
| **3. Leader → Divergence Relay** | Track the Total Leader to judge theme lifespan, but trade first-tier divergence followers when the total leader approaches regulatory deviation limits | Avoids regulatory suspension ceiling while capturing main-wave upside |
| **4. Regulatory Arbitrage (SSE/SZSE 5.4.3)** | Compute exact `100%` (10-day) and `200%` (30-day) severe-deviation safety ceiling prices (`engine/deviation.py`) | Hitting redline triggers washout; bypassing redline triggers Wave 2 |
| **5. Five-Phase Sentiment Cycle** | Classify each day into Freeze / Repair / Climax / Fade / Divergence (`engine/sentiment_node.py`) | Freeze: contrarian low-buy; Repair: normal seal; Climax: trim only; Fade: cash or sole survivor |

### 2.2 Four Entry Patterns & Four-Gate Signal Purification

- **Four Valid Entry Patterns** (never chase mid-rally):
  1. **Zero-Axis Pullback (`0%` near prior close)**: 10%–20% position
  2. **Deep-Water Support (`-4%` to `-6%`)**: 10% position on confirmed leader washout
  3. **Limit-Up Seal / Re-Seal Confirmation**: Executed only when price touches limit-up threshold (`engine/limits.py` round-half-up)
  4. **Low-Level Volume-Compressed Consolidation (5–7 days)**: 20% ambush position
- **Four-Gate Signal Purification (`engine/extract.py`)** — automatically rejects 4 destructive signal classes (counted as `0.00%` cash in full-sample denominator):
  1. **Daily Veto List**: Rejected tickers underperform by `-4.61%` next day (`t = -2.29`).
  2. **`is_proxy_10cm` Substitutes**: Main-board 10% proxies substituted for 20% ChiNext/STAR leaders.
  3. **No-Base `t_add` Intraday T+0 Adds**: Add-on calls requiring pre-existing inventory (impossible for flat T+1 accounts).
  4. **Post-`13:00` Chase Entries**: Afternoon chase buys carry negative overnight expectancy (`-1.37%`).

### 2.3 Three-Stage Asymmetric Floor-Protected Exit Engine

```mermaid
flowchart TD
    S["Exit Signal Triggered"] --> T{"Time >= 13:00?"}
    T -- "Yes (Afternoon Edge +1.46pp, p<0.001)" --> A["100% Immediate Sync Exit"]
    T -- "No (Morning Panic Bias)" --> B["Split 50% / 50% (100-share min -> 100% sync)"]
    B --> B1["50% Anchor Tranche: Immediate Exit (Floor Lock)"]
    B --> B2["50% Alpha Tranche: Real-Time Monitor"]
    B2 --> C1{"Sealed Limit-Up?"}
    C1 -- Yes --> H["Hold for Overnight Premium"]
    C1 -- No --> C2{"Hits 100%/200% Deviation Ceiling * 0.992?"}
    C2 -- Yes --> TP1["Take Profit Immediately"]
    C2 -- No --> C3{"10:15+ Breakdown (<= 0.965 & VWAP <= -1.5%)?"}
    C3 -- Yes --> SL["Circuit-Breaker Exit"]
    C3 -- No --> C4{"13:00+ Strong (Pos >= 75% & VWAP >= +1.5%) or 14:00 Cutoff?"}
    C4 -- Yes --> TP2["Rule-Based Final Exit"]
```

### 2.4 1.38M-Sample Closing Overnight Iron Rule (`engine/closing_check.py`)

| Holding Close State (14:45 / 14:52) | Mandatory Action | Empirical Overnight Return |
|---|---|---|
| **One-Tick Limit-Up (一字板)** | **NEVER SELL** | **`+5.01%`** (824 samples, 76% win rate) |
| **Intraday Sealed Limit-Up** | Hold Overnight | `+1.71%` ~ `+3.59%` |
| **Up ≥7% Unsealed** | **MUST SELL** | `-0.93%` ~ `-1.54%` |
| **Weak Close / Negative** | **MUST SELL** | `-0.18%` ~ `-0.23%` |

---

## 3. Verified Dual-Track Backtest & 50k CNY Mark-to-Market Results

Audited by independent adversarial review (**zero same-minute lookahead**, 100-share lot rounding, 5 CNY minimum commission, daily close mark-to-market):

| Metric | Benchmark (Raw) | v2.4 Engine | Delta / Verification |
|---|---|---|---|
| **Track B Full-Sample (`n=25`)** | `+2.26%` (40% win) | **`+3.38%`** (58% win on 19 trades) | **`+1.12pp` (`t = +1.78`)** |
| **Top-3 Outlier Trim** | — | Outlier-free | **`+0.27pp`** (`>0.1pp` PASS) |
| **Half-Split Consistency** | 1st / 2nd Half | Both Positive | **`+0.54pp` / `+1.65pp`** (PASS) |
| **500x Monte Carlo Placebo** | Random `-0.14pp` | Net `+1.26pp` | **`p = 0.136`** (Honest hold until `n≥40` & `p<0.05`) |
| **50,000 CNY Real Cash-Pool MTM** | `+6,908.9 CNY` (`+13.82%`) | **`+9,467.2 CNY` (`+18.93%`)** | **`+2,558.3 CNY` (`+5.11pp`)** |
| **Max Drawdown (Daily MTM)** | `-8.33%` | **`-6.74%`** | **Lower risk + higher return** |
| **Walk-Forward Imitation Radar** | 17,385 rows (24 days) | 6 orthogonal features | **`AUC 0.888 ± 0.097` · `Hit@5 83.3%` · `Hit@10 91.7%`** |

---

## 4. Repository Structure (19 Real Sanitized Files)

```text
a-share-short-term-quant-engine/
├── engine/
│   ├── imitation_learner.py      # 6-dim Walk-Forward pre-market radar (AUC 0.888)
│   ├── extract.py                # Semantic signal extractor, 4-gate filter, 180s dedup
│   ├── vs_brother.py             # Zero-lookahead dual-track backtest + 50k MTM simulator
│   ├── verify.py                 # 4-gate statistical verification + 500x Monte Carlo placebo
│   ├── intraday_follow.py        # 10s real-time paper execution & T+1/limit-down guards
│   ├── closing_check.py          # 14:45/14:52 closing iron rule & orphan-position guard
│   ├── deviation.py              # SSE/SZSE 5.4.3 100%/200% severe-deviation calculator
│   ├── limits.py                 # Round-half-up A-share limit-up/down calculator
│   ├── sentiment_node.py         # 5-phase market sentiment cycle classifier
│   ├── today_plan.py             # 09:20 automated daily action checklist generator
│   ├── daily_pipeline.py         # 15-step unattended end-of-day orchestration pipeline
│   ├── guards.py                 # System integrity & risk guardrails
│   ├── auction_capture.py        # 09:26 live call-auction recorder
│   └── orderbook_capture.py      # Intraday L5 orderbook snapshot collector
├── tests/
│   ├── test_core_engine.py
│   ├── test_orderbook_and_infra.py
│   └── test_brother_signal_guards.py
├── dashboard/
│   ├── index.html                # Dark-mode Bloomberg-style copilot terminal UI
│   └── server.py                 # Local telemetry & paper-position API server
└── docs/screenshots/
    └── 01-copilot-dashboard.png
```
