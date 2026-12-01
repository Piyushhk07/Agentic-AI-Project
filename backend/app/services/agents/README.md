# Agent Service Package

## Purpose
Manages registered agent metadata, provisions default simulator configurations, and coordinates synthetic execution trace simulation, step execution tracking, tool call logging, and trace persistence into PostgreSQL.

## Public Interface
- `AgentExecutionSimulator.simulate(scenario: SimulationScenarioType, ...) -> SimulatedExecution`
- `AgentService.get_or_create_simulator_agent(db: AsyncSession, agent_id: UUID | None) -> Agent`
- `AgentService.save_simulated_execution(sim_data: SimulatedExecution, db: AsyncSession) -> Execution`
- `AgentService.run_simulation(payload: SimulateExecutionRequest, db: AsyncSession | None, producer: StreamProducer | None) -> SimulateExecutionResponse`
- `AgentService.run_batch_simulation(payload: SimulateBatchRequest, db: AsyncSession | None, producer: StreamProducer | None) -> list[SimulateExecutionResponse]`
- `AgentService.get_execution(execution_id: UUID, db: AsyncSession, load_details: bool) -> Execution | None`
- `AgentService.get_execution_detail(execution_id: UUID, db: AsyncSession) -> ExecutionDetailResponse | None`
- `AgentService.get_execution_steps(execution_id: UUID, db: AsyncSession) -> list[ExecutionStep]`
- `AgentService.get_execution_tool_calls(execution_id: UUID, db: AsyncSession) -> list[ToolCall]`
- `AgentService.list_executions(db: AsyncSession, skip: int, limit: int) -> list[Execution]`

## Supported Simulation Scenarios
1. `success`: End-to-end plan, retrieve, tool_call, generate, finalize workflow with normal latencies.
2. `tool_timeout`: Database or external tool execution hangs beyond deadline (> 15,000ms), raising timeout error.
3. `api_failure`: External service returns HTTP 503 Service Unavailable.
4. `rate_limit`: Model provider throttles with HTTP 429 Too Many Requests.
5. `high_latency`: All steps complete successfully but suffer severe latency degradation (> 4,000ms).
6. `repeated_tool_failures`: Consecutive sandbox tool invocation failures across 3 retry attempts.
7. `partial_failure`: Execution succeeds through retrieval and generation but fails schema validation.

## Configuration Consumed
- `settings.database_url`
- `settings.redis_stream_key`

## Known Limitations
- MVP simulation uses log-normal distribution for latency and deterministic seed support; dynamic multi-agent branching will be expanded in Phase 2.

## Multi-Agent Workload Generator (Task 1.4.2.1)
- `workload_profiles.py`: Defines 5 agent archetypes (`react`, `langgraph`, `openai_functions`, `crewai`, `custom`), 7 tool profiles, and 5 temporal regime modifiers.
- `workload_scheduler.py`: Reproducible multi-day UTC scheduler with diurnal/weekly patterns, bursts, degradation, incidents, and recovery regimes using isolated `random.Random(seed)`.
- `multi_agent_simulator.py`: 15-scenario simulator compatible with `TelemetryGenerator` and `compute_logical_digest()`.
- `synthetic_run_manager.py`: Explicit `dataset_run_id` isolation via `Agent.config={"synthetic": True, "dataset_run_id": <run_id>}`, dedicated Redis stream (`{redis_stream_key}:synthetic:{run_id}`) and consumer group (`{redis_stream_group}:synthetic:{run_id}`), batched Redis Streams ingestion, and transactional run-scoped cleanup.
