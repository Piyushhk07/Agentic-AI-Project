# Observability Service

## Overview

The Observability Service provides real-time visibility into the platform's execution activity, telemetry ingestion pipeline, latency distributions, tool call health, and infrastructure component connectivity. It is a **read-only** service that queries existing PostgreSQL tables and Redis state — it does **not** create new tables or introduce additional storage.

The service is composed of two classes:

| Class | File | Responsibility |
|---|---|---|
| `MetricsService` | `metrics_service.py` | Aggregated execution/tool/telemetry metrics from PostgreSQL |
| `HealthService` | `health_service.py` | Live connectivity probes for PostgreSQL, Redis, and Redis Streams |

---

## Public Interface

### `MetricsService` (stateless — all static methods)

```python
await MetricsService.get_execution_counts(db, window="5m")
# → ExecutionCountsResponse

await MetricsService.get_latency_percentiles(db, window="5m")
# → LatencyPercentilesResponse

await MetricsService.get_tool_metrics(db, window="5m")
# → ToolMetricsResponse

await MetricsService.get_telemetry_metrics(
    db, window="5m",
    redis_stream_length=0,
    redis_pending_messages=0
)
# → TelemetryMetricsResponse
```

**Supported time windows:** `"1m"`, `"5m"`, `"15m"`, `"1h"`, `"24h"`

All methods accept an `AsyncSession` and return frozen Pydantic v2 response models. Latency percentiles use PostgreSQL's `percentile_cont` ordered-set aggregate for accuracy. Token totals are extracted from the `payload->>'total_tokens'` JSONB field via raw SQL for portability.

### `HealthService` (stateless — all static methods)

```python
await HealthService.check_postgres(db)
# → ComponentHealthResponse (HEALTHY / DEGRADED / UNHEALTHY)

await HealthService.check_redis()
# → ComponentHealthResponse

await HealthService.check_redis_stream()
# → ComponentHealthResponse (checks consumer group exists via XINFO GROUPS)

await HealthService.get_infrastructure_health(db)
# → InfrastructureHealthResponse (runs all three probes concurrently)
```

Health thresholds:
- PostgreSQL: HEALTHY < 500 ms RTT, DEGRADED ≥ 500 ms, UNHEALTHY on error/timeout
- Redis: HEALTHY < 100 ms RTT, DEGRADED ≥ 100 ms, UNHEALTHY on error/timeout
- Redis Streams: HEALTHY when consumer group exists, DEGRADED when missing, UNHEALTHY on error

Overall infrastructure status = worst individual component status.

---

## Configuration Variables Consumed

| Variable | Source | Description |
|---|---|---|
| `settings.redis_url` | `app.core.config.Settings` | Redis connection URL |
| `settings.redis_stream_key` | `app.core.config.Settings` | Stream key to inspect with XINFO GROUPS |
| `settings.redis_stream_group` | `app.core.config.Settings` | Consumer group name to verify |

No other configuration variables are consumed. The service does **not** read database URLs directly — it receives an injected `AsyncSession`.

---

## Known Limitations

1. **No in-memory caching.** Every API request triggers fresh database queries. For high-traffic scenarios, add an in-process TTL cache (e.g., `cachetools.TTLCache`) in a future task.
2. **Telemetry token extraction.** `total_tokens` is read from `payload->>'total_tokens'` for `event_type='token_count'` rows only. If other event types carry token data, they are excluded.
3. **Tool call latency filter.** Tool calls with `latency_ms IS NULL` are excluded from latency aggregates. This is correct per the data model — `latency_ms` is nullable for async or fire-and-forget calls.
4. **Redis connection per probe.** `HealthService.check_redis()` and `check_redis_stream()` each open a short-lived Redis connection. The overhead is negligible at health-check frequency but would increase under sub-second polling.
5. **No background aggregation.** Metrics are computed on demand. This is intentional for MVP; a background periodic aggregator can be added in a later task.
