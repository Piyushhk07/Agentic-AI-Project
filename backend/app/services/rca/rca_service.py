"""Evidence-Grounded Root Cause Analysis (RCA) Engine & Service (Task 1.5.1).

Three-layer read-only diagnostic pipeline:
- Layer 1: Deterministic rule-based analysis over collected evidence.
- Layer 2: Optional local Ollama LLM analysis (qwen2.5:1.5b-instruct-q4_K_M).
- Layer 3: Strict evidence validation rejecting any unsupported/fabricated claims.

Never invokes recovery actions, never modifies executions, and never uses future
information in predictive mode.
"""

from __future__ import annotations

import logging
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime

import numpy as np
from sqlalchemy import func, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.models.execution import Execution
from app.db.models.rca import RcaReport
from app.db.models.shadow_prediction import ShadowPrediction
from app.schemas.rca_schemas import (
    AnalysisMethodType,
    AnalysisType,
    RcaHypothesis,
    RcaListResponse,
    RcaOverviewResponse,
    RcaReportResponse,
    RcaStatusType,
    RcaStructuredPayload,
    SimilarCaseReference,
)
from app.services.rca.evidence_collector import EvidenceBundle, EvidenceCollector
from app.services.rca.llm_client import LlmRcaOutput, OllamaRcaClient

logger = logging.getLogger(__name__)


@dataclass
class RcaRuntimeStats:
    """Process-local counters and latency samples for RCA observability."""

    total_requests: int = 0
    rejected_hypotheses_count: int = 0
    analysis_latencies_ms: list[float] = field(default_factory=list)

    def record(self, total_ms: float, rejected: int) -> None:
        self.total_requests += 1
        self.rejected_hypotheses_count += rejected
        self.analysis_latencies_ms.append(total_ms)
        if len(self.analysis_latencies_ms) > 500:
            self.analysis_latencies_ms = self.analysis_latencies_ms[-250:]


class SimilarFailureRetriever:
    """Clean extension point for pgvector historical RCA similarity search.

    Deferred when sentence_transformers is not installed; never fabricates
    embeddings or treats historical similarity as proof of current causation.
    """

    @staticmethod
    def is_embedding_model_loaded() -> bool:
        return False

    @staticmethod
    async def retrieve_similar(
        db: AsyncSession,
        current_execution_id: uuid.UUID,
        query_embedding: list[float] | None = None,
        cutoff_at: datetime | None = None,
        limit: int = 3,
    ) -> list[SimilarCaseReference]:
        if query_embedding is None:
            return []
        stmt = select(RcaReport).where(
            RcaReport.execution_id != current_execution_id,
            RcaReport.root_cause_embedding.is_not(None),
        )
        if cutoff_at is not None:
            stmt = stmt.where(RcaReport.diagnosed_at < cutoff_at)
        stmt = stmt.order_by(
            RcaReport.root_cause_embedding.cosine_distance(query_embedding)
        ).limit(limit)
        rows = (await db.execute(stmt)).scalars().all()
        return [
            SimilarCaseReference(
                report_id=r.report_id,
                execution_id=r.execution_id,
                failure_type=r.failure_type,
                similarity_score=0.0,
                summary=r.root_cause[:180],
            )
            for r in rows
        ]


def _evidence_ids_matching(bundle: EvidenceBundle, *prefixes: str) -> list[str]:
    return [
        e.evidence_id
        for e in bundle.evidence_items
        if any(e.evidence_id.startswith(p) for p in prefixes)
    ]


class RcaAnalyzer:
    """Layer 1 deterministic rules and Layer 3 evidence grounding validator."""

    @staticmethod
    def run_deterministic(bundle: EvidenceBundle) -> tuple[str, str, str, list[RcaHypothesis]]:
        """Evaluate deterministic RCA rules on *bundle*.

        Returns ``(failure_type, failure_stage, severity, ranked_hypotheses)``.
        """
        err_blob = " ".join(bundle.observed_error_messages).lower()
        tool_ev_ids = _evidence_ids_matching(bundle, "ev_tool_", "ev_telem_", "ev_exec_error")
        step_ev_ids = _evidence_ids_matching(bundle, "ev_step_")
        pred_ev_ids = _evidence_ids_matching(bundle, "ev_shadow_pred")
        all_non_empty = tool_ev_ids or step_ev_ids or pred_ev_ids or ["ev_exec_start"]

        hypotheses: list[RcaHypothesis] = []
        is_recovered = bundle.execution_status_observed == "succeeded" and (
            bundle.tool_failure_count > 0
            or bundle.tool_retry_count > 0
            or bundle.error_event_count > 0
        )

        # Rule 1: Tool Timeout
        if bundle.tool_timeout_count > 0 or "timeout" in err_blob:
            hypotheses.append(
                RcaHypothesis(
                    category="tool_timeout",
                    description=(
                        f"Observed {bundle.tool_timeout_count} tool timeout(s) "
                        f"across tools {sorted(set(bundle.observed_failed_tools)) or ['unknown']}."
                    ),
                    supporting_evidence_ids=all_non_empty[:6],
                    contradicting_evidence_ids=[],
                    confidence=0.82 if bundle.analysis_type == "confirmed" else 0.68,
                    uncertainty_explanation=(
                        "Timeout observed in tool telemetry; downstream network vs upstream "
                        "service slowness cannot be separated without external trace spans."
                    ),
                    diagnostic_checks=[
                        "Inspect downstream tool endpoint latency percentiles.",
                        "Verify configured tool timeout budget vs observed p95 latency.",
                    ],
                )
            )

        # Rule 2: Rate Limiting
        if any(k in err_blob for k in ("rate limit", "rate_limit", "429", "too many requests")):
            hypotheses.append(
                RcaHypothesis(
                    category="rate_limit_exhaustion",
                    description="Observed HTTP 429 / rate-limit exhaustion signals in tool or execution errors.",
                    supporting_evidence_ids=all_non_empty[:6],
                    contradicting_evidence_ids=[],
                    confidence=0.84,
                    uncertainty_explanation="Quota exhaustion is evident; concurrent caller volume requires cluster-wide check.",
                    diagnostic_checks=["Check upstream API quota headers and concurrent execution count."],
                )
            )

        # Rule 3: Repeated Tool Failures / Retries
        if bundle.tool_failure_count >= 2 or bundle.tool_retry_count >= 2:
            hypotheses.append(
                RcaHypothesis(
                    category="repeated_tool_failures",
                    description=(
                        f"Observed {bundle.tool_failure_count} failed tool call(s) and "
                        f"{bundle.tool_retry_count} retry event(s)."
                    ),
                    supporting_evidence_ids=all_non_empty[:6],
                    contradicting_evidence_ids=[],
                    confidence=0.78 if not is_recovered else 0.65,
                    uncertainty_explanation="Repeated failures may reflect a persistent dependency fault or transient spike.",
                    diagnostic_checks=["Review retry backoff configuration and tool error payloads."],
                )
            )

        # Rule 4: Invalid Tool Response / Schema Parse
        if any(k in err_blob for k in ("invalid", "schema", "parse", "malformed", "json")):
            hypotheses.append(
                RcaHypothesis(
                    category="invalid_tool_response",
                    description="Observed malformed or schema-invalid tool response error.",
                    supporting_evidence_ids=all_non_empty[:6],
                    contradicting_evidence_ids=[],
                    confidence=0.76,
                    uncertainty_explanation="Response validation failed; upstream payload contract drift is possible.",
                    diagnostic_checks=["Compare tool output schema against expected parser contract."],
                )
            )

        # Rule 5: Dependency / Cascading Failure
        if any(k in err_blob for k in ("dependency", "cascading", "unavailable", "503", "502", "connection")):
            hypotheses.append(
                RcaHypothesis(
                    category="dependency_failure",
                    description="Observed downstream dependency unavailability or connection failure.",
                    supporting_evidence_ids=all_non_empty[:6],
                    contradicting_evidence_ids=[],
                    confidence=0.79,
                    uncertainty_explanation="External service failure observed; regional vs account-specific impact unconfirmed.",
                    diagnostic_checks=["Check downstream service health endpoints and DNS/TLS connectivity."],
                )
            )

        # Rule 6: API / HTTP Failure
        if any(k in err_blob for k in ("api", "http", "500", "504", "400", "401", "403")):
            hypotheses.append(
                RcaHypothesis(
                    category="api_failure",
                    description="Observed HTTP/API error status during tool or model invocation.",
                    supporting_evidence_ids=all_non_empty[:6],
                    contradicting_evidence_ids=[],
                    confidence=0.74,
                    uncertainty_explanation="HTTP error observed; requires status-code and endpoint audit.",
                    diagnostic_checks=["Inspect sanitized HTTP status code and request parameters."],
                )
            )

        # Rule 7: Agent Reasoning Loop
        if (
            any(k in err_blob for k in ("loop", "max_steps", "reasoning_loop"))
            or (bundle.step_count >= 8 and bundle.tool_failure_count == 0)
        ):
            hypotheses.append(
                RcaHypothesis(
                    category="infinite_loop",
                    description=(
                        f"Execution reached {bundle.step_count} steps with reasoning-loop indicators."
                    ),
                    supporting_evidence_ids=(step_ev_ids or all_non_empty)[:6],
                    contradicting_evidence_ids=[],
                    confidence=0.70,
                    uncertainty_explanation="High step count may reflect complex multi-hop reasoning or a non-converging loop.",
                    diagnostic_checks=["Inspect step transition sequence for repeated tool/plan states."],
                )
            )

        # Rule 8: Resource Pressure
        if bundle.tokens_consumed >= 4000 or any(
            k in err_blob for k in ("memory", "oom", "resource", "context_overflow", "token")
        ):
            hypotheses.append(
                RcaHypothesis(
                    category="resource_exhaustion",
                    description=(
                        f"Resource pressure indicators observed (tokens_consumed={bundle.tokens_consumed})."
                    ),
                    supporting_evidence_ids=all_non_empty[:6],
                    contradicting_evidence_ids=[],
                    confidence=0.72,
                    uncertainty_explanation="High token or memory usage observed; host-level CPU/RAM telemetry not included.",
                    diagnostic_checks=["Inspect context window utilization and host memory headroom."],
                )
            )

        # Rule 9: Partial Failure
        if "partial" in err_blob or (0 < bundle.tool_failure_count < bundle.tool_call_count):
            hypotheses.append(
                RcaHypothesis(
                    category="partial_failure",
                    description=(
                        f"Partial failure: {bundle.tool_failure_count} of {bundle.tool_call_count} "
                        "tool calls failed."
                    ),
                    supporting_evidence_ids=all_non_empty[:6],
                    contradicting_evidence_ids=[],
                    confidence=0.68,
                    uncertainty_explanation="Some tool calls succeeded while others failed.",
                    diagnostic_checks=["Compare failing tool names against succeeding steps."],
                )
            )

        # Rule 10: Excessive Step Latency
        if bundle.max_step_latency_ms >= 4000.0 and not hypotheses:
            hypotheses.append(
                RcaHypothesis(
                    category="excessive_step_latency",
                    description=f"Elevated step latency observed (max={bundle.max_step_latency_ms:.0f}ms).",
                    supporting_evidence_ids=(step_ev_ids or all_non_empty)[:6],
                    contradicting_evidence_ids=[],
                    confidence=0.58,
                    uncertainty_explanation="High latency without explicit error message may be transient congestion.",
                    diagnostic_checks=["Inspect step and tool latency breakdown."],
                )
            )

        # Rule 11: Recovered Execution After Transient Error
        if is_recovered:
            hypotheses.insert(
                0,
                RcaHypothesis(
                    category="transient_recovery",
                    description=(
                        f"Execution ultimately succeeded after experiencing {bundle.tool_failure_count} "
                        f"tool failure(s), {bundle.tool_retry_count} retry(s), and "
                        f"{bundle.error_event_count} error event(s)."
                    ),
                    supporting_evidence_ids=all_non_empty[:6],
                    contradicting_evidence_ids=[],
                    confidence=0.80,
                    uncertainty_explanation="Transient fault recovered within execution retries; underlying instability may recur.",
                    diagnostic_checks=["Monitor retry rate and downstream stability for this agent."],
                ),
            )

        # Rule 12: Predictive Provisional Risk (in-flight shadow alert)
        if bundle.analysis_type == "predictive" and not hypotheses:
            prob = (
                bundle.prediction_summary.get("calibrated_probability")
                if bundle.prediction_summary
                else None
            )
            hypotheses.append(
                RcaHypothesis(
                    category="predicted_risk",
                    description=(
                        f"Provisional in-flight risk signal (calibrated_probability={prob}): "
                        "execution has not terminated; elevated risk driven by observed checkpoint features."
                    ),
                    supporting_evidence_ids=(pred_ev_ids + all_non_empty)[:6],
                    contradicting_evidence_ids=[],
                    confidence=0.55,
                    uncertainty_explanation=(
                        "Provisional predictive assessment only — failure has NOT occurred. "
                        "Confirm or reject via subsequent step completions and final execution status."
                    ),
                    diagnostic_checks=[
                        "Observe next step latency and tool_call success rate.",
                        "Re-evaluate once execution reaches terminal status.",
                    ],
                )
            )

        # Fallback inconclusive
        if not hypotheses:
            hypotheses.append(
                RcaHypothesis(
                    category="unknown",
                    description="Insufficient failure-specific signals in collected evidence.",
                    supporting_evidence_ids=all_non_empty[:4],
                    contradicting_evidence_ids=[],
                    confidence=0.35,
                    uncertainty_explanation="No explicit error message, timeout, or retry signature found.",
                    diagnostic_checks=["Inspect raw application logs outside telemetry_events."],
                )
            )

        hypotheses.sort(key=lambda h: -h.confidence)
        primary = hypotheses[0]
        stage = (
            f"step_{bundle.failed_step_numbers[0]}"
            if bundle.failed_step_numbers
            else (f"step_{bundle.step_count}" if bundle.step_count > 0 else "initialization")
        )
        severity = (
            "high"
            if primary.confidence >= 0.78 and bundle.analysis_type == "confirmed"
            else ("medium" if primary.confidence >= 0.55 else "low")
        )
        return primary.category, stage, severity, hypotheses

    @staticmethod
    def validate_llm_output(
        llm_out: LlmRcaOutput,
        valid_evidence_ids: set[str],
    ) -> tuple[list[RcaHypothesis], int]:
        """Layer 3: reject any LLM hypothesis citing non-existent or empty evidence IDs."""
        rejected = 0
        accepted: list[RcaHypothesis] = []

        for hyp in [llm_out.primary_hypothesis, *llm_out.alternative_hypotheses]:
            sup = [eid for eid in hyp.supporting_evidence_ids if eid in valid_evidence_ids]
            con = [eid for eid in hyp.contradicting_evidence_ids if eid in valid_evidence_ids]
            fabricated = (set(hyp.supporting_evidence_ids) | set(hyp.contradicting_evidence_ids)) - valid_evidence_ids
            if not sup or fabricated:
                rejected += 1
                continue
            accepted.append(
                RcaHypothesis(
                    category=hyp.category,
                    description=hyp.description,
                    supporting_evidence_ids=sup,
                    contradicting_evidence_ids=con,
                    confidence=hyp.confidence,
                    uncertainty_explanation=hyp.uncertainty_explanation,
                    diagnostic_checks=hyp.diagnostic_checks,
                )
            )
        return accepted, rejected


class RcaService:
    """Orchestrates evidence collection, 3-layer RCA, and idempotent persistence."""

    _stats: RcaRuntimeStats = RcaRuntimeStats()

    @classmethod
    def get_stats(cls) -> RcaRuntimeStats:
        return cls._stats

    @classmethod
    async def analyze_execution(
        cls,
        execution_id: uuid.UUID,
        db: AsyncSession,
        analysis_type: AnalysisType = "confirmed",
        prediction_id: uuid.UUID | None = None,
        checkpoint_policy: str | None = None,
        cutoff_time: datetime | None = None,
    ) -> RcaReport | None:
        """Run full 3-layer RCA for *execution_id* and persist idempotently."""
        t0 = time.perf_counter()

        resolved_policy = checkpoint_policy
        if analysis_type == "predictive" and resolved_policy is None and prediction_id is not None:
            pred_row = await db.get(ShadowPrediction, prediction_id)
            if pred_row is not None:
                resolved_policy = pred_row.checkpoint_policy
        if analysis_type == "predictive" and resolved_policy is None:
            resolved_policy = "early_step_2"

        if analysis_type == "confirmed":
            existing_stmt = select(RcaReport).where(
                RcaReport.execution_id == execution_id,
                RcaReport.analysis_type == "confirmed",
            )
        else:
            existing_stmt = select(RcaReport).where(
                RcaReport.execution_id == execution_id,
                RcaReport.analysis_type == "predictive",
                RcaReport.checkpoint_policy == resolved_policy,
            )

        existing = (await db.execute(existing_stmt)).scalar_one_or_none()
        if existing is not None:
            return existing

        bundle = await EvidenceCollector.collect_evidence(
            execution_id=execution_id,
            db=db,
            analysis_type=analysis_type,
            cutoff_time=cutoff_time,
            prediction_id=prediction_id,
        )
        if bundle is None:
            return None

        failure_type, failure_stage, severity, det_hypotheses = RcaAnalyzer.run_deterministic(bundle)

        # Layer 2: Optional Ollama LLM analysis
        llm_out: LlmRcaOutput | None = None
        llm_ms: float | None = None
        rejected_count = 0
        analysis_method: AnalysisMethodType = "deterministic"
        llm_assisted = False
        llm_model: str | None = None
        final_hypotheses = det_hypotheses

        llm_out, llm_ms_val = await OllamaRcaClient.generate_grounded_rca(
            analysis_type=analysis_type,
            observed_status=bundle.execution_status_observed,
            evidence_items=bundle.evidence_items,
        )
        llm_ms = llm_ms_val

        if llm_out is not None:
            validated, rejected_count = RcaAnalyzer.validate_llm_output(
                llm_out, bundle.valid_evidence_ids
            )
            if validated:
                final_hypotheses = validated + [
                    h for h in det_hypotheses if h.category != validated[0].category
                ]
                analysis_method = "hybrid"
                llm_assisted = True
                llm_model = settings.ollama_rca_model

        similar_cases = await SimilarFailureRetriever.retrieve_similar(
            db=db,
            current_execution_id=execution_id,
            query_embedding=None,
            cutoff_at=bundle.cutoff_at,
        )

        primary = final_hypotheses[0]
        is_recovered = bundle.execution_status_observed == "succeeded" and (
            bundle.tool_failure_count > 0
            or bundle.tool_retry_count > 0
            or bundle.error_event_count > 0
        )

        rca_status: RcaStatusType = (
            "provisional"
            if analysis_type == "predictive"
            else ("inconclusive" if primary.category == "unknown" else "completed")
        )

        total_ms = round((time.perf_counter() - t0) * 1000.0, 3)
        payload = RcaStructuredPayload(
            primary_hypothesis=primary,
            alternative_hypotheses=final_hypotheses[1:4],
            supporting_evidence_ids=primary.supporting_evidence_ids,
            contradicting_evidence_ids=primary.contradicting_evidence_ids,
            timeline=bundle.timeline[:50],
            missing_evidence=bundle.missing_evidence + (llm_out.missing_evidence if llm_out else []),
            recommended_checks=primary.diagnostic_checks
            + (llm_out.recommended_checks if llm_out else []),
            similar_cases=similar_cases,
            rejected_hypotheses_count=rejected_count,
            recovered_after_transient_error=is_recovered,
            evidence_collection_ms=bundle.collection_duration_ms,
            llm_inference_ms=llm_ms,
            total_duration_ms=total_ms,
        )

        row_values = {
            "report_id": uuid.uuid4(),
            "execution_id": execution_id,
            "agent_id": bundle.agent_id,
            "prediction_id": prediction_id,
            "checkpoint_policy": resolved_policy if analysis_type == "predictive" else None,
            "analysis_type": analysis_type,
            "rca_status": rca_status,
            "failure_stage": failure_stage,
            "failure_type": failure_type,
            "severity": severity,
            "root_cause": primary.description,
            "evidence": [e.model_dump(mode="json") for e in bundle.evidence_items],
            "report_payload": payload.model_dump(mode="json"),
            "confidence": round(primary.confidence, 4),
            "analysis_method": analysis_method,
            "llm_model": llm_model,
            "evidence_cutoff_at": bundle.cutoff_at,
            "llm_assisted": llm_assisted,
        }

        if analysis_type == "confirmed":
            stmt = (
                pg_insert(RcaReport)
                .values(row_values)
                .on_conflict_do_nothing(
                    index_elements=["execution_id"],
                    index_where=text("analysis_type = 'confirmed'"),
                )
            )
        else:
            stmt = (
                pg_insert(RcaReport)
                .values(row_values)
                .on_conflict_do_nothing(
                    index_elements=["execution_id", "checkpoint_policy"],
                    index_where=text("analysis_type = 'predictive'"),
                )
            )
        insert_result = await db.execute(stmt)
        await db.commit()

        saved = (await db.execute(existing_stmt)).scalar_one_or_none()

        # Supersede prior provisional predictive reports (preserving their history & cutoff)
        if saved is not None and int(insert_result.rowcount or 0) > 0:
            await db.execute(
                update(RcaReport)
                .where(
                    RcaReport.execution_id == execution_id,
                    RcaReport.report_id != saved.report_id,
                    RcaReport.analysis_type == "predictive",
                    RcaReport.rca_status == "provisional",
                )
                .values(
                    rca_status="superseded",
                    superseded_by_report_id=saved.report_id,
                )
            )
            await db.commit()
            await db.refresh(saved)

        cls._stats.record(total_ms=total_ms, rejected=rejected_count)
        return saved

    @classmethod
    async def list_reports(
        cls,
        db: AsyncSession,
        skip: int = 0,
        limit: int = 50,
        execution_id: uuid.UUID | None = None,
        analysis_type: str | None = None,
        rca_status: str | None = None,
        failure_type: str | None = None,
    ) -> RcaListResponse:
        filters = []
        if execution_id is not None:
            filters.append(RcaReport.execution_id == execution_id)
        if analysis_type is not None:
            filters.append(RcaReport.analysis_type == analysis_type)
        if rca_status is not None:
            filters.append(RcaReport.rca_status == rca_status)
        if failure_type is not None:
            filters.append(RcaReport.failure_type == failure_type)

        total_stmt = select(func.count(RcaReport.report_id))
        items_stmt = select(RcaReport).order_by(RcaReport.diagnosed_at.desc())
        if filters:
            total_stmt = total_stmt.where(*filters)
            items_stmt = items_stmt.where(*filters)

        total = int((await db.execute(total_stmt)).scalar_one() or 0)
        rows = (await db.execute(items_stmt.offset(skip).limit(limit))).scalars().all()
        return RcaListResponse(
            total=total,
            skip=skip,
            limit=limit,
            items=[RcaReportResponse.model_validate(r) for r in rows],
        )

    @classmethod
    async def get_report_by_id(
        cls,
        report_id: uuid.UUID,
        db: AsyncSession,
    ) -> RcaReportResponse | None:
        row = await db.get(RcaReport, report_id)
        return RcaReportResponse.model_validate(row) if row is not None else None

    @classmethod
    async def get_reports_for_execution(
        cls,
        execution_id: uuid.UUID,
        db: AsyncSession,
    ) -> list[RcaReportResponse]:
        rows = (
            await db.execute(
                select(RcaReport)
                .where(RcaReport.execution_id == execution_id)
                .order_by(RcaReport.diagnosed_at.desc())
            )
        ).scalars().all()
        return [RcaReportResponse.model_validate(r) for r in rows]

    @classmethod
    async def check_confirmed_eligibility(
        cls, execution_id: uuid.UUID, db: AsyncSession
    ) -> Execution | None:
        ex = await db.get(Execution, execution_id)
        if ex is None or ex.status not in ("failed", "timeout", "succeeded"):
            return None
        return ex

    @classmethod
    async def check_predictive_eligibility(
        cls, prediction_id: uuid.UUID, db: AsyncSession
    ) -> ShadowPrediction | None:
        pred = await db.get(ShadowPrediction, prediction_id)
        if pred is None:
            return None
        if not pred.alert_decision and (
            pred.calibrated_probability is None
            or pred.calibrated_probability < settings.rca_predictive_alert_threshold
        ):
            return None
        return pred

    @classmethod
    async def get_overview(
        cls,
        db: AsyncSession | None,
        ollama_available: bool = False,
        queue_depth: int = 0,
        pending_events: int = 0,
    ) -> RcaOverviewResponse:
        total = confirmed = predictive = completed = provisional = failed = det = llm_cnt = 0
        if db is not None:
            total = int(
                (await db.execute(select(func.count(RcaReport.report_id)))).scalar_one() or 0
            )
            confirmed = int(
                (
                    await db.execute(
                        select(func.count(RcaReport.report_id)).where(
                            RcaReport.analysis_type == "confirmed"
                        )
                    )
                ).scalar_one()
                or 0
            )
            predictive = int(
                (
                    await db.execute(
                        select(func.count(RcaReport.report_id)).where(
                            RcaReport.analysis_type == "predictive"
                        )
                    )
                ).scalar_one()
                or 0
            )
            completed = int(
                (
                    await db.execute(
                        select(func.count(RcaReport.report_id)).where(
                            RcaReport.rca_status == "completed"
                        )
                    )
                ).scalar_one()
                or 0
            )
            provisional = int(
                (
                    await db.execute(
                        select(func.count(RcaReport.report_id)).where(
                            RcaReport.rca_status == "provisional"
                        )
                    )
                ).scalar_one()
                or 0
            )
            failed = int(
                (
                    await db.execute(
                        select(func.count(RcaReport.report_id)).where(
                            RcaReport.rca_status == "failed"
                        )
                    )
                ).scalar_one()
                or 0
            )
            llm_cnt = int(
                (
                    await db.execute(
                        select(func.count(RcaReport.report_id)).where(
                            RcaReport.llm_assisted.is_(True)
                        )
                    )
                ).scalar_one()
                or 0
            )
            det = max(0, total - llm_cnt)

        lats = cls._stats.analysis_latencies_ms
        avg_ms = round(float(np.mean(lats)), 3) if lats else None
        p95_ms = round(float(np.percentile(lats, 95)), 3) if lats else None

        return RcaOverviewResponse(
            total_requests=max(total, cls._stats.total_requests),
            confirmed_count=confirmed,
            predictive_count=predictive,
            completed_count=completed,
            provisional_count=provisional,
            failed_count=failed,
            deterministic_count=det,
            llm_assisted_count=llm_cnt,
            rejected_hypotheses_count=cls._stats.rejected_hypotheses_count,
            avg_analysis_latency_ms=avg_ms,
            p95_analysis_latency_ms=p95_ms,
            ollama_available=ollama_available,
            queue_depth=queue_depth,
            pending_events=pending_events,
        )
