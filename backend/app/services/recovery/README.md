# Recovery Service

## Purpose
Orchestrates autonomous self-healing strategies, enforces circuit breakers, and verifies task objective fulfillment.

## Public Interface
- `RecoveryService.execute_recovery(execution_id: UUID, report_id: UUID) -> RecoveryActionResponse`
- `StrategyRegistry.get_strategy(strategy_type: str) -> BaseStrategy`

## Configuration Consumed
- `settings.database_url`

## Known Limitations
- High-risk recovery actions strictly require human approval (AGENTS.md Section 8.4).

