# ML_DESIGN.md — Agentic AI Failure Prediction & Self-Healing Platform

> **Version:** 1.1.0 — Hardware-Aware Revision  
> **Author:** ML Engineer  
> **Status:** MVP Design (Revised for GTX 1650 / 8 GB RAM)  
> **Model:** XGBoost (supervised, **CPU-only**) + Isolation Forest (anomaly detection, **CPU-only**)

> [!IMPORTANT]
> All ML pipeline components (XGBoost, Isolation Forest, SHAP, feature engineering, sentence-transformers embeddings) are **CPU-first** for the MVP. The GTX 1650 (4 GB VRAM) is reserved exclusively for Ollama LLM inference during active RCA sessions. Do not introduce GPU dependencies in the ML pipeline without explicit hardware validation.

---

## Table of Contents

1. [Problem Formulation](#1-problem-formulation)
2. [Feature Engineering](#2-feature-engineering)
3. [Algorithm Comparison](#3-algorithm-comparison)
4. [Chosen MVP Approach: XGBoost](#4-chosen-mvp-approach-xgboost)
5. [Training Data Strategy](#5-training-data-strategy)
6. [Class Imbalance Handling](#6-class-imbalance-handling)
7. [Model Evaluation Plan](#7-model-evaluation-plan)
8. [Data Leakage Prevention](#8-data-leakage-prevention)
9. [Model Deployment](#9-model-deployment)
10. [Model Monitoring](#10-model-monitoring)
11. [Online Learning Extension (Future)](#11-online-learning-extension-future)
12. [Explainability: SHAP](#12-explainability-shap)

---

## 1. Problem Formulation

### 1.1 Core ML Task: Binary Classification

**Question:** *Given the observable state of an AI agent execution at time T (while still running), will this execution ultimately fail?*

This is a **binary supervised classification** problem:

- **Input:** A feature vector X extracted from real-time execution telemetry (tool calls, step latencies, token counters, error events, historical agent behavior).
- **Output:** `P(failure | X)` — a calibrated probability in [0.0, 1.0].
- **Label:** `y ∈ {0, 1}` where `0 = execution succeeded`, `1 = execution failed`.
- **Decision boundary:** Default threshold at P ≥ 0.5; tuned to P ≥ 0.4 for high-recall mode (catch more failures at cost of some false positives).

**Why in-flight prediction matters:** A prediction made while the execution is still running enables *proactive* recovery (reduce context, switch models, trigger circuit breaker) rather than *reactive* post-mortem analysis. The key metric is **prediction lead time** — how many seconds/steps before failure did the model correctly identify risk?

### 1.2 Secondary Task: Anomaly Scoring

**Question:** *Is this execution behaving unusually compared to the historical baseline for this agent type?*

This is an **unsupervised anomaly detection** problem:

- **Model:** Isolation Forest trained on historical successful executions (normal behavior baseline).
- **Output:** Anomaly score in [-1, 1] where values near -1 indicate high anomaly.
- **Purpose:** Catches *novel* failure modes that supervised training data hasn't seen yet. Complements XGBoost, which only detects failure patterns present in training data.

### 1.3 Prediction Trigger Points

Predictions are made at three checkpoints within an execution:

| Checkpoint | Trigger | Features Available | Use |
|------------|---------|-------------------|-----|
| **Early** | After step 2 completes | Step latency, first tool calls | Early warning; low feature richness |
| **Mid** | At 50% of expected steps | Most features populated | Primary prediction window |
| **Late** | 2 steps before expected completion | Full feature vector | High-confidence intervention point |

---

## 2. Feature Engineering

All features are computed per-execution at prediction time. The feature extraction pipeline runs a batch of SQL queries against PostgreSQL and materializes the feature vector in memory before passing to the model.

### 2.1 Feature Table

| Feature Name | Source Table / Field | Computation Method | Expected Range | ML Relevance |
|---|---|---|---|---|
| `avg_tool_latency_ms` | `tool_calls.latency_ms` | `AVG(latency_ms)` over all tool calls for this execution | 0 – 30,000 ms | High latency signals resource exhaustion or rate limiting; strong failure predictor |
| `tool_retry_count` | `tool_calls` | `COUNT(*)` where tool_name appears more than once with same execution_id and step context | 0 – 50 | Repeated retries indicate tool instability; exponentially correlated with failure |
| `failed_tool_calls` | `tool_calls.success` | `COUNT(*) FILTER (WHERE success = FALSE)` | 0 – N | Direct failure signal; even 1 failed critical tool call dramatically increases failure probability |
| `error_frequency` | `telemetry_events.severity` | `COUNT(*) FILTER (WHERE severity IN ('error','critical')) / total_events` | 0.0 – 1.0 | Normalized error rate across telemetry stream; high values indicate cascading failures |
| `context_utilization_pct` | `telemetry_events.payload` | `MAX(payload->>'tokens_used')::float / MAX(payload->>'context_window')::float * 100` from `token_count` events | 0 – 100% | Context window exhaustion is a primary failure mode for LLM agents; >90% = critical risk |
| `token_consumption_rate` | `telemetry_events.payload` | `SUM(payload->>'tokens_used'::int) / execution_duration_seconds` from `token_count` events | 0 – 5000 tokens/sec | Abnormally high rate indicates runaway loops or prompt injection |
| `execution_duration_ms` | `executions.started_at` | `EXTRACT(EPOCH FROM (NOW() - started_at)) * 1000` | 0 – 3,600,000 ms | Long-running executions are disproportionately likely to hit timeouts or context limits |
| `repeated_tool_call_count` | `tool_calls` | `COUNT(*) - COUNT(DISTINCT (tool_name, arguments::text))` | 0 – N | Exact duplicate tool calls indicate infinite loops; non-zero is a strong failure signal |
| `model_response_latency_ms` | `tool_calls.latency_ms` WHERE `tool_name = 'llm_call'` | `AVG(latency_ms)` for LLM tool calls only | 0 – 60,000 ms | LLM latency spikes indicate model overload, timeout risk, or rate limiting |
| `step_count` | `execution_steps.step_number` | `MAX(step_number)` | 1 – 500 | Unusually high step count vs. agent's historical baseline indicates runaway planning |
| `historical_agent_failure_rate` | `executions` | `COUNT(*) FILTER (WHERE status='failed') / COUNT(*)` for this agent_id over past 30 days | 0.0 – 1.0 | Prior failure rate of this agent type; a consistently unreliable agent has elevated baseline risk |
| `error_entropy` | `telemetry_events` | Shannon entropy of error_message text bucketed into categories: `-SUM(p_i * log2(p_i))` | 0.0 – 4.0 bits | High entropy = many different errors (chaotic failures); low entropy = repeating single error (predictable) |

### 2.2 Derived / Interaction Features

Beyond the 12 primary features above, the following derived features are engineered to capture non-linear interactions:

| Derived Feature | Formula | Rationale |
|---|---|---|
| `failed_tool_ratio` | `failed_tool_calls / MAX(total_tool_calls, 1)` | Normalizes failure count by execution size |
| `latency_acceleration` | `avg_latency_last_3_steps - avg_latency_first_3_steps` | Trend: is latency getting worse? |
| `step_count_vs_expected` | `step_count / agent_config->>'expected_steps'` | Ratio vs. configured baseline |
| `error_spike_flag` | `1 if error_frequency > 0.5 AND context_utilization_pct > 80 else 0` | Critical compound condition |

### 2.3 Feature Extraction SQL

```python
FEATURE_EXTRACTION_QUERY = """
WITH exec_base AS (
    SELECT
        e.execution_id,
        e.agent_id,
        e.started_at,
        EXTRACT(EPOCH FROM (NOW() - e.started_at)) * 1000 AS execution_duration_ms,
        COUNT(s.step_id) AS step_count
    FROM executions e
    LEFT JOIN execution_steps s USING (execution_id)
    WHERE e.execution_id = %(execution_id)s
    GROUP BY e.execution_id, e.agent_id, e.started_at
),
tool_stats AS (
    SELECT
        execution_id,
        AVG(latency_ms)                                             AS avg_tool_latency_ms,
        COUNT(*) FILTER (WHERE NOT success)                         AS failed_tool_calls,
        COUNT(*) - COUNT(DISTINCT (tool_name, arguments::text))     AS repeated_tool_call_count,
        AVG(latency_ms) FILTER (WHERE tool_name = 'llm_call')      AS model_response_latency_ms,
        SUM(CASE WHEN tool_name = execution_id::text THEN 1 ELSE 0 END) AS tool_retry_count
    FROM tool_calls
    WHERE execution_id = %(execution_id)s
    GROUP BY execution_id
),
telemetry_stats AS (
    SELECT
        execution_id,
        COUNT(*) FILTER (WHERE severity IN ('error','critical'))::float
            / NULLIF(COUNT(*), 0)                                   AS error_frequency,
        MAX((payload->>'tokens_used')::float)
            / NULLIF(MAX((payload->>'context_window')::float), 0) * 100 AS context_utilization_pct,
        SUM((payload->>'tokens_used')::int) FILTER (WHERE event_type = 'token_count') AS total_tokens
    FROM telemetry_events
    WHERE execution_id = %(execution_id)s
    GROUP BY execution_id
),
agent_history AS (
    SELECT
        agent_id,
        COUNT(*) FILTER (WHERE status = 'failed')::float / NULLIF(COUNT(*), 0) AS historical_agent_failure_rate
    FROM executions
    WHERE agent_id = (SELECT agent_id FROM executions WHERE execution_id = %(execution_id)s)
      AND started_at > NOW() - INTERVAL '30 days'
    GROUP BY agent_id
)
SELECT
    b.execution_duration_ms,
    b.step_count,
    t.avg_tool_latency_ms,
    t.failed_tool_calls,
    t.repeated_tool_call_count,
    t.model_response_latency_ms,
    t.tool_retry_count,
    tel.error_frequency,
    tel.context_utilization_pct,
    tel.total_tokens / NULLIF(b.execution_duration_ms / 1000.0, 0) AS token_consumption_rate,
    h.historical_agent_failure_rate
FROM exec_base b
LEFT JOIN tool_stats t USING (execution_id)
LEFT JOIN telemetry_stats tel USING (execution_id)
LEFT JOIN agent_history h ON b.agent_id = h.agent_id;
"""
```

---

## 3. Algorithm Comparison

| Algorithm | Type | Pros | Cons | When to Use |
|---|---|---|---|---|
| **Isolation Forest** | Unsupervised, anomaly detection | No labels needed; catches novel failure modes; fast inference; interpretable contamination parameter | Cannot output calibrated probabilities; high false-positive rate on structured tabular data; no feature importance | Use as a complementary anomaly scorer alongside XGBoost, especially for zero-day failure patterns not in training data |
| **Random Forest** | Supervised, ensemble classification | Robust to outliers; built-in feature importance; handles mixed feature types; low hyperparameter sensitivity | Slower than XGBoost; larger model size; less amenable to class weight tuning; no native probability calibration | Good fallback if XGBoost overfits; use when training data is noisy |
| **XGBoost** | Supervised, gradient boosted trees | Best-in-class on tabular data; fast training and inference; built-in `scale_pos_weight` for imbalance; SHAP-native; production-proven; `predict_proba` outputs calibrated probabilities | Requires labeled data; not naturally suited to sequence modeling; needs hyperparameter tuning | **Primary MVP model** — tabular features, labeled failures, production latency requirements |
| **LSTM** | Supervised, sequence model (deep learning) | Models temporal dependencies between steps natively; can process raw event sequences without feature engineering | Requires much more labeled data (>50k sequences); high inference latency (>100ms); complex to serve; harder to explain | Future extension when execution step sequences can be modeled end-to-end; not suitable for MVP |
| **Simple Threshold Rules** | Rule-based, deterministic | Zero training data needed; fully interpretable; no deployment infrastructure; instant iteration | Cannot generalize; high maintenance burden; misses compound failure modes; no probability output | Use as the baseline for comparison and as an emergency fallback if the ML model is unavailable |

**MVP Decision:** XGBoost for supervised failure prediction + Isolation Forest for anomaly detection side-channel. Simple threshold rules as the fallback when model is unavailable or below confidence threshold.

---

## 4. Chosen MVP Approach: XGBoost

### 4.1 Justification

**XGBoost** (`xgboost.XGBClassifier`) is selected as the primary MVP model for these concrete reasons:

1. **Interpretability via SHAP:** XGBoost has first-class SHAP integration (`xgboost.plot_importance`, `shap.TreeExplainer`). Every prediction can be explained at the feature level to the SRE audience. This is non-negotiable for a failure prediction platform where operators need to trust the model.

2. **Fast inference:** XGBoost inference on a 15-feature vector takes <1ms per prediction, well within the real-time prediction latency budget of <100ms (measured end-to-end including feature extraction).

3. **Handles class imbalance natively:** The `scale_pos_weight` hyperparameter directly compensates for imbalanced datasets (expected failure rate ~5–15%). No need for external resampling in the first iteration.

4. **Tabular data dominance:** The feature vector is entirely tabular (12 numeric features + derived features). The academic and industry evidence is consistent: gradient-boosted trees outperform neural networks on tabular data at this scale.

5. **Feature importance built-in:** `model.feature_importances_` and `model.get_booster().get_score(importance_type='gain')` provide global feature ranking for model debugging and stakeholder communication.

6. **Production maturity:** XGBoost is production-proven at scale (Kaggle, industry), has a stable scikit-learn API, and serializes cleanly with joblib.

### 4.2 Model Configuration

```python
from xgboost import XGBClassifier
from sklearn.calibration import CalibratedClassifierCV

base_model = XGBClassifier(
    n_estimators=300,
    max_depth=6,
    learning_rate=0.05,
    subsample=0.8,
    colsample_bytree=0.8,
    scale_pos_weight=8,          # ratio of negative:positive class (tune to dataset)
    eval_metric='aucpr',         # optimize for PR-AUC (better for imbalanced data than ROC-AUC)
    use_label_encoder=False,
    random_state=42,
    n_jobs=-1,
    tree_method='hist',          # CPU histogram method (no GPU needed; identical to GPU 'hist' on this dataset size)
    early_stopping_rounds=20,
)

# Platt scaling for probability calibration (XGBoost probabilities can be overconfident)
calibrated_model = CalibratedClassifierCV(base_model, method='sigmoid', cv=5)
```

### 4.3 Hyperparameter Tuning Strategy

```python
from sklearn.model_selection import TimeSeriesSplit
from optuna import create_study

def objective(trial):
    params = {
        "n_estimators": trial.suggest_int("n_estimators", 100, 500),
        "max_depth": trial.suggest_int("max_depth", 3, 8),
        "learning_rate": trial.suggest_float("learning_rate", 0.01, 0.3, log=True),
        "subsample": trial.suggest_float("subsample", 0.6, 1.0),
        "colsample_bytree": trial.suggest_float("colsample_bytree", 0.6, 1.0),
        "scale_pos_weight": trial.suggest_float("scale_pos_weight", 3, 15),
    }
    model = XGBClassifier(**params, eval_metric='aucpr', random_state=42)
    tscv = TimeSeriesSplit(n_splits=5)
    scores = cross_val_score(model, X_train, y_train, cv=tscv, scoring='average_precision')
    return scores.mean()

study = create_study(direction="maximize")
study.optimize(objective, n_trials=100)
```

**TimeSeriesSplit** is used instead of KFold — see §8 for mandatory justification.

---

## 5. Training Data Strategy

### 5.1 Synthetic Data Generation via Fault Injection

The MVP starts without real production failure data. A fault injection simulator generates synthetic executions by modifying parameters of simulated "normal" executions to trigger specific failure modes. The target is **≥5,000 synthetic executions** for MVP training, with ~15% failure rate (750 failure examples, 4,250 successes).

#### The 10 Fault Injection Scenarios

Each scenario maps to one or more `failure_type` values in `rca_reports.failure_type` and generates characteristic feature signatures:

| # | Scenario Name | Injected Faults | Resulting Feature Signature | Label |
|---|---|---|---|---|
| 1 | **Tool Timeout Loop** | Force `tool_calls.latency_ms` to increase geometrically (500ms → 2s → 8s → 32s) across 4 retries | `avg_tool_latency_ms` > 10,000; `tool_retry_count` > 3; `repeated_tool_call_count` > 2 | 1 |
| 2 | **Context Window Overflow** | Inject large retrieval outputs per step until `context_utilization_pct` → 95–100% | `context_utilization_pct` > 92; `token_consumption_rate` > 2000 | 1 |
| 3 | **Infinite Planning Loop** | Duplicate step generation: inject repeated identical steps (plan → plan → plan) | `step_count` > 3x expected; `repeated_tool_call_count` high; `execution_duration_ms` > 90th percentile | 1 |
| 4 | **Cascading Tool Failure** | Mark 3+ consecutive `tool_calls.success = FALSE` | `failed_tool_calls` > 3; `error_frequency` > 0.6; `failed_tool_ratio` > 0.5 | 1 |
| 5 | **Model Rate Limit Exhaustion** | Inject `rate_limit_hit` telemetry events every 30s; increase `model_response_latency_ms` to 30s | `model_response_latency_ms` > 25,000; `error_frequency` spikes; `tool_retry_count` > 5 | 1 |
| 6 | **Hallucination Death Spiral** | Inject low-quality outputs in `execution_steps.output` with increasing `error_entropy` | `error_entropy` > 3.5; `step_count` elevated (correction loops); `model_response_latency_ms` > baseline | 1 |
| 7 | **Dependency Service Failure** | Mark external tool calls failed with network-type error messages | `failed_tool_calls` > 2; `avg_tool_latency_ms` spikes at specific tool_name | 1 |
| 8 | **Configuration Error** | Inject invalid `arguments` JSONB in `tool_calls`; mark success=FALSE immediately | `failed_tool_calls` > 0 at step 1; `execution_duration_ms` very short; `step_count` = 1–2 | 1 |
| 9 | **Resource Exhaustion (Memory)** | Inject `memory_snapshot` telemetry events showing memory >90% utilization | Specific `payload` patterns in telemetry; `execution_duration_ms` gradually increasing | 1 |
| 10 | **Slow Degradation (Near-miss)** | Gradually increase latencies and error rates but execution ultimately succeeds after recovery | `avg_tool_latency_ms` elevated but not extreme; `tool_retry_count` > 1; `error_frequency` < 0.3 | 0 (with low confidence weight 0.7) |

**Scenario 10** (near-miss) is especially important: it teaches the model the difference between *a troubled execution that recovers* (label 0) and one that truly fails (label 1). The confidence weight < 1.0 reflects label uncertainty.

#### Fault Injection Implementation

```python
# fault_injector.py
import random
import numpy as np
from dataclasses import dataclass

@dataclass
class SyntheticExecution:
    avg_tool_latency_ms: float
    tool_retry_count: int
    failed_tool_calls: int
    error_frequency: float
    context_utilization_pct: float
    token_consumption_rate: float
    execution_duration_ms: float
    repeated_tool_call_count: int
    model_response_latency_ms: float
    step_count: int
    historical_agent_failure_rate: float
    error_entropy: float
    label: int
    confidence_weight: float = 1.0

def generate_normal_execution(agent_profile: dict) -> SyntheticExecution:
    """Generate a baseline successful execution with realistic noise."""
    return SyntheticExecution(
        avg_tool_latency_ms=np.random.lognormal(5.5, 0.5),  # ~250ms median
        tool_retry_count=random.randint(0, 1),
        failed_tool_calls=0,
        error_frequency=np.random.beta(1, 20),              # ~5% error rate
        context_utilization_pct=np.random.normal(45, 15),
        token_consumption_rate=np.random.normal(100, 30),
        execution_duration_ms=np.random.lognormal(9, 0.6),  # ~8s median
        repeated_tool_call_count=0,
        model_response_latency_ms=np.random.lognormal(6.5, 0.4),
        step_count=random.randint(3, 12),
        historical_agent_failure_rate=np.random.beta(2, 20),
        error_entropy=np.random.exponential(0.3),
        label=0,
    )

def inject_tool_timeout_loop(base: SyntheticExecution) -> SyntheticExecution:
    """Scenario 1: Geometric latency growth from repeated tool timeouts."""
    base.avg_tool_latency_ms = random.uniform(8000, 25000)
    base.tool_retry_count = random.randint(4, 10)
    base.repeated_tool_call_count = random.randint(2, 6)
    base.error_frequency = random.uniform(0.3, 0.7)
    base.execution_duration_ms = base.avg_tool_latency_ms * base.tool_retry_count
    base.label = 1
    return base

INJECTION_FUNCTIONS = {
    'tool_timeout_loop': inject_tool_timeout_loop,
    # ... (inject_context_overflow, inject_infinite_loop, etc.)
}

def generate_dataset(n_total: int = 5000, failure_rate: float = 0.15) -> list:
    n_failures = int(n_total * failure_rate)
    n_successes = n_total - n_failures
    
    dataset = []
    agent_profiles = [{"expected_steps": s} for s in [5, 8, 12, 20]]
    
    for _ in range(n_successes):
        profile = random.choice(agent_profiles)
        dataset.append(generate_normal_execution(profile))
    
    failure_types = list(INJECTION_FUNCTIONS.keys())
    for _ in range(n_failures):
        profile = random.choice(agent_profiles)
        base = generate_normal_execution(profile)
        inject_fn = random.choice(failure_types)
        dataset.append(INJECTION_FUNCTIONS[inject_fn](base))
    
    random.shuffle(dataset)
    return dataset
```

### 5.2 Label Schema

```python
# Label encoding
# y = 0: Successful execution (status = 'succeeded' or 'cancelled' cleanly)
# y = 1: Failed execution (status = 'failed' or 'timeout')

# confidence_weight: sample weight passed to model.fit(sample_weight=...)
# - 1.0: Clear failures and clear successes
# - 0.9: Executions that timed out (possibly transient infrastructure issue, not agent fault)
# - 0.7: Near-misses (Scenario 10): execution succeeded but showed failure-like patterns
# - 0.5: Recovered executions (failed mid-way, then recovery_actions succeeded)

LABEL_SCHEMA = {
    'succeeded': (0, 1.0),
    'failed': (1, 1.0),
    'timeout': (1, 0.9),
    'cancelled': (0, 0.9),  # may be intentional; ambiguous label
    'recovered': (1, 0.5),  # failed but healed; ambiguous for prediction
}
```

The confidence weight is passed to XGBoost via `model.fit(X_train, y_train, sample_weight=weights)`.

### 5.3 Train / Val / Test Split Strategy (Time-Based)

**Critical design constraint:** Splits MUST be time-based. See §8 for full justification.

```
Timeline: ──────────────────────────────────────────────────
              [     Training      ] [   Val   ] [   Test   ]
                 60% of time         20%          20%
              Jan-2026 to Aug-2026  Sep-Oct-26  Nov-Dec-26
```

```python
import pandas as pd
from sklearn.model_selection import TimeSeriesSplit

df = pd.DataFrame(dataset).sort_values('started_at')  # sort by execution start time

n = len(df)
train_end = int(n * 0.60)
val_end   = int(n * 0.80)

X_train = df.iloc[:train_end][FEATURE_COLS]
y_train = df.iloc[:train_end]['label']
w_train = df.iloc[:train_end]['confidence_weight']

X_val   = df.iloc[train_end:val_end][FEATURE_COLS]
y_val   = df.iloc[train_end:val_end]['label']

X_test  = df.iloc[val_end:][FEATURE_COLS]
y_test  = df.iloc[val_end:]['label']

# Validation set used for early stopping and threshold tuning
# Test set touched ONCE for final evaluation
```

**No data from the future is used to predict the past.** The test set represents executions the model has never seen and that occurred after the training window closed.

---

## 6. Class Imbalance Handling

Expected class distribution in production: ~5–15% failure rate. This imbalance requires deliberate handling. The strategy depends on the severity of imbalance and the deployment phase:

### 6.1 Strategy 1: `scale_pos_weight` (XGBoost Built-In) — Use First

```python
# If positive class (failures) = 10% of data:
# scale_pos_weight = n_negative / n_positive = 90 / 10 = 9
n_neg = (y_train == 0).sum()
n_pos = (y_train == 1).sum()
scale_pos_weight = n_neg / n_pos

model = XGBClassifier(scale_pos_weight=scale_pos_weight, ...)
```

**When to use:** This is the default starting point. It directly tells XGBoost to weight positive class errors `scale_pos_weight` times higher in the loss function. Zero preprocessing overhead. Use as the first imbalance mitigation.

**Limitation:** Does not change the underlying data distribution; purely a loss function adjustment. If the imbalance is extreme (>1:50), data resampling is additionally needed.

### 6.2 Strategy 2: SMOTE (Synthetic Minority Oversampling) — Use for Extreme Imbalance

```python
from imblearn.over_sampling import SMOTE
from imblearn.pipeline import Pipeline as ImbPipeline

smote = SMOTE(
    sampling_strategy=0.3,   # oversample minority to 30% of majority
    k_neighbors=5,
    random_state=42,
)
X_resampled, y_resampled = smote.fit_resample(X_train, y_train)
```

**When to use:** When failure rate drops below 5% in production data. SMOTE generates synthetic minority examples by interpolating between existing failure examples in feature space. This creates a more balanced training distribution.

**Caution:** SMOTE must be applied **only to the training set**, never to validation or test sets. Synthetic examples applied to validation/test would constitute data leakage.

**Limitation:** SMOTE assumes features are continuous and meaningful as linear interpolants. For features like `repeated_tool_call_count` (integers), interpolation may produce fractional values that require rounding.

### 6.3 Strategy 3: Threshold Tuning — Use at Deployment Time

```python
from sklearn.metrics import precision_recall_curve
import numpy as np

# Get probability predictions on validation set
y_proba_val = calibrated_model.predict_proba(X_val)[:, 1]

# Compute precision-recall curve
precisions, recalls, thresholds = precision_recall_curve(y_val, y_proba_val)

# Find threshold that maximizes F1-score (or use F_beta for recall-heavy operation)
f1_scores = 2 * precisions * recalls / (precisions + recalls + 1e-8)
optimal_threshold = thresholds[np.argmax(f1_scores)]

# For high-recall mode (SRE preference: catch all failures, tolerate false alarms):
# Find threshold where recall >= 0.90
recall_target = 0.90
high_recall_threshold = thresholds[np.where(recalls[:-1] >= recall_target)[0].max()]

print(f"Default threshold (max F1): {optimal_threshold:.3f}")
print(f"High-recall threshold (recall≥0.90): {high_recall_threshold:.3f}")
```

**When to use:** Threshold tuning is always applied as the final step, independent of training. It adjusts the operating point on the ROC/PR curve without retraining the model. Use when the business priority shifts (e.g., SREs prefer high recall to avoid missing failures, even at the cost of more false alarms).

---

## 7. Model Evaluation Plan

### 7.1 Metric Selection Rationale

For imbalanced binary classification in a failure prediction context:
- **PR-AUC > ROC-AUC** as the primary metric: ROC-AUC is optimistic on imbalanced datasets (a model predicting all 0s still gets ~0.9 ROC-AUC if failure rate is 10%). PR-AUC is sensitive to positive class performance.
- **Recall > Precision** as the deployment priority: Missing a failure (false negative) is more costly than a spurious alert (false positive). Design for recall ≥ 0.85.
- **Calibration error:** Since we expose `failure_probability` on the dashboard, the probability must be meaningful. A model with PR-AUC=0.90 but poor calibration is misleading to operators.
- **Prediction lead time:** A model that correctly predicts failure 1 step before the final crash is less useful than one that predicts it 5 steps ahead. This is a domain-specific metric.

### 7.2 Metrics Table

| Metric | Formula | Target (MVP) | Measurement Tool | Interpretation |
|---|---|---|---|---|
| **Precision** | TP / (TP + FP) | ≥ 0.70 | `sklearn.metrics.precision_score` | Of predicted failures, 70%+ must be real failures. Too many false alarms erode SRE trust. |
| **Recall** | TP / (TP + FN) | ≥ 0.85 | `sklearn.metrics.recall_score` | Catch 85%+ of actual failures. Missed failures are the primary cost. |
| **F1-Score** | 2 × (P × R) / (P + R) | ≥ 0.77 | `sklearn.metrics.f1_score` | Harmonic mean; balanced measure for threshold selection. |
| **ROC-AUC** | Area under ROC curve | ≥ 0.88 | `sklearn.metrics.roc_auc_score` | Rank-ordering quality; independent of threshold. |
| **PR-AUC** | Area under Precision-Recall curve | ≥ 0.75 | `sklearn.metrics.average_precision_score` | **Primary metric.** Critical for imbalanced data; directly measures positive class detection quality. |
| **Calibration Error (ECE)** | Expected Calibration Error | ≤ 0.08 | `sklearn.calibration.calibration_curve` + ECE computation | Measures how well `predict_proba` matches observed frequencies. Required for dashboard trust. |
| **Prediction Lead Time** | `failure_actual_at - predicted_at` (seconds) | ≥ 30s median | Custom metric (domain-specific) | How early the model warns before actual failure. Must be actionable. |
| **False Positive Rate** | FP / (FP + TN) | ≤ 0.15 | `1 - specificity` | At most 15% of successful executions flagged as failures. |

### 7.3 Evaluation Code

```python
from sklearn.metrics import (
    classification_report, roc_auc_score, average_precision_score,
    precision_recall_curve, calibration_curve
)
import numpy as np

def evaluate_model(model, X_test, y_test, threshold=0.5):
    y_proba = model.predict_proba(X_test)[:, 1]
    y_pred  = (y_proba >= threshold).astype(int)
    
    report = classification_report(y_test, y_pred, target_names=['success', 'failure'])
    roc_auc = roc_auc_score(y_test, y_proba)
    pr_auc  = average_precision_score(y_test, y_proba)
    
    # Calibration error
    prob_true, prob_pred = calibration_curve(y_test, y_proba, n_bins=10)
    ece = np.mean(np.abs(prob_true - prob_pred))
    
    print(report)
    print(f"ROC-AUC:           {roc_auc:.4f}")
    print(f"PR-AUC:            {pr_auc:.4f}")
    print(f"Calibration Error: {ece:.4f}")
    
    return {"roc_auc": roc_auc, "pr_auc": pr_auc, "ece": ece}
```

---

## 8. Data Leakage Prevention

### 8.1 Why Time-Based Splits Are Mandatory

This is not optional. Random splitting of execution records into train/val/test sets **violates the fundamental assumption** of the trained model:

> *The model is trained on past executions and must generalize to future executions.*

With random splits, training data can include executions from December 2026 while the test set includes executions from January 2026. The model learns temporal patterns (agent failure rates in a specific deployment period, seasonal load patterns, model version behavior) that it would never have available in production. This inflates reported metrics by **10–20 percentage points** while the production model performs worse than the numbers suggest.

**Concrete example:** If `historical_agent_failure_rate` for an agent spikes in November due to a bad deployment, and that spike is included in training data for September executions (via random shuffle), the model learns future-contaminated information.

### 8.2 Leakage Risk Inventory

| Leakage Source | Risk | Mitigation |
|---|---|---|
| **Random train/test split** | Training on future executions; inflated metrics | Always sort by `started_at` and split chronologically |
| **`historical_agent_failure_rate` computed over all time** | Includes future failures in a historical rate used at training time | Compute using only data available at the time of that execution's start (point-in-time correct feature) |
| **SMOTE applied before split** | Synthetic points generated from both train and test examples | Apply SMOTE only after splitting; fit SMOTE only on training data |
| **StandardScaler fit on full dataset** | Test set statistics leak into scaler training | Fit scaler on X_train only; transform X_val and X_test using the train-fit scaler |
| **Hyperparameter search using test set** | Overfitting to test set via repeated evaluation | Use validation set for hyperparameter search; test set is touched once for final reporting |
| **Target encoding using labels from full dataset** | Test labels are visible during training encoding | Use leave-one-out or k-fold target encoding within the training partition only |
| **Cross-validation with KFold** | Future folds become training data for past folds | Use `TimeSeriesSplit` exclusively |

### 8.3 Point-in-Time Correct Feature Engineering

```python
def compute_historical_failure_rate(agent_id: str, as_of_time: datetime, conn) -> float:
    """
    CORRECT: Compute failure rate using only executions that completed BEFORE as_of_time.
    WRONG:   SELECT AVG(failed) FROM executions WHERE agent_id = $1
             (would include future executions)
    """
    result = conn.execute("""
        SELECT
            COUNT(*) FILTER (WHERE status = 'failed')::float / NULLIF(COUNT(*), 0)
        FROM executions
        WHERE agent_id = %(agent_id)s
          AND completed_at < %(as_of_time)s   -- point-in-time constraint
          AND started_at > %(as_of_time)s - INTERVAL '30 days'
    """, {"agent_id": agent_id, "as_of_time": as_of_time})
    return result.scalar() or 0.0
```

---

## 9. Model Deployment

### 9.1 FastAPI Inference Endpoint

```python
# prediction_service/main.py
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field
import joblib, numpy as np, logging, time
from typing import Optional

app = FastAPI(title="Failure Prediction Service", version="1.0.0")
logger = logging.getLogger(__name__)

class PredictionRequest(BaseModel):
    execution_id: str
    avg_tool_latency_ms: float = Field(ge=0)
    tool_retry_count: int = Field(ge=0)
    failed_tool_calls: int = Field(ge=0)
    error_frequency: float = Field(ge=0.0, le=1.0)
    context_utilization_pct: float = Field(ge=0.0, le=100.0)
    token_consumption_rate: float = Field(ge=0)
    execution_duration_ms: float = Field(ge=0)
    repeated_tool_call_count: int = Field(ge=0)
    model_response_latency_ms: float = Field(ge=0)
    step_count: int = Field(ge=1)
    historical_agent_failure_rate: float = Field(ge=0.0, le=1.0)
    error_entropy: float = Field(ge=0.0)

class PredictionResponse(BaseModel):
    execution_id: str
    failure_probability: float
    risk_category: str
    model_version: str
    features_used: dict
    prediction_latency_ms: float

FEATURE_ORDER = [
    "avg_tool_latency_ms", "tool_retry_count", "failed_tool_calls",
    "error_frequency", "context_utilization_pct", "token_consumption_rate",
    "execution_duration_ms", "repeated_tool_call_count", "model_response_latency_ms",
    "step_count", "historical_agent_failure_rate", "error_entropy"
]

def load_active_model():
    """Load the active model from the model registry path."""
    # In production: query model_versions WHERE is_active=TRUE AND model_type='failure_predictor'
    return joblib.load("/models/failure_predictor_active.pkl")

model = load_active_model()
MODEL_VERSION = "1.0.0"

def probability_to_category(prob: float) -> str:
    if prob < 0.30:   return "low"
    if prob < 0.60:   return "medium"
    if prob < 0.85:   return "high"
    return "critical"

@app.post("/predict", response_model=PredictionResponse)
async def predict_failure(request: PredictionRequest):
    start_time = time.monotonic()
    
    features = {col: getattr(request, col) for col in FEATURE_ORDER}
    X = np.array([[features[col] for col in FEATURE_ORDER]])
    
    try:
        prob = float(model.predict_proba(X)[0, 1])
    except Exception as e:
        logger.error(f"Model inference failed for execution {request.execution_id}: {e}")
        raise HTTPException(status_code=500, detail="Model inference error")
    
    latency_ms = (time.monotonic() - start_time) * 1000
    
    return PredictionResponse(
        execution_id=request.execution_id,
        failure_probability=prob,
        risk_category=probability_to_category(prob),
        model_version=MODEL_VERSION,
        features_used=features,
        prediction_latency_ms=latency_ms,
    )

@app.get("/health")
def health():
    return {"status": "ok", "model_version": MODEL_VERSION}
```

### 9.2 Model Artifact Storage

| Artifact | Format | Location | Description |
|---|---|---|---|
| Trained model | `joblib` pickle | `/models/failure_predictor_v{version}.pkl` | Primary serialized model (joblib preferred over pickle for numpy arrays; more efficient) |
| Feature scaler | `joblib` pickle | `/models/scaler_v{version}.pkl` | StandardScaler fit on training data; must be loaded alongside model |
| SHAP explainer | `joblib` pickle | `/models/shap_explainer_v{version}.pkl` | Pre-built TreeExplainer for fast SHAP inference |
| Training metadata | JSON | `/models/metadata_v{version}.json` | Training date, dataset size, hyperparameters, evaluation metrics |
| Feature names | JSON | `/models/features_v{version}.json` | Ordered feature list; ensures request vector aligns with training vector |

```python
# model_persistence.py
import joblib, json
from pathlib import Path

def save_model_artifacts(model, scaler, explainer, version: str, metrics: dict, base_path: str = "/models"):
    p = Path(base_path)
    p.mkdir(parents=True, exist_ok=True)
    
    joblib.dump(model,     p / f"failure_predictor_v{version}.pkl")
    joblib.dump(scaler,    p / f"scaler_v{version}.pkl")
    joblib.dump(explainer, p / f"shap_explainer_v{version}.pkl")
    
    with open(p / f"metadata_v{version}.json", "w") as f:
        json.dump({"version": version, "metrics": metrics, "features": FEATURE_ORDER}, f, indent=2)
    
    # Update symlink: failure_predictor_active.pkl → failure_predictor_v{version}.pkl
    active_link = p / "failure_predictor_active.pkl"
    if active_link.exists(): active_link.unlink()
    active_link.symlink_to(p / f"failure_predictor_v{version}.pkl")
```

### 9.3 Versioning Strategy

- **Semantic versioning:** `MAJOR.MINOR.PATCH`
  - MAJOR: Architecture change (new feature set, different algorithm)
  - MINOR: Retrained on new data with same features
  - PATCH: Threshold or calibration adjustment only
- **Model registry:** `model_versions` database table (see DATABASE_SCHEMA.md §3.9) records all versions with their metrics and artifact paths.
- **Active model:** Only one model per type has `is_active=TRUE` (enforced by partial unique index).
- **Shadow mode:** New model can be deployed in shadow mode — predictions logged but not acted upon — while the production model still serves. Shadow performance is compared for 1 week before promotion.
- **Rollback:** Deactivate new version, reactivate previous version via DB update. Zero-downtime because inference service polls DB for active model on each request (or on a 60s cache TTL).

---

## 10. Model Monitoring

### 10.1 Concept Drift Detection

**Problem:** The statistical properties of agent executions (and their failures) change over time. New agent types are deployed, LLM providers change rate limits, failure modes evolve. The model's training distribution drifts from the production distribution. Without monitoring, model performance degrades silently.

**Detection approaches:**

| Drift Type | Detection Method | Trigger Threshold | Action |
|---|---|---|---|
| **Input feature drift** | Population Stability Index (PSI) per feature | PSI > 0.2 for any feature | Alert + schedule retraining |
| **Label drift** | Monitor rolling failure rate (7-day window) vs. training failure rate | > 2× deviation | Immediate investigation |
| **Prediction distribution drift** | Kolmogorov-Smirnov test on predicted probabilities (weekly) | p-value < 0.05 | Alert |
| **Performance drift** | Rolling precision, recall on labeled outcomes (1-week window) | Recall drops > 10% | Emergency retraining |

```python
# drift_monitor.py
import numpy as np
from scipy.stats import ks_2samp

def compute_psi(reference: np.ndarray, production: np.ndarray, bins: int = 10) -> float:
    """Population Stability Index. PSI > 0.2 = significant drift."""
    ref_pct, edges = np.histogram(reference, bins=bins, density=True)
    prod_pct, _    = np.histogram(production, bins=edges, density=True)
    ref_pct  = np.clip(ref_pct,  1e-8, None)
    prod_pct = np.clip(prod_pct, 1e-8, None)
    return float(np.sum((ref_pct - prod_pct) * np.log(ref_pct / prod_pct)))

def detect_drift(reference_features: np.ndarray, production_features: np.ndarray) -> dict:
    drift_report = {}
    for i, feat_name in enumerate(FEATURE_ORDER):
        psi = compute_psi(reference_features[:, i], production_features[:, i])
        ks_stat, p_val = ks_2samp(reference_features[:, i], production_features[:, i])
        drift_report[feat_name] = {
            "psi": round(psi, 4),
            "ks_p_value": round(p_val, 4),
            "drifted": psi > 0.2 or p_val < 0.05,
        }
    return drift_report
```

### 10.2 Performance Degradation Triggers

The following conditions trigger an alert or retraining workflow:

```python
RETRAINING_TRIGGERS = {
    "recall_drop":        {"metric": "recall",    "threshold_abs_drop": 0.10, "action": "retrain"},
    "pr_auc_drop":        {"metric": "pr_auc",    "threshold_abs_drop": 0.08, "action": "retrain"},
    "feature_drift":      {"metric": "max_psi",   "threshold_value":    0.25, "action": "alert_and_retrain"},
    "label_rate_spike":   {"metric": "failure_rate_7d", "threshold_ratio": 2.0, "action": "alert"},
    "model_age":          {"metric": "days_since_training", "threshold_days": 30, "action": "schedule_retrain"},
}
```

### 10.3 Retraining Schedule

| Trigger | Retraining Type | Timeline |
|---|---|---|
| Scheduled monthly | Full retrain on 90-day rolling window | Day 1 of each month |
| Performance degradation (Recall drop >10%) | Emergency full retrain | Within 48 hours of alert |
| Feature drift (PSI >0.2) | Targeted retrain + feature investigation | Within 1 week |
| New agent type onboarded | Incremental update | Within 7 days of onboarding |

---

## 11. Online Learning Extension (Future)

### 11.1 Why Online Learning

The batch retraining schedule (monthly) means the model can be up to 30 days stale. For fast-changing deployment environments (new LLM models, new agent types, infrastructure changes), this staleness gap is too large. Online learning updates the model incrementally with each new labeled execution, reducing the staleness to hours.

### 11.2 River Library: Incremental Learning

[River](https://riverml.xyz) is the Python library for online/streaming machine learning. It implements scikit-learn-compatible estimators that update with one example at a time (`model.learn_one(x, y)`).

```python
# online_learning_service.py
from river import ensemble, preprocessing, metrics, drift

# Online-equivalent of XGBoost: Adaptive Random Forest (ARF)
# XGBoost itself does not support online learning; ARF is the proven online alternative
model = ensemble.AdaptiveRandomForestClassifier(
    n_models=10,
    seed=42,
    drift_detector=drift.ADWIN(),     # ADWIN: Adaptive Windowing drift detector
    warning_detector=drift.ADWIN(delta=0.1),
)

scaler = preprocessing.StandardScaler()

# Metric trackers (online)
roc_auc_online = metrics.ROCAUC()
recall_online   = metrics.Recall()

def process_execution_outcome(features: dict, label: int):
    """
    Called after each execution completes with ground-truth label.
    Updates the online model and metrics.
    """
    # Normalize
    x_scaled = scaler.learn_one(features).transform_one(features)
    
    # Predict BEFORE learning (true online evaluation)
    y_pred_proba = model.predict_proba_one(x_scaled)
    prob_failure = y_pred_proba.get(1, 0.0)
    
    # Update metrics
    roc_auc_online.update(label, prob_failure)
    recall_online.update(label, int(prob_failure >= 0.5))
    
    # Learn from this example
    model.learn_one(x_scaled, label)
    
    return prob_failure
```

### 11.3 Hybrid Strategy (Recommended)

Online learning complements but does not replace batch retraining. The recommended production setup:

```
Batch XGBoost (monthly retrain) → provides strong baseline, handles concept drift globally
                        ↓
Online ARF layer (continuous) → fine-tunes on recent distribution shifts, handles local drift
                        ↓
Ensemble output: weighted average of batch XGBoost (0.7) + online ARF (0.3)
Weights adjust dynamically based on rolling recall on recent labeled examples.
```

This avoids the **catastrophic forgetting** problem in pure online learning, where a brief period of unusual executions can overwrite learned patterns from months of training.

---

## 12. Explainability: SHAP

### 12.1 Why SHAP for This Platform

**SHAP (SHapley Additive exPlanations)** is mandatory — not optional — for a failure prediction platform. SREs and AI engineers must understand *why* the model predicted failure, or they will not act on the alert. "The model predicts 87% failure probability" without explanation is not actionable. "The model predicts 87% failure probability because: `context_utilization_pct` = 94% (+0.42 SHAP), `failed_tool_calls` = 3 (+0.31 SHAP), `avg_tool_latency_ms` = 15,200ms (+0.28 SHAP)" is immediately actionable.

SHAP is chosen over LIME and built-in `feature_importances_` because:
- **Consistent:** SHAP values are unique (satisfy efficiency, symmetry, dummy, additivity axioms from cooperative game theory).
- **Local AND global:** Per-prediction explanation AND global importance ranking from the same framework.
- **XGBoost native:** `shap.TreeExplainer` computes exact SHAP values in O(TLD) time (T trees, L leaves, D depth) — microseconds per prediction, not seconds.

### 12.2 Global Feature Importance

```python
import shap
import matplotlib.pyplot as plt

explainer = shap.TreeExplainer(model.estimator)  # unwrap CalibratedClassifierCV
shap_values = explainer.shap_values(X_test)

# Summary plot: global feature importance
shap.summary_plot(shap_values, X_test, feature_names=FEATURE_ORDER, plot_type="bar")
plt.savefig("/reports/shap_global_importance.png", dpi=150, bbox_inches='tight')
```

### 12.3 Per-Prediction Explanation

```python
def explain_prediction(execution_id: str, features: dict, model, explainer) -> dict:
    """
    Returns a structured per-prediction SHAP explanation for the dashboard.
    """
    X = np.array([[features[col] for col in FEATURE_ORDER]])
    shap_vals = explainer.shap_values(X)[0]
    
    base_value = explainer.expected_value
    prediction  = model.predict_proba(X)[0, 1]
    
    # Build explanation: features sorted by absolute SHAP contribution
    contributions = sorted(
        [
            {
                "feature": feat,
                "value": round(float(features[feat]), 3),
                "shap": round(float(shap_vals[i]), 4),
                "direction": "risk" if shap_vals[i] > 0 else "safety",
            }
            for i, feat in enumerate(FEATURE_ORDER)
        ],
        key=lambda x: abs(x["shap"]),
        reverse=True,
    )
    
    return {
        "execution_id": execution_id,
        "failure_probability": round(prediction, 4),
        "base_rate": round(float(base_value), 4),
        "top_contributors": contributions[:5],  # top 5 for dashboard display
        "all_contributions": contributions,
    }
```

### 12.4 Example SHAP Explanation Output

```json
{
  "execution_id": "a3f9-...",
  "failure_probability": 0.871,
  "base_rate": 0.123,
  "top_contributors": [
    {
      "feature": "context_utilization_pct",
      "value": 94.2,
      "shap": 0.421,
      "direction": "risk"
    },
    {
      "feature": "failed_tool_calls",
      "value": 3.0,
      "shap": 0.312,
      "direction": "risk"
    },
    {
      "feature": "avg_tool_latency_ms",
      "value": 15200.0,
      "shap": 0.284,
      "direction": "risk"
    },
    {
      "feature": "repeated_tool_call_count",
      "value": 2.0,
      "shap": 0.197,
      "direction": "risk"
    },
    {
      "feature": "historical_agent_failure_rate",
      "value": 0.08,
      "shap": -0.052,
      "direction": "safety"
    }
  ]
}
```

This output is consumed directly by the React frontend to render the explanation card: a horizontal bar chart of SHAP contributions, color-coded red (risk) / green (safety), shown alongside the probability gauge.

### 12.5 Waterfall Plot for Incident Reports

```python
def generate_shap_waterfall(features: dict, model, explainer, output_path: str):
    X = np.array([[features[col] for col in FEATURE_ORDER]])
    shap_explanation = explainer(X)
    
    shap.waterfall_plot(shap_explanation[0], max_display=12, show=False)
    plt.savefig(output_path, dpi=150, bbox_inches='tight')
    plt.close()
    return output_path
```

The waterfall plot is embedded in the generated RCA report PDF for incident retrospectives.

---

*End of ML_DESIGN.md*
