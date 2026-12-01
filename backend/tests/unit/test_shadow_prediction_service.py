"""Unit tests for read-only shadow-mode prediction service, safety, and isolation."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from app.ml.checkpoints.checkpoint_feature_builder import (
    CheckpointExecutionRecord,
    CheckpointStepRecord,
    CheckpointTelemetryRecord,
    CheckpointToolCallRecord,
    extract_live_checkpoint_features,
)
from app.ml.feature_pipeline import AgentRecord
from app.services.agents.agent_service import AgentService
from app.services.prediction.shadow_prediction_service import (
    EXPECTED_VARIANT_B_FEATURES,
    ShadowPredictionService,
)


def test_shadow_model_loads_variant_b_23_features_and_calibrates() -> None:
    bundle = ShadowPredictionService.load_model("ml/artifacts/shadow_checkpoint_v1")
    assert bundle.available is True
    assert bundle.model_version == "checkpoint-xgb-b-v1.0.0"
    assert bundle.feature_schema_version == "1.0.0"
    assert bundle.threshold == 0.58
    assert len(bundle.feature_columns) == 23
    assert bundle.feature_columns == EXPECTED_VARIANT_B_FEATURES
    assert "recent_failure_rate_1h" not in bundle.feature_columns

    import math

    import pandas as pd

    test_df = pd.read_csv("ml/datasets/checkpoints_v2/test.csv")
    neg_row = test_df[test_df["target_will_fail"] == 0].iloc[0][list(EXPECTED_VARIANT_B_FEATURES)].to_dict()
    pos_row = test_df[test_df["target_will_fail"] == 1].iloc[0][list(EXPECTED_VARIANT_B_FEATURES)].to_dict()

    low_raw, low_cal = ShadowPredictionService._predict_sync(neg_row)
    high_raw, high_cal = ShadowPredictionService._predict_sync(pos_row)
    assert 0.0 <= low_cal <= 1.0
    assert 0.0 <= high_cal <= 1.0
    assert high_cal > low_cal
    assert high_raw > low_raw

    # Verify Platt calibration matches manifest logistic coefficients
    expected_cal = 1.0 / (
        1.0
        + math.exp(
            -(
                bundle.platt_calibrator.coef_[0][0] * high_raw
                + bundle.platt_calibrator.intercept_[0]
            )
        )
    )
    assert high_cal == pytest.approx(expected_cal, abs=1e-6)


def test_shadow_model_graceful_degradation_when_missing(tmp_path: Path) -> None:
    bundle = ShadowPredictionService.load_model(tmp_path / "nonexistent")
    assert bundle.available is False
    assert bundle.load_error is not None
    # Restore valid bundle for subsequent tests
    ShadowPredictionService.load_model("ml/artifacts/shadow_checkpoint_v1")


def test_shadow_model_rejects_corrupted_sha256(tmp_path: Path) -> None:
    src = Path("ml/artifacts/shadow_checkpoint_v1")
    manifest = json.loads((src / "shadow_model_manifest.json").read_text(encoding="utf-8"))
    manifest["artifacts"]["xgboost_model"]["sha256"] = "0" * 64
    (tmp_path / "shadow_model_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    bundle = ShadowPredictionService.load_model(tmp_path)
    assert bundle.available is False
    assert "SHA-256" in (bundle.load_error or "") or "Missing" in (bundle.load_error or "")
    ShadowPredictionService.load_model("ml/artifacts/shadow_checkpoint_v1")


def test_live_checkpoint_feature_extraction_point_in_time_and_policies() -> None:
    t0 = datetime(2026, 11, 15, 12, 0, 0, tzinfo=UTC)
    exec_rec = CheckpointExecutionRecord(
        execution_id="exec-1",
        agent_id="agent-1",
        task_id="task-1",
        status="running",
        started_at=t0,
        completed_at=None,
    )
    agent = AgentRecord(
        agent_id="agent-1",
        type="react",
        config={"expected_steps": 6},
        created_at=t0 - timedelta(days=5),
    )
    steps = [
        CheckpointStepRecord("s1", "exec-1", 1, "reasoning", 500, t0),
        CheckpointStepRecord("s2", "exec-1", 2, "tool_call", 1000, t0 + timedelta(milliseconds=500)),
        CheckpointStepRecord("s3", "exec-1", 3, "tool_call", 1200, t0 + timedelta(milliseconds=1500)),
        # Future step 4 starts after mid_50pct (step 3)
        CheckpointStepRecord("s4", "exec-1", 4, "reasoning", 900, t0 + timedelta(milliseconds=2700)),
    ]
    tcs = [
        CheckpointToolCallRecord("exec-1", "agent-1", "s2", "search_web", 400, True, None, t0 + timedelta(milliseconds=600)),
        # Future tool call at step 4 (must NOT appear in early_step_2 or mid_50pct)
        CheckpointToolCallRecord("exec-1", "agent-1", "s4", "http_api", 500, False, "timeout", t0 + timedelta(milliseconds=2800)),
    ]
    evs = [
        CheckpointTelemetryRecord("exec-1", "agent-1", "token_count", "info", {"total_tokens": 120}, t0 + timedelta(milliseconds=700)),
        # Future error event after step 3
        CheckpointTelemetryRecord("exec-1", "agent-1", "error", "error", {}, t0 + timedelta(milliseconds=3500)),
    ]

    res_early = extract_live_checkpoint_features(
        exec_rec, agent, steps, tcs, evs, [], [], concurrent_executions_at_t=1, checkpoint_policy="early_step_2"
    )
    assert res_early is not None
    feat_early, cp_t2, step2 = res_early
    assert step2 == 2
    assert cp_t2 == t0 + timedelta(milliseconds=1500)
    assert feat_early["tool_call_count_so_far"] == 1
    assert feat_early["tool_failure_count_so_far"] == 0
    assert feat_early["error_events_so_far"] == 0
    assert feat_early["tokens_consumed_so_far"] == 120

    res_mid = extract_live_checkpoint_features(
        exec_rec, agent, steps, tcs, evs, [], [], concurrent_executions_at_t=1, checkpoint_policy="mid_50pct"
    )
    assert res_mid is not None
    feat_mid, cp_t3, step3 = res_mid
    assert step3 == 3
    assert cp_t3 == t0 + timedelta(milliseconds=2700)
    assert feat_mid["tool_failure_count_so_far"] == 0

    # Cancelled executions must be skipped
    cancelled_exec = CheckpointExecutionRecord("exec-2", "agent-1", "t2", "cancelled", t0, t0 + timedelta(seconds=1))
    assert (
        extract_live_checkpoint_features(
            cancelled_exec, agent, steps, tcs, evs, [], [], 0, "early_step_2"
        )
        is None
    )


@pytest.mark.asyncio
async def test_execution_unaffected_by_shadow_enqueue_failure() -> None:
    with patch(
        "app.services.prediction.shadow_stream_worker.ShadowStreamProducer.enqueue_execution_checkpoints",
        new=AsyncMock(side_effect=RuntimeError("Redis down")),
    ):
        # Must not raise
        await AgentService.enqueue_shadow_checkpoints_safe(uuid.uuid4())


def test_shadow_service_has_zero_recovery_imports() -> None:
    import inspect

    import app.services.prediction.shadow_prediction_service as svc_mod
    import app.services.prediction.shadow_stream_worker as wrk_mod

    src = inspect.getsource(svc_mod) + inspect.getsource(wrk_mod)
    assert "RecoveryAction" not in src
    assert "recovery_service" not in src

