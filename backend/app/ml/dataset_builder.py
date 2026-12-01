"""ML Dataset Builder and Reproducible Exporter.

Separates PostgreSQL data retrieval from point-in-time feature engineering,
validation, temporal splitting, and lightweight CSV + JSON manifest export.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.agent import Agent
from app.db.models.execution import Execution, ToolCall
from app.db.models.telemetry import TelemetryEvent
from app.ml.dataset_contract import (
    DATASET_VERSION,
    FEATURE_SCHEMA_VERSION,
    FEATURE_SPECS,
    TARGET_COLUMN,
)
from app.ml.dataset_splitter import TemporalDatasetSplitter, TemporalSplitResult
from app.ml.dataset_validator import DatasetQualityReport, DatasetValidator
from app.ml.feature_pipeline import (
    AgentRecord,
    ExecutionRecord,
    PointInTimeFeatureBuilder,
    TelemetryEventRecord,
    ToolCallRecord,
)


@dataclass(frozen=True)
class DatasetBuildResult:
    """Result returned by DatasetBuilder.build_and_export()."""

    output_dir: Path
    quality_report: DatasetQualityReport
    split_result: TemporalSplitResult
    manifest: dict[str, Any]


class DatasetBuilder:
    """Orchestrates PostgreSQL loading, feature engineering, validation, and export."""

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
        list[ExecutionRecord],
        list[ToolCallRecord],
        list[TelemetryEventRecord],
    ]:
        """Fetch bounded execution, agent, tool-call, and telemetry records from PostgreSQL.

        Args:
            db: Async database session.
            start_time: Optional inclusive UTC lower bound for target executions.
            end_time: Optional inclusive UTC upper bound for target executions.
            lookback_days: Historical lookback window before start_time for history.
            max_executions: Safety cap to bound memory usage on 8 GB RAM hardware.
            dataset_run_id: Optional explicit synthetic run identifier to isolate
                records via authoritative Agent.config provenance metadata.

        Returns:
            Tuple of normalized (agents, executions, tool_calls, telemetry_events).
        """
        clean_run_id: str | None = None
        if dataset_run_id is not None:
            clean_run_id = dataset_run_id.strip()
            if not clean_run_id:
                raise ValueError("dataset_run_id must be a non-empty string when provided")

        history_start = (
            start_time - timedelta(days=lookback_days) if start_time is not None else None
        )

        # 1. Load agents (scoped to explicit synthetic run if dataset_run_id is set)
        agent_stmt = select(Agent)
        if clean_run_id is not None:
            agent_stmt = agent_stmt.where(
                Agent.config["synthetic"].astext == "true",
                Agent.config["dataset_run_id"].astext == clean_run_id,
            )
        agent_rows = (await db.execute(agent_stmt)).scalars().all()
        if clean_run_id is not None and not agent_rows:
            return [], [], [], []

        agents = [
            AgentRecord(
                agent_id=str(a.agent_id),
                type=a.type,
                config=a.config or {},
                created_at=a.created_at,
            )
            for a in agent_rows
        ]

        # 2. Load executions within [history_start, end_time] (detect truncation)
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
                f"Execution count exceeds max_executions={max_executions}; "
                "narrow start_time/end_time or increase max_executions to avoid silent truncation."
            )
        executions = [
            ExecutionRecord(
                execution_id=str(e.execution_id),
                agent_id=str(e.agent_id),
                task_id=e.task_id,
                status=e.status,
                started_at=e.started_at,
                completed_at=e.completed_at,
            )
            for e in exec_rows
        ]
        exec_agent_map = {str(e.execution_id): str(e.agent_id) for e in exec_rows}
        exec_uuids = [e.execution_id for e in exec_rows]

        if not exec_uuids:
            return agents, executions, [], []

        # 3 & 4. Load tool calls and telemetry events in chunks to stay below
        # PostgreSQL/asyncpg's 32,767 bind-parameter limit.
        chunk_size = 10_000
        tool_calls: list[ToolCallRecord] = []
        telemetry_events: list[TelemetryEventRecord] = []

        for idx in range(0, len(exec_uuids), chunk_size):
            uuid_chunk = exec_uuids[idx : idx + chunk_size]

            tc_stmt = select(
                ToolCall.execution_id,
                ToolCall.tool_name,
                ToolCall.latency_ms,
                ToolCall.success,
                ToolCall.error_message,
                ToolCall.called_at,
            ).where(ToolCall.execution_id.in_(uuid_chunk))
            if history_start is not None:
                tc_stmt = tc_stmt.where(ToolCall.called_at >= history_start)
            if end_time is not None:
                tc_stmt = tc_stmt.where(ToolCall.called_at <= end_time)

            for row in (await db.execute(tc_stmt)).all():
                tool_calls.append(
                    ToolCallRecord(
                        execution_id=str(row.execution_id),
                        agent_id=exec_agent_map.get(str(row.execution_id), ""),
                        tool_name=row.tool_name,
                        latency_ms=row.latency_ms,
                        success=bool(row.success),
                        error_message=row.error_message,
                        called_at=row.called_at,
                    )
                )

            ev_stmt = select(
                TelemetryEvent.execution_id,
                TelemetryEvent.event_type,
                TelemetryEvent.severity,
                TelemetryEvent.payload,
                TelemetryEvent.created_at,
            ).where(TelemetryEvent.execution_id.in_(uuid_chunk))
            if history_start is not None:
                ev_stmt = ev_stmt.where(TelemetryEvent.created_at >= history_start)
            if end_time is not None:
                ev_stmt = ev_stmt.where(TelemetryEvent.created_at <= end_time)

            for row in (await db.execute(ev_stmt)).all():
                telemetry_events.append(
                    TelemetryEventRecord(
                        execution_id=str(row.execution_id),
                        agent_id=exec_agent_map.get(str(row.execution_id), ""),
                        event_type=row.event_type,
                        severity=row.severity,
                        payload=row.payload or {},
                        created_at=row.created_at,
                    )
                )

        return agents, executions, tool_calls, telemetry_events

    @staticmethod
    def build_and_export(
        agents: list[AgentRecord],
        executions: list[ExecutionRecord],
        tool_calls: list[ToolCallRecord],
        telemetry_events: list[TelemetryEventRecord],
        output_dir: Path,
        lookback_days: int = 30,
        start_time: datetime | None = None,
        end_time: datetime | None = None,
        seed: int | None = 42,
        dataset_version: str = DATASET_VERSION,
        train_ratio: float = 0.70,
        val_ratio: float = 0.15,
        test_ratio: float = 0.15,
        dataset_run_id: str | None = None,
    ) -> DatasetBuildResult:
        """Run feature engineering, validation, temporal splitting, and CSV/JSON export.

        Args:
            agents: Normalized agent records.
            executions: Normalized execution records.
            tool_calls: Normalized tool call records.
            telemetry_events: Normalized telemetry event records.
            output_dir: Target directory for dataset CSVs and metadata JSONs.
            lookback_days: Historical lookback window in days.
            start_time: Optional inclusive UTC lower bound for target rows.
            end_time: Optional inclusive UTC upper bound for target rows.
            seed: Random seed recorded in manifest for reproducibility.
            dataset_version: Semantic dataset version string.
            train_ratio: Chronological training split fraction.
            val_ratio: Chronological validation split fraction.
            test_ratio: Chronological test split fraction.
            dataset_run_id: Optional explicit synthetic run identifier for provenance
                filtering and manifest recording.

        Returns:
            DatasetBuildResult containing output paths, quality report, and splits.
        """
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
            allowed_agent_ids = {a.agent_id for a in filtered_agents}
            filtered_executions = [e for e in executions if e.agent_id in allowed_agent_ids]
            allowed_exec_ids = {e.execution_id for e in filtered_executions}
            filtered_tools = [t for t in tool_calls if t.execution_id in allowed_exec_ids]
            filtered_events = [ev for ev in telemetry_events if ev.execution_id in allowed_exec_ids]
        else:
            filtered_agents = agents
            filtered_executions = executions
            filtered_tools = tool_calls
            filtered_events = telemetry_events

        builder = PointInTimeFeatureBuilder(lookback_days=lookback_days)
        df, excluded = builder.build_dataset(
            agents=filtered_agents,
            executions=filtered_executions,
            tool_calls=filtered_tools,
            telemetry_events=filtered_events,
        )

        # Optional post-history target window filter (history prior to start_time
        # was loaded so early rows in [start_time, end_time] still have lookback context)
        if start_time is not None and len(df) > 0:
            start_utc = start_time if start_time.tzinfo else start_time.replace(tzinfo=UTC)
            pred_ts = df["prediction_time"].astype(str)
            import pandas as pd

            mask = pd.to_datetime(pred_ts, utc=True) >= start_utc
            df = df.loc[mask].reset_index(drop=True)

        quality_report = DatasetValidator.validate(df, excluded=excluded)
        split_result = TemporalDatasetSplitter.split(
            df,
            train_ratio=train_ratio,
            val_ratio=val_ratio,
            test_ratio=test_ratio,
        )

        output_dir.mkdir(parents=True, exist_ok=True)
        full_csv = output_dir / "dataset.csv"
        train_csv = output_dir / "train.csv"
        val_csv = output_dir / "val.csv"
        test_csv = output_dir / "test.csv"

        df.to_csv(full_csv, index=False)
        split_result.train.to_csv(train_csv, index=False)
        split_result.val.to_csv(val_csv, index=False)
        split_result.test.to_csv(test_csv, index=False)

        dataset_sha256 = hashlib.sha256(full_csv.read_bytes()).hexdigest()

        manifest: dict[str, Any] = {
            "dataset_version": dataset_version,
            "feature_schema_version": FEATURE_SCHEMA_VERSION,
            "generated_at_utc": datetime.now(UTC).isoformat(),
            "seed": seed,
            "lookback_days": lookback_days,
            "source_time_range": {
                "start_time": start_time.isoformat() if start_time else None,
                "end_time": end_time.isoformat() if end_time else None,
            },
            "prediction_time_definition": "execution.started_at (UTC)",
            "target_definition": {
                "column": TARGET_COLUMN,
                "positive_class_1": ["failed", "timeout"],
                "negative_class_0": ["succeeded"],
                "excluded_statuses": ["cancelled", "pending", "running"],
            },
            "dataset_sha256": dataset_sha256,
            "row_count": len(df),
            "provenance": {
                "dataset_run_id": clean_run_id,
                "filtering_mode": "explicit_synthetic_run" if clean_run_id else "unfiltered",
                "agents_loaded": len(filtered_agents),
                "total_run_executions_loaded": len(filtered_executions),
                "eligible_supervised_executions": len(df),
                "excluded_executions": len(excluded),
            },
            "splits": split_result.split_summary,
            "purged_split_records": [asdict(r) for r in split_result.purged_records],
            "purged_split_summary": split_result.purged_summary,
            "split_warnings": split_result.warnings,
            "features": [asdict(spec) for spec in FEATURE_SPECS],
        }

        (output_dir / "manifest.json").write_text(
            json.dumps(manifest, indent=2), encoding="utf-8"
        )
        (output_dir / "quality_report.json").write_text(
            json.dumps(DatasetValidator.report_to_dict(quality_report), indent=2),
            encoding="utf-8",
        )

        return DatasetBuildResult(
            output_dir=output_dir,
            quality_report=quality_report,
            split_result=split_result,
            manifest=manifest,
        )

