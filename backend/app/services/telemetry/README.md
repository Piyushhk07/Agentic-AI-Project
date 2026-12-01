# Telemetry Service Package

## Purpose
Collects, serializes, buffers, and persists structured execution telemetry events across the 13-type taxonomy. Manages Redis Streams (`telemetry:events`) ingestion buffer, consumer groups with reliable ACK-after-commit semantics, and orphaned message recovery.

## Public Interface
- `TelemetryGenerator.generate_events_for_execution(sim: SimulatedExecution) -> list[TelemetryEventCreate]`
- `StreamProducer.publish_event(event: TelemetryEventCreate) -> str`
- `StreamProducer.publish_batch(events: list[TelemetryEventCreate]) -> list[str]`
- `StreamProducer.get_stream_length() -> int`
- `StreamConsumer.ensure_consumer_group() -> bool`
- `StreamConsumer.consume_batch(db: AsyncSession, count: int, block_ms: int) -> int`
- `StreamConsumer.recover_pending_messages(db: AsyncSession, min_idle_ms: int, count: int) -> int`
- `StreamConsumer.get_pipeline_status(db: AsyncSession | None) -> PipelineStatusResponse`
- `TelemetryIngestionService.persist_events_batch(events: list[TelemetryEventCreate], db: AsyncSession) -> int`
- `TelemetryIngestionService.get_events_by_execution(execution_id: UUID, db: AsyncSession) -> list[TelemetryEvent]`
- `TelemetryIngestionService.get_total_events_count(db: AsyncSession) -> int`

## Configuration Consumed
- `settings.redis_url`
- `settings.redis_stream_key` (default: `telemetry:events`)
- `settings.redis_stream_group` (default: `telemetry_consumer_group`)
- `settings.database_url`

## Known Limitations
- Redis stream buffer runs with `noeviction` policy; producers raise `StreamBackpressureError` when maxmemory is saturated to prevent silent data drop.
- Telemetry events target monthly partition ranges (e.g. `telemetry_events_2026_11`) and route to `telemetry_events_default` outside configured months.
