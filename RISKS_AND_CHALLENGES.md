# RISKS AND CHALLENGES
## Agentic AI Failure Prediction & Self-Healing Platform

> **Document Status:** Complete & Approved  
> **Target Audience:** Engineering Team, AI Architects, System Reliability Engineers, Portfolio Reviewers  
> **Last Updated:** Initial Planning Phase

---

## 1. Executive Summary

Building an autonomous reliability and self-healing platform for AI agents introduces unique failure modes that do not exist in conventional software systems. In traditional distributed tracing and APM (Application Performance Monitoring), systems fail deterministically: an endpoint throws a 500 error, a database query times out, or a network socket disconnects. AI agent systems fail **stochastically, semantically, and silently**:
- An agent may enter an infinite loop with zero HTTP errors by continually rephrasing queries or repeatedly querying the same tool.
- A recovery mechanism intended to heal an agent can inadvertently trigger a cascading loop of duplicate payments, destructive data modifications, or exponential token consumption.
- Machine learning models predicting failures can suffer from severe alert fatigue (high false positives) or catastrophic false negatives.
- LLMs conducting Root Cause Analysis (RCA) may hallucinate explanations that sound plausible to human operators but have no basis in the actual telemetry traces.

This document identifies, analyzes, and plans concrete mitigations for **22 critical risks** across 7 operational categories, provides detailed technical deep-dives into the five hardest engineering challenges of this platform, and catalogs the architectural known unknowns.

---

## 2. Comprehensive Risk Register

### Risk Severity Matrix

| Severity Level | Definition | Response Protocol |
|---|---|---|
| **CRITICAL** (High Impact + High/Med Likelihood) | Threatens project viability, system integrity, or safety boundaries | Block release; design must include hard architectural mitigations |
| **MAJOR** (High Impact + Low Likelihood OR Med Impact + Med/High Likelihood) | Threatens sprint timelines, model quality, or runtime stability | Plan primary mitigation and tested contingency before phase completion |
| **MODERATE** (Low/Med Impact + Low/Med Likelihood) | Inconvenience, technical debt, or localized degradation | Monitor, encapsulate behind interfaces, and address during hardening |

---

### Detailed Risk Catalog

| ID | Category | Description | Likelihood | Impact | Severity | Primary Mitigation Strategy | Fallback / Contingency |
|---|---|---|---|---|---|---|---|
| **R01** | Technical | LangGraph workflow complexity exceeds initial timeline estimates due to state management overhead | Med | High | **MAJOR** | Use LangGraph solely for multi-step RCA and Recovery workflows. Keep agent execution and telemetry decoupled using standard Python classes. | Fall back to a lightweight, deterministic finite state machine (`FSM`) in Python for MVP recovery orchestration. |
| **R02** | Technical | OpenTelemetry SDK introduces unacceptable latency/memory overhead to agent execution | Med | Med | **MODERATE** | Use async batch span processors (`BatchSpanProcessor`) with bounded in-memory queues and background workers. | Replace full OTel tracing with lightweight structured JSON events emitted directly to Redis Streams. |
| **R03** | Technical | PostgreSQL performance degrades under high-volume telemetry event ingestion (e.g., >1,000 events/sec) | Med | High | **MAJOR** | Partition `telemetry_events` table monthly by `created_at`. Use BRIN indexes on timestamps and GIN index only on required JSONB keys. | Buffer ingestion via Redis Streams; execute batch inserts with `execute_values` every 500ms or 200 events. |
| **R04** | Technical | Redis fails or restarts, becoming a single point of failure for async task orchestration | Low | High | **MAJOR** | Enable Redis AOF (Append Only File) persistence with `appendfsync everysec`. Implement health check reconnect loops. | Monolith falls back to in-process Python `asyncio.Queue` for local single-node mode. |
| **R05** | ML | Synthetic training data distribution differs significantly from real-world agent failure behavior | High | High | **CRITICAL** | Parameterize fault injection engine across 10 distinct failure profiles with randomized timing, jitter, and noise. Validate against public distributed trace logs. | Incorporate unsupervised anomaly detection (Isolation Forest) as a baseline that does not depend on synthetic labels. |
| **R06** | ML | Severe class imbalance (failures < 5% of total steps) causes high false positive rate (alert fatigue) | High | High | **CRITICAL** | Use precision-recall curve optimization over ROC-AUC. Tune classification threshold (e.g., target PR-AUC, set threshold at `p > 0.70`). Train with `scale_pos_weight` in XGBoost. | Implement Focal Loss in PyTorch or cost-sensitive learning penalty matrix. |
| **R07** | ML | Model performance degrades when deployed on novel agent types or tasks (distribution shift) | High | Med | **MAJOR** | Include domain-invariant features (normalized token rates, error frequency, entropy) rather than raw tool names. Log drift metrics using KS-test on feature vectors. | Trigger automated fallback to deterministic rule engine when prediction confidence or feature drift crosses threshold. |
| **R08** | ML | Tabular models (XGBoost) fail to capture sequential and temporal dependencies in execution steps | Med | Med | **MODERATE** | Engineer rolling window features (e.g., `latency_diff_prev_step`, `error_rate_last_3_steps`, `repeated_tool_ratio_window_5`). | Implement a lightweight sequential model (1-layer Bi-LSTM or 1D-CNN) in PyTorch during Phase 2. |
| **R09** | Data | Public datasets lack agent-specific execution labels, tool call parameters, or recovery outcomes | High | Med | **MAJOR** | Develop a standalone, reproducible synthetic execution generator (`generate_seed_data.py`) that executes real tool simulations and records genuine traces. | Benchmark baseline components against general distributed trace datasets (e.g., OpenTelemetry demo traces, HDFS log datasets). |
| **R10** | Data | Fault injection creates trivial or artificial patterns that the ML model overfits to | Med | High | **MAJOR** | Inject subtle, stochastic faults: latency jitter with Pareto distributions, partial tool outputs, intermittent network timeouts, and context degradation. | Hold out two entire failure classes during training; test zero-shot anomaly detection on unseen failure modes. |
| **R11** | Data | Data leakage occurs across train/val/test splits (e.g., random step split leaking future execution states) | Med | High | **CRITICAL** | Strictly enforce **execution-level time-ordered splitting**. All steps for an execution must reside in only one split. Test data strictly chronologically follows train data. | Automated assertion in `ml/evaluator.py` verifying `max(train_timestamp) < min(test_timestamp)` and zero intersection of `execution_id`. |
| **R12** | LLM/RCA | LLM hallucinates plausible-sounding root causes that are ungrounded in execution telemetry | High | High | **CRITICAL** | Grounding verification filter (Architecture Rule #7): LLM response is rejected unless it explicitly cites at least one valid `tool_call_id`, `step_number`, or exact error message string. | Fall back to deterministic rule-based diagnosis when grounding check fails; set `llm_assisted=False`. |
| **R13** | LLM/RCA | Local Ollama model `qwen2.5:1.5b-instruct-q4_K_M` (1.5B parameters) may lack reasoning capacity for complex multi-step failure chains compared to larger models | **High** | Med | **MAJOR** | Use strict structured JSON prompting (`format="json"`) with a curated few-shot exemplars library. Pre-filter and summarize evidence to ≤ 2048 tokens before passing to LLM. Deterministic rules handle the majority (≥80%) of known cases. | Plug in Gemini 1.5 Flash via `USE_GEMINI_FOR_RCA=true` for complex cases; fall back to rule-only diagnosis with `llm_assisted=False`. Upgrade to `qwen2.5:3b` if VRAM budget confirms headroom. |
| **R14** | LLM/RCA | Local LLM inference adds unacceptable latency (>5-10 seconds) during active recovery | Med | Med | **MODERATE** | Fast-path deterministic rule engine handles 80% of known failure classes (timeouts, rate limits, schema errors) in <50ms. LLM is invoked asynchronously only for ambiguous cases. | Set a strict 4-second timeout on Ollama calls; if exceeded, cancel and execute the rule-based recommendation. |
| **R15** | Safety | Autonomous recovery actions exacerbate system instability or trigger cascading agent crashes | Med | High | **CRITICAL** | Implement a global Recovery Circuit Breaker: max 3 recovery attempts per execution; max 5 system-wide recoveries per minute. Enforce task state verification after each action. | Abort recovery immediately, transition execution to `FAILED_UNRECOVERED`, notify human operator. |
| **R16** | Safety | Infinite self-healing loops exhaust LLM API token quotas or local compute resources | Med | High | **CRITICAL** | Hard token budgets per execution (e.g., max 50,000 tokens total, max 10,000 tokens for recovery). State fingerprinting detects identical recovery attempts. | Hard cutoff in `recovery_service.py`: if `fingerprint(state_t) == fingerprint(state_t-1)`, abort recovery immediately. |
| **R17** | Safety | Re-executing non-idempotent tool calls (e.g., payments, database writes, external emails) causes duplicate side effects | High | High | **CRITICAL** | Classify tools into `IDEMPOTENT` (safe to retry) vs `NON_IDEMPOTENT` (unsafe). Non-idempotent tools require idempotency tokens or human approval before re-execution. | Deny automated retry on `NON_IDEMPOTENT` tools; limit recovery to alternative tool selection or human escalation. |
| **R18** | Safety | Human approval workflow stalls indefinitely when engineer is unresponsive, blocking execution queue | High | Med | **MODERATE** | Configurable approval timeout (default: 300 seconds). On timeout, system does NOT proceed with high-risk action. | Automatically transition to safe fallback: cancel execution, release locks, log `APPROVAL_TIMEOUT` audit event. |
| **R19** | Infra | GTX 1650 (4 GB VRAM) driver/CUDA conflicts between Ollama and PyTorch; or simultaneous use exhausts VRAM | **High** | **High** | **CRITICAL** | Run Ollama as a **Windows host process** (not Docker). Gate PyTorch GPU operations behind `is_ollama_model_loaded()` checks. All MVP ML (XGBoost, SHAP, Isolation Forest) is CPU-only — no GPU contention. | Use `CUDA_VISIBLE_DEVICES=-1` for PyTorch research experiments during Ollama-idle periods. CPU fallback for Ollama is documented and tested. |
| **R20** | Infra | Docker Desktop memory exhausted on 8 GB RAM machine; OS and IDE compete with containers | **High** | Med | **MAJOR** | Configure hard memory limits in `docker-compose.yml`: Postgres 384 MB, Redis 160 MB, Backend 512 MB, Frontend 256 MB. Total Docker budget: ~1.3 GB. Ollama runs on host (not Docker). | Implement Docker Compose profiles (`--profile core` for minimal; `--profile full` for dashboard + Prometheus). Provide `scripts/run_local.py` for running backend without Docker. |
| **R21** | Project | Scope creep beyond MVP causes platform to remain unfinished or untested | High | High | **CRITICAL** | Strict phased roadmap with frozen MVP definition (Phases 1 & 2). Advanced features (online learning, distributed microservices) strictly quarantined to Phases 3 & 4. | Technical Project Manager checklist enforces Definition of Done before advancing across phases. |
| **R22** | Portfolio | Project appears as a "wrapper" or lacks demonstrable ML engineering rigor in technical interviews | Med | High | **CRITICAL** | Explicitly build and document comparative benchmark experiments (Baseline A vs B vs Proposed). Surface SHAP feature importance, PR-AUC curves, and latency metrics in UI. | Include an offline experiment notebook (`ml/notebooks/model_evaluation.ipynb`) demonstrating ML pipeline rigor, ablation studies, and calibration curves. |
| **R23** | Infra | Ollama GPU acceleration fails silently on GTX 1650 (driver version, CUDA mismatch) and system runs unexpectedly on CPU, introducing undetected latency regressions | Med | Med | **MODERATE** | Implement an Ollama startup health check in `llm_client.py` that queries `/api/ps` and logs whether GPU layers are offloaded. Alert operator if `gpu_layers_offloaded == 0`. | Accept CPU-only operation for development (fully functional); document expected latency difference (GPU ~50 tok/s vs CPU ~10 tok/s for `qwen2.5:1.5b`). |

---

## 3. Deep-Dive: Core Technical Challenges

### Challenge 1: Generating Realistic Synthetic Training Data

#### The Problem
Real-world enterprise agent execution failure datasets are proprietary, inaccessible, and rarely labeled with root causes or recovery outcomes. Training supervised models requires thousands of labeled instances across balanced distributions of normal and anomalous behaviors. Naive synthetic generation (random uniform noise, hardcoded failure flags) produces trivial data distributions that models memorize without learning genuine failure dynamics.

#### Technical Analysis
Agent executions exhibit complex temporal dependencies:
1. Latency does not jump immediately from 200ms to timeout; it exhibits progressive queue delay or degradation.
2. Token consumption spikes often correlate with context expansion and repeated prompt formatting.
3. Errors are frequently preceded by warning indicators (e.g., retried tool calls with changing arguments).

#### Solution & Engineering Design
We implement a **stochastic fault injection harness** that simulates realistic agent execution dynamics:
- **Baseline Generation:** Simulate typical agent execution paths (search → summarize → calculate → store) with log-normal latency distributions and token consumption rates calibrated from empirical benchmarks.
- **Fault Modeling:** Model 10 distinct failure profiles using parameterized probability distributions:
  - *Degrading Tool Latency:* Latency grows exponentially $L_t = L_0 \cdot e^{\alpha t} + \epsilon$ where $\epsilon \sim \mathcal{N}(0, \sigma^2)$.
  - *Context Thrashing:* Prompt size expands by $K$ tokens per turn until hitting context limit $C_{max}$.
  - *Looping / Semantic Stall:* Tool call similarity score $\text{cosine}(v_t, v_{t-1}) > 0.95$ for 3 consecutive steps.
- **Noise Injection:** 15% of successful executions are injected with benign warnings and minor latency spikes to prevent the model from treating any anomaly as an immediate failure indicator.

```
+-------------------------------------------------------------+
|               STOCHASTIC FAULT INJECTION HARNESS             |
|                                                             |
|  +----------------------+      +-------------------------+  |
|  | Normal Execution Path|      | Parameterized Fault Gen |  |
|  | - Tool step sequences|      | - Latency exponential    |  |
|  | - Log-normal latency |      | - Token thrashing        |  |
|  | - Benign retries     |      | - Stochastic loop drop  |  |
|  +----------+-----------+      +------------+------------+  |
|             \                              /                |
|              \                            /                 |
|               v                          v                  |
|          +------------------------------------+             |
|          |    Time-Aware Telemetry Generator   |             |
|          |    (22 engineered telemetry vectors)|             |
|          +-----------------+------------------+             |
|                            |                                |
|                            v                                |
|          +------------------------------------+             |
|          | Time-Ordered Train / Test Partition|             |
|          | (Zero leakage across execution_ids)|             |
|          +------------------------------------+             |
+-------------------------------------------------------------+
```

---

### Challenge 2: Preventing LLM Hallucination in Root Cause Analysis

#### The Problem
When prompted to explain why an agent execution failed, LLMs tend to generate articulate, technically convincing, but entirely fabricated explanations (e.g., claiming a third-party service returned "401 Unauthorized" when the actual error was a local argument parsing `KeyError`). In an automated recovery loop, a hallucinated diagnosis causes the recovery engine to select the wrong strategy, exacerbating the failure. This risk is **heightened** with smaller models like `qwen2.5:1.5b` which have less world-knowledge capacity than larger models, making grounding verification even more critical.

#### Technical Analysis
Hallucination in RCA stems from two factors:
1. **Context Overload:** With a 2048-token context window (`qwen2.5:1.5b` on GTX 1650), raw telemetry dumps will overflow the context. The model never sees all the evidence.
2. **Unconstrained Generation:** Free-form generation allows the model to extrapolate beyond the facts present in the prompt.

#### Solution & Engineering Design
We implement a **three-tier grounded diagnosis pipeline** designed specifically for small-context models:
1. **Pre-Filtering & Evidence Extraction (Critical for 2048-token constraint):** The `evidence_collector.py` service compresses the evidence bundle to fit within **1200 tokens** (leaving 800 tokens for prompt template + output), extracting only:
   - The single most relevant exception traceback.
   - The last 2 tool call responses (not all 3).
   - Three key resource metrics (token count, context utilization, error count).
   - The detected anomaly type from the deterministic rules engine.
2. **Deterministic Rule Shield (handles ≥80% of cases):**
   - If error contains `timeout` or latency > threshold → `TOOL_TIMEOUT`.
   - If error contains `rate_limit` or HTTP 429 → `RATE_LIMIT_EXCEEDED`.
   - If repeated identical tool calls > 3 → `REPEATED_TOOL_CALL_LOOP`.
   - **LLM is only invoked for genuinely ambiguous composite failures.**
3. **Grounding Verification & Schema Enforcement:**
   - Prompt enforces strict JSON output matching `RcaReportSchema` via Ollama `format: "json"`.
   - Post-generation validator verifies that the generated `evidence_cited` array contains substrings or IDs that strictly exist within the `EvidenceBundle`.
   - If the grounding check fails, the LLM diagnosis is rejected, the system falls back to rule-based classification, and an audit warning `UNGROUNDED_RCA_REJECTED` is logged.

---

### Challenge 3: Recovery Verification Correctness

#### The Problem
Most self-healing systems define recovery "success" as simply: *did the restarted process complete without throwing an unhandled exception?* This is dangerous for AI agents. An agent can be restarted, encounter the same logical trap, output a hallucinated response ("I could not complete your request, but here is some advice"), and exit with status code 0. Merely restarting does not equal recovery.

#### Technical Analysis
Recovery verification must validate that the **original objective** was achieved while verifying that **no corrupted state or double side-effects** were introduced during the recovery attempt.

#### Solution & Engineering Design
We implement a multi-stage **Recovery Verification Protocol**:

```
+------------------------------------------------------------------+
|                  RECOVERY VERIFICATION PROTOCOL                  |
|                                                                  |
|  [Recovery Action Executed]                                      |
|               |                                                  |
|               v                                                  |
|  +--------------------------+                                    |
|  | Check 1: Runtime Health  | ---> Exit Code == 0 &             |
|  | (Process Integrity)      |      No unhandled exceptions       |
|  +------------+-------------+                                    |
|               | PASSED                                           |
|               v                                                  |
|  +--------------------------+                                    |
|  | Check 2: Schema Output   | ---> Output matches requested     |
|  | (Structural Integrity)   |      Pydantic schema / JSON spec   |
|  +------------+-------------+                                    |
|               | PASSED                                           |
|               v                                                  |
|  +--------------------------+                                    |
|  | Check 3: Semantic Goal   | ---> Deterministic assertion OR    |
|  | (Objective Verification) |      Targeted LLM evaluator check  |
|  +------------+-------------+                                    |
|               | PASSED                                           |
|               v                                                  |
|  +--------------------------+                                    |
|  | Check 4: Side Effect     | ---> Idempotency tokens confirmed; |
|  | Audit (Safety Boundary)  |      No duplicate resource writes  |
|  +------------+-------------+                                    |
|               | PASSED                                           |
|               v                                                  |
|  [Status: RECOVERED_VERIFIED]                                    |
+------------------------------------------------------------------+
```

1. **Deterministic Output Assertion:** If the agent task defined a schema (e.g., JSON response with required fields), the recovered output must validate against the target Pydantic schema.
2. **Tool Execution Verification:** If the original failure was a failed tool call, verification verifies that the target tool (or its approved substitute) executed successfully with a valid response code.
3. **Side-Effect Audit:** Query the `audit_log` to confirm that all mutations made during the recovery attempt matched the intended idempotency key.
4. **Semantic Evaluator Check:** For qualitative tasks, a lightweight evaluation prompt asks: *"Given initial goal X and recovered output Y, did output Y fulfill goal X without evasion?"*

---

### Challenge 4: Balancing Prediction Sensitivity vs Alert Fatigue

#### The Problem
In failure prediction systems, false positives and false negatives have asymmetric costs:
- **High False Positive Rate (Low Precision):** The platform prematurely triggers unnecessary recoveries, restarts healthy agents mid-task, burns LLM tokens, and trains operators to ignore alerts.
- **High False Negative Rate (Low Recall):** The platform misses developing failures, allowing agents to crash, hang, or produce bad outputs without intervention.

#### Technical Analysis
Standard classifiers trained with default 0.5 probability thresholds fail in imbalanced operational settings. Because normal execution steps vastly outnumber failure steps (typically 20:1 or 50:1), a model with 95% raw accuracy can still yield a precision of under 30%.

#### Solution & Engineering Design
1. **Precision-Recall Target Calibration:**
   - Optimize for **PR-AUC (Precision-Recall Area Under Curve)** during model training rather than ROC-AUC or accuracy.
   - Enforce an operational constraint: **Precision must be $\ge 0.75$** at the chosen classification threshold.
2. **Risk Tiering (Multi-Threshold Strategy):**
   - $P(\text{failure}) < 0.40$: **LOW RISK** $\rightarrow$ No action; standard telemetry logging.
   - $0.40 \le P(\text{failure}) < 0.70$: **MEDIUM RISK** $\rightarrow$ Flag for observational monitoring; stream metrics to dashboard; no automated intervention.
   - $0.70 \le P(\text{failure}) < 0.85$: **HIGH RISK** $\rightarrow$ Trigger preemptive context compression or checkpoint snapshot; prepare alternative tool fallback.
   - $P(\text{failure}) \ge 0.85$: **CRITICAL RISK** $\rightarrow$ Trigger autonomous recovery workflow or request human approval based on action risk level.
3. **Temporal Smoothing:** A single step spike in predicted failure probability does not trigger immediate recovery. The failure probability must persist or increase across 2 consecutive execution steps ($\text{EMA}(P, \alpha=0.6) > \text{threshold}$) to eliminate transient jitter.

---

### Challenge 5: Maintaining Modular Monolith Boundaries

#### The Problem
In rapidly evolving projects built by single developers or small teams, modular monoliths frequently devolve into "big balls of mud." Services begin importing each other's internal database models, calling each other's internal helpers directly, and leaking domain logic across boundaries. When this happens, extracting microservices or testing components in isolation becomes impossible.

#### Technical Analysis
Tight coupling occurs because direct in-process imports (`from app.services.rca.rca_service import ...`) are syntactically effortless in Python. Without compile-time boundary enforcement, architectural discipline relies entirely on convention, which degrades over time.

#### Solution & Engineering Design
We enforce architectural boundaries through structural, automated controls:
1. **Pydantic Interface Contracts:** Services interact **exclusively** through declared Pydantic schemas in `app/schemas/`. Service A never receives or returns an SQLAlchemy ORM model from Service B.
2. **Dependency Injection:** All service instances are constructed via FastAPI dependencies (`app/core/dependencies.py`). No service instantiates its own dependencies directly.
3. **Automated Architectural Linter Checks:** A custom CI test (`tests/architecture/test_boundaries.py`) parses the Python AST of all files in `app/services/` and enforces:
   - No service module may import from another service module (`app.services.X` cannot import `app.services.Y`).
   - Route handlers in `app/api/` may not import `app.db.models` or execute SQL queries.
   - Violation of these rules immediately fails the CI pipeline.

---

## 4. Known Unknowns and Future Investigation Areas

| # | Topic | Question / Unknown | Impact on System | Investigation Plan |
|---|---|---|---|---|
| **KU-01** | LangGraph State Persistence | How does LangGraph checkpointer serialize complex execution state with open connections or non-picklable objects? | Recovery workflow may fail during checkpoint save if memory state contains raw socket references. | Prototype LangGraph checkpointing in Phase 1 with isolated mock state objects before wiring into telemetry pipeline. |
| **KU-02** | Local LLM Concurrency | What is Ollama's actual throughput when handling simultaneous RCA diagnostic requests while the GPU is under load? | Concurrent agent failures could queue up in Ollama, blowing past the 4-second RCA latency budget. | Benchmark Ollama concurrency on target hardware (RTX GPU) using `locust` or `asyncio.gather` with 5 concurrent requests. |
| **KU-03** | Vector Embedding Utility | Does semantic similarity over historical failures (pgvector) genuinely improve recovery strategy selection compared to deterministic rule matching? | Adds database complexity, embedding generation latency, and storage overhead. | Run ablation experiment in Phase 3 comparing recovery selection accuracy with vs without vector similarity retrieval. |
| **KU-04** | Feature Vector Stability | How sensitive is the XGBoost model to varying execution lengths (e.g., 3-step tasks vs 50-step tasks)? | Model may disproportionately predict failure on long-running tasks simply due to accumulated step count. | Normalize step-dependent features (e.g., use `error_rate_per_step` and `tokens_per_step` instead of raw counts). |
| **KU-05** | Distributed Agent Tracing | How should parent-child relationships be represented when an agent dynamically spawns subagents? | Telemetry pipeline must correctly associate child subagent tool failures with parent execution context. | Adopt OpenTelemetry `trace_id` and `parent_span_id` conventions directly into `telemetry_events` table schema. |

---

## 5. Risk Review and Governance Lifecycle

To ensure this document remains an active operational tool rather than shelfware, the following governance rituals are established:

1. **Sprint Planning Risk Gate:** Prior to each development phase, review the relevant risk IDs from Section 2. If any primary mitigation is not yet implemented, the phase cannot be declared "Done."
2. **Post-Incident Analysis:** Whenever an unexpected agent failure or unrecovered crash occurs during development or evaluation, map it to an existing risk ID or append a new risk ID with an immediate mitigation plan.
3. **ML Performance Audits:** After each model retraining run, verify that Risk R06 (Class Imbalance) and Risk R11 (Data Leakage) metrics meet the targets specified in `EVALUATION_PLAN.md`.

---

*This document is cross-referenced with `ROADMAP.md` (for milestone scheduling), `EVALUATION_PLAN.md` (for metric criteria), `TECH_STACK.md` (for tool justifications), and `AGENTS.md` (for coding standards).*

