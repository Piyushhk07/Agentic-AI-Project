# Failure Prediction Service

## Purpose
Extracts 22-dimensional telemetry feature vectors and scores running executions using CPU-based XGBoost and Isolation Forest models.

## Public Interface
- `PredictionService.score_execution(execution_id: UUID) -> FailurePredictionResponse`
- `FeatureExtractor.extract_features(execution_id: UUID) -> dict[str, float]`

## Configuration Consumed
- `settings.database_url`

## Known Limitations
- Runs entirely on CPU; inference latency is < 2 ms per execution step.

