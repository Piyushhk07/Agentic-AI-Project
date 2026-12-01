"""Unit tests for sandboxed simulator recovery adapters, verification, and rollback."""

from __future__ import annotations

import uuid

import pytest

from app.services.recovery.execution_adapters import (
    RecoveryAdapterRegistry,
    RecoveryVerificationService,
    SimulatorSandboxState,
)
from app.services.recovery.strategy_catalogue import FallbackRegistry


@pytest.mark.asyncio
async def test_registered_adapters_and_unsupported_strategies() -> None:
    registered = RecoveryAdapterRegistry.registered_strategies()
    assert set(registered) == {
        "apply_cooldown_and_reduce_rate",
        "manual_investigation",
        "retry_bounded_backoff",
        "retry_exponential_backoff",
        "suspend_tool_and_inspect",
        "switch_alternative_tool",
    }
    assert RecoveryAdapterRegistry.get("halt_and_enforce_step_limit") is None
    assert RecoveryAdapterRegistry.get("reduce_concurrency_and_pause_noncritical") is None


@pytest.mark.asyncio
async def test_bounded_retry_verification_and_non_reversible_rollback() -> None:
    sandbox = SimulatorSandboxState()
    eid = uuid.uuid4()
    reg = FallbackRegistry()
    adapter = RecoveryAdapterRegistry.get("retry_bounded_backoff")
    assert adapter is not None

    ok_res = await adapter.execute(eid, sandbox, {}, reg)
    assert ok_res.status == "succeeded"
    ver_ok = RecoveryVerificationService.verify("retry_bounded_backoff", eid, sandbox, ok_res, {})
    assert ver_ok.verification_status == "verified_success"

    fail_res = await adapter.execute(eid, sandbox, {"simulate_retry_failure": True}, reg)
    assert fail_res.status == "failed"
    ver_fail = RecoveryVerificationService.verify("retry_bounded_backoff", eid, sandbox, fail_res, {})
    assert ver_fail.verification_status == "verified_failure"

    ver_inc = RecoveryVerificationService.verify(
        "retry_bounded_backoff", eid, sandbox, ok_res, {"simulate_verification_inconclusive": True}
    )
    assert ver_inc.verification_status == "inconclusive"

    rb = await adapter.rollback(eid, sandbox, ok_res.prior_state)
    assert rb.rollback_status == "unsupported"


@pytest.mark.asyncio
async def test_reversible_adapters_cooldown_fallback_and_suspension() -> None:
    sandbox = SimulatorSandboxState()
    eid = uuid.uuid4()
    reg = FallbackRegistry(alternative_tools={"search_web": "search_web_v2"})

    # 1. Cooldown
    cd = RecoveryAdapterRegistry.get("apply_cooldown_and_reduce_rate")
    assert cd is not None
    cd_res = await cd.execute(eid, sandbox, {"cooldown_seconds": 15}, reg)
    assert RecoveryVerificationService.verify(cd.strategy_id, eid, sandbox, cd_res, {}).verification_status == "verified_success"
    cd_rb = await cd.rollback(eid, sandbox, cd_res.prior_state)
    assert cd_rb.rollback_status == "rolled_back"
    assert cd_rb.verified is True

    # 2. Fallback tool (fails precondition if missing, succeeds if registered)
    fb = RecoveryAdapterRegistry.get("switch_alternative_tool")
    assert fb is not None
    pre_bad, _ = fb.check_preconditions(eid, {"affected_tool": "unknown_tool"}, reg)
    assert pre_bad is False
    pre_ok, _ = fb.check_preconditions(eid, {"affected_tool": "search_web"}, reg)
    assert pre_ok is True
    fb_res = await fb.execute(eid, sandbox, {"affected_tool": "search_web"}, reg)
    assert RecoveryVerificationService.verify(fb.strategy_id, eid, sandbox, fb_res, {"affected_tool": "search_web"}).verification_status == "verified_success"
    fb_rb = await fb.rollback(eid, sandbox, fb_res.prior_state)
    assert fb_rb.rollback_status == "rolled_back"

    # 3. Tool suspension
    susp = RecoveryAdapterRegistry.get("suspend_tool_and_inspect")
    assert susp is not None
    susp_res = await susp.execute(eid, sandbox, {"affected_tool": "http_api"}, reg)
    assert RecoveryVerificationService.verify(susp.strategy_id, eid, sandbox, susp_res, {"affected_tool": "http_api"}).verification_status == "verified_success"
    susp_rb = await susp.rollback(eid, sandbox, susp_res.prior_state)
    assert susp_rb.rollback_status == "rolled_back"


@pytest.mark.asyncio
async def test_manual_investigation_adapter_records_without_remediation() -> None:
    sandbox = SimulatorSandboxState()
    eid = uuid.uuid4()
    man = RecoveryAdapterRegistry.get("manual_investigation")
    assert man is not None
    res = await man.execute(eid, sandbox, {"proposal_id": str(uuid.uuid4())}, FallbackRegistry())
    assert res.status == "requires_manual_intervention"
    ver = RecoveryVerificationService.verify(man.strategy_id, eid, sandbox, res, {})
    assert ver.verification_status == "not_applicable"

