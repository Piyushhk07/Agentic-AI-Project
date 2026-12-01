"""Read-Only Shadow-Mode In-Flight Checkpoint Prediction Service.

Loads the validated Variant B (23-feature, excluding recent_failure_rate_1h)
XGBoost model and validation-fitted Platt calibrator once at startup.
Extracts point-in-time checkpoint features, runs bounded CPU inference,
persists predictions idempotently to ``shadow_predictions``, and NEVER
modifies executions or triggers recovery actions.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import joblib
import numpy as np
import pandas as pd
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.models.agent import Agent
from app.db.models.execution import Execution, ExecutionStep, ToolCall
from app.db.models.shadow_prediction import ShadowPrediction
from app.db.models.telemetry import TelemetryEvent
from app.ml.checkpoints.checkpoint_contract import (
    CHECKPOINT_FEATURE_COLUMNS,
    assert_no_checkpoint_leakage,
)
from app.ml.checkpoints.checkpoint_feature_builder import (
    CheckpointExecutionRecord,
    CheckpointStepRecord,
    CheckpointTelemetryRecord,
    CheckpointToolCallRecord,
    extract_live_checkpoint_features,
)
from app.ml.feature_pipeline import AgentRecord
from app.schemas.shadow_prediction_schemas import (
    ShadowPredictionHealthResponse,
    ShadowPredictionListResponse,
    ShadowPredictionOverviewResponse,
    ShadowPredictionResponse,
)

logger = logging.getLogger(__name__)

EXPECTED_VARIANT_B_FEATURES: tuple[str, ...] = tuple(
    c for c in CHECKPOINT_FEATURE_COLUMNS if c != "recent_failure_rate_1h"
)


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _sanitize_error(err: Exception | str) -> str:
    msg = str(err).replace("\n", " ").strip()
    return msg[:300] if len(msg) > 300 else msg


@dataclass
class ShadowModelBundle:
    """In-memory loaded Variant B XGBoost model, Platt calibrator, and metadata."""

    available: bool = False
    model_version: str = settings.shadow_model_version
    feature_schema_version: str = settings.shadow_feature_schema_version
    variant_name: str = "B_no_recent_failure_rate_1h"
    feature_columns: tuple[str, ...] = EXPECTED_VARIANT_B_FEATURES
    threshold: float = settings.shadow_threshold
    calibration_method: str = "platt_scaling_validation_only"
    xgb_model: Any = None
    platt_calibrator: Any = None
    load_time_ms: float | None = None
    load_error: str | None = None


@dataclass
class ShadowRuntimeStats:
    """Process-local runtime counters and latency samples for observability."""

    duplicate_event_count: int = 0
    inference_latencies_ms: list[float] = field(default_factory=list)
    feature_latencies_ms: list[float] = field(default_factory=list)
    e2e_latencies_ms: list[float] = field(default_factory=list)

    def record_latencies(self, feat_ms: float, inf_ms: float, e2e_ms: float) -> None:
        self.feature_latencies_ms.append(feat_ms)
        self.inference_latencies_ms.append(inf_ms)
        self.e2e_latencies_ms.append(e2e_ms)
        if len(self.inference_latencies_ms) > 1000:
            self.feature_latencies_ms = self.feature_latencies_ms[-500:]
            self.inference_latencies_ms = self.inference_latencies_ms[-500:]
            self.e2e_latencies_ms = self.e2e_latencies_ms[-500:]


class ShadowPredictionService:
    """Read-only shadow-mode checkpoint prediction service."""

    _bundle: ShadowModelBundle = ShadowModelBundle()
    _stats: ShadowRuntimeStats = ShadowRuntimeStats()

    @classmethod
    def load_model(cls, model_dir: Path | str | None = None) -> ShadowModelBundle:
        """Load and validate the Variant B XGBoost model and Platt calibrator once."""
        t0 = time.perf_counter()
        target_dir = Path(model_dir or settings.shadow_model_dir)
        manifest_path = target_dir / "shadow_model_manifest.json"

        try:
            if not manifest_path.exists():
                raise FileNotFoundError(f"Shadow model manifest not found: {manifest_path}")

            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            feature_cols = tuple(manifest.get("feature_columns", []))
            if feature_cols != EXPECTED_VARIANT_B_FEATURES or len(feature_cols) != 23:
                raise ValueError(
                    f"Feature contract mismatch: expected 23 Variant B features, got {len(feature_cols)}"
                )
            assert_no_checkpoint_leakage(feature_cols)

            if manifest.get("model_version") != settings.shadow_model_version:
                raise ValueError(
                    f"Model version mismatch: {manifest.get('model_version')} != "
                    f"{settings.shadow_model_version}"
                )
            if manifest.get("feature_schema_version") != settings.shadow_feature_schema_version:
                raise ValueError(
                    f"Feature schema mismatch: {manifest.get('feature_schema_version')} != "
                    f"{settings.shadow_feature_schema_version}"
                )

            xgb_info = manifest["artifacts"]["xgboost_model"]
            platt_info = manifest["artifacts"]["platt_calibrator"]
            xgb_path = target_dir / xgb_info["filename"]
            platt_path = target_dir / platt_info["filename"]

            if not xgb_path.exists() or not platt_path.exists():
                raise FileNotFoundError("Missing XGBoost or Platt calibrator artifact")

            if _sha256_file(xgb_path) != xgb_info["sha256"]:
                raise ValueError("XGBoost artifact SHA-256 verification failed")
            if _sha256_file(platt_path) != platt_info["sha256"]:
                raise ValueError("Platt calibrator artifact SHA-256 verification failed")

            xgb_model = joblib.load(xgb_path)
            platt_cal = joblib.load(platt_path)
            load_ms = round((time.perf_counter() - t0) * 1000.0, 2)

            cls._bundle = ShadowModelBundle(
                available=True,
                model_version=manifest["model_version"],
                feature_schema_version=manifest["feature_schema_version"],
                variant_name=manifest.get("variant_name", "B_no_recent_failure_rate_1h"),
                feature_columns=feature_cols,
                threshold=float(settings.shadow_threshold),
                calibration_method=manifest.get("calibration_method", "platt_scaling_validation_only"),
                xgb_model=xgb_model,
                platt_calibrator=platt_cal,
                load_time_ms=load_ms,
                load_error=None,
            )
            logger.info(
                "Loaded shadow model %s (%d features, thr=%.2f) in %.2f ms",
                cls._bundle.model_version,
                len(feature_cols),
                cls._bundle.threshold,
                load_ms,
            )
        except Exception as exc:
            load_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            cls._bundle = ShadowModelBundle(
                available=False,
                load_time_ms=load_ms,
                load_error=_sanitize_error(exc),
            )
            logger.warning("Shadow model unavailable (graceful degradation): %s", cls._bundle.load_error)

        return cls._bundle

    @classmethod
    def get_bundle(cls) -> ShadowModelBundle:
        return cls._bundle

    @classmethod
    def get_stats(cls) -> ShadowRuntimeStats:
        return cls._stats

    @classmethod
    def _predict_sync(cls, feature_row: dict[str, float | int]) -> tuple[float, float]:
        """Run CPU XGBoost + Platt calibration synchronously (invoked via to_thread)."""
        bundle = cls._bundle
        if not bundle.available or bundle.xgb_model is None or bundle.platt_calibrator is None:
            raise RuntimeError(bundle.load_error or "Shadow model not loaded")

        X_df = pd.DataFrame([{col: feature_row[col] for col in bundle.feature_columns}])
        raw_prob = float(bundle.xgb_model.predict_proba(X_df)[:, 1][0])
        cal_prob = float(
            bundle.platt_calibrator.predict_proba(np.array([[raw_prob]], dtype=np.float64))[:, 1][0]
        )
        raw_prob = max(0.0, min(1.0, raw_prob))
        cal_prob = max(0.0, min(1.0, cal_prob))
        return raw_prob, cal_prob

    @classmethod
    async def evaluate_checkpoint(
        cls,
        execution_id: uuid.UUID,
        checkpoint_policy: str,
        db: AsyncSession,
    ) -> ShadowPrediction | None:
        """Extract features, run shadow inference, and persist idempotently (read-only)."""
        if not settings.shadow_prediction_enabled:
            return None

        t_e2e_start = time.perf_counter()

        # Check idempotency early to avoid redundant feature extraction
        existing = (
            await db.execute(
                select(ShadowPrediction).where(
                    ShadowPrediction.execution_id == execution_id,
                    ShadowPrediction.checkpoint_policy == checkpoint_policy,
                )
            )
        ).scalar_one_or_none()
        if existing is not None:
            cls._stats.duplicate_event_count += 1
            return existing

        execution = await db.get(Execution, execution_id)
        if execution is None or execution.started_at is None:
            return None
        if execution.status in ("cancelled", "pending"):
            return None

        agent = await db.get(Agent, execution.agent_id)
        agent_rec = (
            AgentRecord(
                agent_id=str(agent.agent_id),
                type=agent.type,
                config=agent.config or {},
                created_at=agent.created_at,
            )
            if agent is not None
            else None
        )

        # Fetch steps, tool calls, and telemetry for this execution
        t_feat_start = time.perf_counter()
        step_rows = (
            await db.execute(
                select(ExecutionStep).where(ExecutionStep.execution_id == execution_id)
            )
        ).scalars().all()
        tc_rows = (
            await db.execute(select(ToolCall).where(ToolCall.execution_id == execution_id))
        ).scalars().all()
        ev_rows = (
            await db.execute(
                select(TelemetryEvent).where(TelemetryEvent.execution_id == execution_id)
            )
        ).scalars().all()

        lookback_start = execution.started_at - timedelta(days=30)
        prior_exec_rows = (
            await db.execute(
                select(Execution).where(
                    Execution.agent_id == execution.agent_id,
                    Execution.execution_id != execution_id,
                    Execution.completed_at.is_not(None),
                    Execution.completed_at < execution.started_at,
                    Execution.started_at >= lookback_start,
                )
            )
        ).scalars().all()
        prior_tc_rows = (
            await db.execute(
                select(ToolCall)
                .join(Execution, ToolCall.execution_id == Execution.execution_id)
                .where(
                    Execution.agent_id == execution.agent_id,
                    ToolCall.execution_id != execution_id,
                    ToolCall.called_at >= lookback_start,
                    ToolCall.called_at < execution.started_at,
                )
            )
        ).scalars().all()

        exec_rec = CheckpointExecutionRecord(
            execution_id=str(execution.execution_id),
            agent_id=str(execution.agent_id),
            task_id=execution.task_id,
            status=execution.status,
            started_at=execution.started_at,
            completed_at=execution.completed_at,
        )
        step_recs = [
            CheckpointStepRecord(
                step_id=str(s.step_id),
                execution_id=str(s.execution_id),
                step_number=s.step_number,
                step_type=s.step_type,
                latency_ms=s.latency_ms,
                started_at=s.started_at,
            )
            for s in step_rows
        ]
        tc_recs = [
            CheckpointToolCallRecord(
                execution_id=str(t.execution_id),
                agent_id=str(execution.agent_id),
                step_id=str(t.step_id) if t.step_id else None,
                tool_name=t.tool_name,
                latency_ms=t.latency_ms,
                success=t.success,
                error_message=t.error_message,
                called_at=t.called_at,
            )
            for t in tc_rows
        ]
        ev_recs = [
            CheckpointTelemetryRecord(
                execution_id=str(e.execution_id),
                agent_id=str(execution.agent_id),
                event_type=e.event_type,
                severity=e.severity,
                payload=e.payload or {},
                created_at=e.created_at,
                ingested_at=None,
            )
            for e in ev_rows
        ]
        prior_exec_recs = [
            CheckpointExecutionRecord(
                execution_id=str(p.execution_id),
                agent_id=str(p.agent_id),
                task_id=p.task_id,
                status=p.status,
                started_at=p.started_at,
                completed_at=p.completed_at,
            )
            for p in prior_exec_rows
        ]
        prior_tc_recs = [
            CheckpointToolCallRecord(
                execution_id=str(t.execution_id),
                agent_id=str(execution.agent_id),
                step_id=str(t.step_id) if t.step_id else None,
                tool_name=t.tool_name,
                latency_ms=t.latency_ms,
                success=t.success,
                error_message=t.error_message,
                called_at=t.called_at,
            )
            for t in prior_tc_rows
        ]

        # Compute point-in-time concurrency using step completion time if available
        extracted = extract_live_checkpoint_features(
            execution=exec_rec,
            agent=agent_rec,
            steps=step_recs,
            tool_calls=tc_recs,
            telemetry_events=ev_recs,
            prior_agent_executions=prior_exec_recs,
            prior_agent_tool_calls=prior_tc_recs,
            concurrent_executions_at_t=0,
            checkpoint_policy=checkpoint_policy,
        )
        if extracted is None:
            return None

        features_dict, cp_time, cp_step = extracted
        concurrent_count = (
            await db.execute(
                select(func.count(Execution.execution_id)).where(
                    Execution.execution_id != execution_id,
                    Execution.started_at <= cp_time,
                    (Execution.completed_at.is_(None)) | (Execution.completed_at > cp_time),
                )
            )
        ).scalar_one()
        features_dict["concurrent_executions_at_t"] = int(concurrent_count or 0)
        feat_ms = (time.perf_counter() - t_feat_start) * 1000.0

        bundle = cls._bundle
        raw_prob: float | None = None
        cal_prob: float | None = None
        alert_decision = False
        pred_status = "succeeded"
        err_msg: str | None = None
        inf_ms: float | None = None

        if not bundle.available:
            pred_status = "failed"
            err_msg = _sanitize_error(bundle.load_error or "Model unavailable")
        else:
            t_inf_start = time.perf_counter()
            try:
                raw_prob, cal_prob = await asyncio.wait_for(
                    asyncio.to_thread(cls._predict_sync, features_dict),
                    timeout=settings.shadow_inference_timeout_seconds,
                )
                alert_decision = cal_prob >= bundle.threshold
                inf_ms = round((time.perf_counter() - t_inf_start) * 1000.0, 3)
            except Exception as exc:
                pred_status = "failed"
                err_msg = _sanitize_error(exc)
                inf_ms = round((time.perf_counter() - t_inf_start) * 1000.0, 3)

        row_values = {
            "prediction_id": uuid.uuid4(),
            "execution_id": execution_id,
            "agent_id": execution.agent_id,
            "checkpoint_policy": checkpoint_policy,
            "checkpoint_timestamp": cp_time,
            "checkpoint_step": cp_step,
            "raw_probability": round(raw_prob, 6) if raw_prob is not None else None,
            "calibrated_probability": round(cal_prob, 6) if cal_prob is not None else None,
            "threshold": bundle.threshold,
            "alert_decision": alert_decision,
            "model_version": bundle.model_version,
            "feature_schema_version": bundle.feature_schema_version,
            "inference_duration_ms": inf_ms,
            "prediction_status": pred_status,
            "error_message": err_msg,
        }

        stmt = (
            pg_insert(ShadowPrediction)
            .values(row_values)
            .on_conflict_do_nothing(
                index_elements=["execution_id", "checkpoint_policy"]
            )
        )
        result = await db.execute(stmt)
        await db.commit()

        if int(result.rowcount or 0) == 0:
            cls._stats.duplicate_event_count += 1
        elif inf_ms is not None:
            e2e_ms = (time.perf_counter() - t_e2e_start) * 1000.0
            cls._stats.record_latencies(feat_ms, inf_ms, e2e_ms)

        saved = (
            await db.execute(
                select(ShadowPrediction).where(
                    ShadowPrediction.execution_id == execution_id,
                    ShadowPrediction.checkpoint_policy == checkpoint_policy,
                )
            )
        ).scalar_one_or_none()
        return saved

    @classmethod
    async def list_predictions(
        cls,
        db: AsyncSession,
        skip: int = 0,
        limit: int = 50,
        execution_id: uuid.UUID | None = None,
        agent_id: uuid.UUID | None = None,
        checkpoint_policy: str | None = None,
        alert_decision: bool | None = None,
        model_version: str | None = None,
        start_time: datetime | None = None,
        end_time: datetime | None = None,
    ) -> ShadowPredictionListResponse:
        """Query shadow predictions with pagination and filters."""
        filters = []
        if execution_id is not None:
            filters.append(ShadowPrediction.execution_id == execution_id)
        if agent_id is not None:
            filters.append(ShadowPrediction.agent_id == agent_id)
        if checkpoint_policy is not None:
            filters.append(ShadowPrediction.checkpoint_policy == checkpoint_policy)
        if alert_decision is not None:
            filters.append(ShadowPrediction.alert_decision == alert_decision)
        if model_version is not None:
            filters.append(ShadowPrediction.model_version == model_version)
        if start_time is not None:
            filters.append(ShadowPrediction.checkpoint_timestamp >= start_time)
        if end_time is not None:
            filters.append(ShadowPrediction.checkpoint_timestamp <= end_time)

        total_stmt = select(func.count(ShadowPrediction.prediction_id))
        items_stmt = select(ShadowPrediction).order_by(ShadowPrediction.created_at.desc())
        if filters:
            total_stmt = total_stmt.where(*filters)
            items_stmt = items_stmt.where(*filters)

        total = int((await db.execute(total_stmt)).scalar_one() or 0)
        rows = (await db.execute(items_stmt.offset(skip).limit(limit))).scalars().all()
        items = [ShadowPredictionResponse.model_validate(r) for r in rows]
        return ShadowPredictionListResponse(total=total, skip=skip, limit=limit, items=items)

    @classmethod
    async def get_prediction_by_id(
        cls,
        prediction_id: uuid.UUID,
        db: AsyncSession,
    ) -> ShadowPredictionResponse | None:
        row = await db.get(ShadowPrediction, prediction_id)
        return ShadowPredictionResponse.model_validate(row) if row is not None else None

    @classmethod
    async def get_predictions_for_execution(
        cls,
        execution_id: uuid.UUID,
        db: AsyncSession,
    ) -> list[ShadowPredictionResponse]:
        rows = (
            await db.execute(
                select(ShadowPrediction)
                .where(ShadowPrediction.execution_id == execution_id)
                .order_by(ShadowPrediction.checkpoint_step.asc())
            )
        ).scalars().all()
        return [ShadowPredictionResponse.model_validate(r) for r in rows]

    @classmethod
    async def get_health(
        cls,
        queue_depth: int = 0,
        pending_events: int = 0,
        worker_running: bool = False,
    ) -> ShadowPredictionHealthResponse:
        b = cls._bundle
        return ShadowPredictionHealthResponse(
            shadow_enabled=settings.shadow_prediction_enabled,
            model_available=b.available,
            model_version=b.model_version,
            feature_schema_version=b.feature_schema_version,
            variant_name=b.variant_name,
            feature_count=len(b.feature_columns),
            threshold=b.threshold,
            calibration_method=b.calibration_method,
            load_time_ms=b.load_time_ms,
            load_error=b.load_error,
            queue_depth=queue_depth,
            pending_events=pending_events,
            worker_running=worker_running,
        )

    @classmethod
    async def get_overview(
        cls,
        db: AsyncSession | None,
        queue_depth: int = 0,
        pending_events: int = 0,
    ) -> ShadowPredictionOverviewResponse:
        b = cls._bundle
        total = 0
        by_policy: dict[str, int] = {}
        alert_count = 0
        error_count = 0
        avg_lat: float | None = None
        p50_lat: float | None = None
        p95_lat: float | None = None

        if db is not None:
            total = int(
                (await db.execute(select(func.count(ShadowPrediction.prediction_id)))).scalar_one()
                or 0
            )
            policy_rows = (
                await db.execute(
                    select(
                        ShadowPrediction.checkpoint_policy,
                        func.count(ShadowPrediction.prediction_id),
                    ).group_by(ShadowPrediction.checkpoint_policy)
                )
            ).all()
            by_policy = {str(pol): int(cnt) for pol, cnt in policy_rows}
            alert_count = int(
                (
                    await db.execute(
                        select(func.count(ShadowPrediction.prediction_id)).where(
                            ShadowPrediction.alert_decision.is_(True)
                        )
                    )
                ).scalar_one()
                or 0
            )
            error_count = int(
                (
                    await db.execute(
                        select(func.count(ShadowPrediction.prediction_id)).where(
                            ShadowPrediction.prediction_status == "failed"
                        )
                    )
                ).scalar_one()
                or 0
            )
            lat_rows = (
                await db.execute(
                    select(ShadowPrediction.inference_duration_ms)
                    .where(ShadowPrediction.inference_duration_ms.is_not(None))
                    .order_by(ShadowPrediction.created_at.desc())
                    .limit(500)
                )
            ).scalars().all()
            if lat_rows:
                arr = np.asarray([float(x) for x in lat_rows], dtype=np.float64)
                avg_lat = round(float(np.mean(arr)), 3)
                p50_lat = round(float(np.percentile(arr, 50)), 3)
                p95_lat = round(float(np.percentile(arr, 95)), 3)

        return ShadowPredictionOverviewResponse(
            shadow_enabled=settings.shadow_prediction_enabled,
            model_available=b.available,
            model_version=b.model_version,
            feature_schema_version=b.feature_schema_version,
            threshold=b.threshold,
            total_predictions=total,
            predictions_by_policy=by_policy,
            alert_count=alert_count,
            error_count=error_count,
            duplicate_event_count=cls._stats.duplicate_event_count,
            avg_inference_latency_ms=avg_lat,
            p50_inference_latency_ms=p50_lat,
            p95_inference_latency_ms=p95_lat,
            queue_depth=queue_depth,
            pending_events=pending_events,
        )

