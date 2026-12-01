"""Checkpoint Dataset Builder and Reproducible Exporter.

Loads execution, step, tool-call, and telemetry records from PostgreSQL
with explicit synthetic run provenance filtering, extracts point-in-time
checkpoints, validates, splits via ExecutionGroupedPurgedSplitter, and exports
CSV + manifest.json + quality_report.json.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pandas as pd
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.agent import Agent
from app.db.models.execution import Execution, ExecutionStep, ToolCall
from app.db.models.telemetry import TelemetryEvent
from app.ml.checkpoints.checkpoint_contract import (
    CHECKPOINT_DATASET_VERSION,
    CHECKPOINT_FEATURE_SCHEMA_VERSION,
    CHECKPOINT_FEATURE_SPECS,
    CHECKPOINT_POLICIES,
    MIN_HORIZON_MS,
    TARGET_COLUMN,
)
from app.ml.checkpoints.checkpoint_feature_builder import (
    CheckpointExecutionRecord,
    CheckpointFeatureBuilder,
    CheckpointStepRecord,
    CheckpointTelemetryRecord,
    CheckpointToolCallRecord,
)
from app.ml.checkpoints.checkpoint_splitter import (
    CheckpointSplitResult,
    ExecutionGroupedPurgedSplitter,
)
from app.ml.checkpoints.checkpoint_validator import (
    CheckpointDatasetValidator,
    CheckpointQualityReport,
)
from app.ml.feature_pipeline import AgentRecord


@dataclass(frozen=True)
class CheckpointDatasetBuildResult:
    """Result returned by CheckpointDatasetBuilder.build_and_export()."""

    output_dir: Path
    quality_report: CheckpointQualityReport
    split_result: CheckpointSplitResult
    manifest: dict[str, Any]


class CheckpointDatasetBuilder:
    """Orchestrates PostgreSQL loading, checkpoint extraction, validation, and export."""

    @staticmethod
    async def load_records_from_db(
        db: AsyncSession,
        start_time: datetime | None = None,
        end_time: datetime | None = None,
        lookback_days: int = 30,
        max_executions: int = 50_000,
        dataset_run_id: str | None = None,
    ) -> tuple[
        list[AgentRecord],
        list[CheckpointExecutionRecord],
        list[CheckpointStepRecord],
        list[CheckpointToolCallRecord],
        list[CheckpointTelemetryRecord],
    ]:
        """Fetch bounded agent, execution, step, tool-call, and telemetry records."""
        clean_run_id: str | None = None
        if dataset_run_id is not None:
            clean_run_id = dataset_run_id.strip()
            if not clean_run_id:
                raise ValueError("dataset_run_id must be a non-empty string when provided")

        history_start = (
            start_time - timedelta(days=lookback_days) if start_time is not None else None
        )

        agent_stmt = select(Agent)
        if clean_run_id is not None:
            agent_stmt = agent_stmt.where(
                Agent.config["synthetic"].astext == "true",
                Agent.config["dataset_run_id"].astext == clean_run_id,
            )
        agent_rows = (await db.execute(agent_stmt)).scalars().all()
        if clean_run_id is not None and not agent_rows:
            return [], [], [], [], []

        agents = [
            AgentRecord(
                agent_id=str(a.agent_id),
                type=a.type,
                config=a.config or {},
                created_at=a.created_at,
            )
            for a in agent_rows
        ]

        exec_stmt = select(Execution).order_by(Execution.started_at.asc()).limit(max_executions + 1)
        if clean_run_id is not None:
            exec_stmt = exec_stmt.where(Execution.agent_id.in_([a.agent_id for a in agent_rows]))
        if history_start is not None:
            exec_stmt = exec_stmt.where(Execution.started_at >= history_start)
        if end_time is not None:
            exec_stmt = exec_stmt.where(Execution.started_at <= end_time)

        exec_rows = (await db.execute(exec_stmt)).scalars().all()
        if len(exec_rows) > max_executions:
            raise ValueError(
                f"Execution count exceeds max_executions={max_executions}; narrow window."
            )

        executions = [
            CheckpointExecutionRecord(
                execution_id=str(e.execution_id),
                agent_id=str(e.agent_id),
                task_id=e.task_id,
                status=e.status,
                started_at=e.started_at,
                completed_at=e.completed_at,
                scenario=str((e.outcome or {}).get("scenario", "unknown")),
            )
            for e in exec_rows
        ]
        exec_agent_map = {str(e.execution_id): str(e.agent_id) for e in exec_rows}
        exec_uuids = [e.execution_id for e in exec_rows]
        if not exec_uuids:
            return agents, executions, [], [], []

        # Chunked loading (< 32,767 asyncpg bind params, memory-bounded)
        chunk_size = 10_000
        steps: list[CheckpointStepRecord] = []
        tool_calls: list[CheckpointToolCallRecord] = []
        telemetry_events: list[CheckpointTelemetryRecord] = []

        for idx in range(0, len(exec_uuids), chunk_size):
            chunk = exec_uuids[idx : idx + chunk_size]

            st_stmt = select(
                ExecutionStep.step_id,
                ExecutionStep.execution_id,
                ExecutionStep.step_number,
                ExecutionStep.step_type,
                ExecutionStep.latency_ms,
                ExecutionStep.started_at,
            ).where(ExecutionStep.execution_id.in_(chunk))
            for r in (await db.execute(st_stmt)).all():
                steps.append(
                    CheckpointStepRecord(
                        step_id=str(r.step_id),
                        execution_id=str(r.execution_id),
                        step_number=int(r.step_number),
                        step_type=r.step_type,
                        latency_ms=r.latency_ms,
                        started_at=r.started_at,
                    )
                )

            tc_stmt = select(
                ToolCall.execution_id,
                ToolCall.step_id,
                ToolCall.tool_name,
                ToolCall.latency_ms,
                ToolCall.success,
                ToolCall.error_message,
                ToolCall.called_at,
            ).where(ToolCall.execution_id.in_(chunk))
            for r in (await db.execute(tc_stmt)).all():
                tool_calls.append(
                    CheckpointToolCallRecord(
                        execution_id=str(r.execution_id),
                        agent_id=exec_agent_map.get(str(r.execution_id), ""),
                        step_id=str(r.step_id) if r.step_id else None,
                        tool_name=r.tool_name,
                        latency_ms=r.latency_ms,
                        success=bool(r.success),
                        error_message=r.error_message,
                        called_at=r.called_at,
                    )
                )

            ev_stmt = select(
                TelemetryEvent.execution_id,
                TelemetryEvent.event_type,
                TelemetryEvent.severity,
                TelemetryEvent.payload,
                TelemetryEvent.created_at,
            ).where(TelemetryEvent.execution_id.in_(chunk))
            for r in (await db.execute(ev_stmt)).all():
                telemetry_events.append(
                    CheckpointTelemetryRecord(
                        execution_id=str(r.execution_id),
                        agent_id=exec_agent_map.get(str(r.execution_id), ""),
                        event_type=r.event_type,
                        severity=r.severity,
                        payload=r.payload or {},
                        created_at=r.created_at,
                        ingested_at=None,  # telemetry_events table has no ingested_at column
                    )
                )

        return agents, executions, steps, tool_calls, telemetry_events

    @staticmethod
    def build_and_export(
        agents: list[AgentRecord],
        executions: list[CheckpointExecutionRecord],
        steps: list[CheckpointStepRecord],
        tool_calls: list[CheckpointToolCallRecord],
        telemetry_events: list[CheckpointTelemetryRecord],
        output_dir: Path,
        lookback_days: int = 30,
        min_horizon_ms: int = MIN_HORIZON_MS,
        extraction_cutoff_time: datetime | None = None,
        start_time: datetime | None = None,
        end_time: datetime | None = None,
        seed: int | None = 42,
        dataset_version: str = CHECKPOINT_DATASET_VERSION,
        dataset_run_id: str | None = None,
        train_ratio: float = 0.70,
        val_ratio: float = 0.15,
        test_ratio: float = 0.15,
    ) -> CheckpointDatasetBuildResult:
        """Build checkpoint features, validate, split by execution, and export CSV/JSON."""
        clean_run_id: str | None = None
        if dataset_run_id is not None:
            clean_run_id = dataset_run_id.strip()
            if not clean_run_id:
                raise ValueError("dataset_run_id must be a non-empty string when provided")
            filtered_agents = [
                a
                for a in agents
                if a.config.get("synthetic") is True
                and a.config.get("dataset_run_id") == clean_run_id
            ]
            allowed_aids = {a.agent_id for a in filtered_agents}
            filtered_execs = [e for e in executions if e.agent_id in allowed_aids]
            allowed_eids = {e.execution_id for e in filtered_execs}
            filtered_steps = [s for s in steps if s.execution_id in allowed_eids]
            filtered_tools = [t for t in tool_calls if t.execution_id in allowed_eids]
            filtered_events = [ev for ev in telemetry_events if ev.execution_id in allowed_eids]
        else:
            filtered_agents = agents
            filtered_execs = executions
            filtered_steps = steps
            filtered_tools = tool_calls
            filtered_events = telemetry_events

        builder = CheckpointFeatureBuilder(
            lookback_days=lookback_days,
            min_horizon_ms=min_horizon_ms,
            extraction_cutoff_time=extraction_cutoff_time,
        )
        df, excluded, stats = builder.build_dataset(
            agents=filtered_agents,
            executions=filtered_execs,
            steps=filtered_steps,
            tool_calls=filtered_tools,
            telemetry_events=filtered_events,
        )

        if start_time is not None and len(df) > 0:
            start_utc = start_time if start_time.tzinfo else start_time.replace(tzinfo=UTC)
            mask = pd.to_datetime(df["execution_started_at"], utc=True) >= start_utc
            df = df.loc[mask].reset_index(drop=True)

        split_result = ExecutionGroupedPurgedSplitter.split(
            df,
            train_ratio=train_ratio,
            val_ratio=val_ratio,
            test_ratio=test_ratio,
        )
        quality_report = CheckpointDatasetValidator.validate(
            df=df,
            split_result=split_result,
            excluded=excluded,
            stats=stats,
        )

        output_dir.mkdir(parents=True, exist_ok=True)
        full_csv = output_dir / "dataset.csv"
        df.to_csv(full_csv, index=False)
        split_result.train.to_csv(output_dir / "train.csv", index=False)
        split_result.val.to_csv(output_dir / "val.csv", index=False)
        split_result.test.to_csv(output_dir / "test.csv", index=False)

        dataset_sha256 = hashlib.sha256(full_csv.read_bytes()).hexdigest()

        manifest: dict[str, Any] = {
            "dataset_version": dataset_version,
            "feature_schema_version": CHECKPOINT_FEATURE_SCHEMA_VERSION,
            "generated_at_utc": datetime.now(UTC).isoformat(),
            "seed": seed,
            "lookback_days": lookback_days,
            "min_horizon_ms": min_horizon_ms,
            "extraction_cutoff_time": (
                extraction_cutoff_time.isoformat() if extraction_cutoff_time else None
            ),
            "checkpoint_policies": list(CHECKPOINT_POLICIES),
            "source_time_range": {
                "start_time": start_time.isoformat() if start_time else None,
                "end_time": end_time.isoformat() if end_time else None,
            },
            "target_definition": {
                "column": TARGET_COLUMN,
                "positive_class_1": ["failed", "timeout"],
                "negative_class_0": ["succeeded"],
                "excluded_statuses": ["cancelled", "pending", "running"],
                "horizon_rule": f"completed_at > checkpoint_time + {min_horizon_ms}ms",
            },
            "dataset_sha256": dataset_sha256,
            "checkpoint_row_count": len(df),
            "provenance": {
                "dataset_run_id": clean_run_id,
                "filtering_mode": "explicit_synthetic_run" if clean_run_id else "unfiltered",
                **stats,
            },
            "splits": split_result.split_summary,
            "purged_executions": [asdict(p) for p in split_result.purged_executions],
            "purged_summary": split_result.purged_summary,
            "split_warnings": split_result.warnings,
            "features": [asdict(s) for s in CHECKPOINT_FEATURE_SPECS],
        }

        (output_dir / "manifest.json").write_text(
            json.dumps(manifest, indent=2), encoding="utf-8"
        )
        (output_dir / "quality_report.json").write_text(
            json.dumps(quality_report.model_dump(), indent=2), encoding="utf-8"
        )

        return CheckpointDatasetBuildResult(
            output_dir=output_dir,
            quality_report=quality_report,
            split_result=split_result,
            manifest=manifest,
        )

