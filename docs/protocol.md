# Node B TCP JSON Wire Protocol (`v1.0.0`)

## 1. Transport and Framing

- **Transport:** TCP stream (`IPv4` / `IPv6`), persistent connections supported.
- **Framing:** Newline-delimited UTF-8 JSON (**NDJSON**), strictly one JSON object per line terminated by `\n` (`0x0A`).
- **Maximum frame size:** **65,536 bytes (64 KB)** per request or response line, including `\n`.
- **Timeouts:** Server enforces a per-connection socket read/write timeout (default `10.0 s`, configurable via `--socket-timeout`).

---

## 2. Message Types

### 2.1 `HEALTH` / `PING`

Request:

```json
{"type":"HEALTH","request_id":"hc-001"}
```

Response (`HEALTH_RESULT`):

```json
{
  "protocol_version": "1.0.0",
  "type": "HEALTH_RESULT",
  "request_id": "hc-001",
  "status": "ok",
  "model_version": "phase25-lgbm-v1",
  "airport_configs": {"ATL": "atl-v1.0.0"},
  "feature_store_as_of": {
    "store_version": "phase25-snapshot-v1",
    "bts_max_flight_date": "2026-09-30",
    "cbp_max_flight_date": "2026-12-03",
    "bts_snapshot_age_days": 66,
    "cbp_snapshot_age_days": 2
  },
  "uptime_s": 4.218
}
```

### 2.2 `PREDICT`

Request fields:

| Field | Type | Required | Notes |
|---|---|---|---|
| `type` | string | Yes | Must be `"PREDICT"` |
| `request_id` | string | Yes | Non-empty correlation ID echoed in the response |
| `airport_code` | string | Yes | 3-letter IATA hub code matching a loaded config (e.g., `"ATL"`) |
| `transfer_type` | string | Yes | `"D2D"`, `"D2I"`, `"I2D"`, or `"I2I"` |
| `arrival_concourse` | string | Yes | Concourse ID in the airport config (e.g., `"E"` or `"F"` for ATL `I2D`/`I2I`) |
| `departure_concourse` | string | Yes | Concourse ID in the airport config |
| `scheduled_layover_min` | number | Yes | Scheduled layover minutes `(0, 720]` |
| `serving_mode` | string | No | `"predep"` or `"postdep"`; auto-selects `"postdep"` when `inbound.dep_delay` is provided, else `"predep"` |
| `policy_mode` | string | No | `"physical"` (default, `outbound_delay_credit_factor=1.0`) or `"conservative"` (`0.5`) |
| `inbound` | object | Yes | `origin`, `op_unique_carrier`, `distance`, `crs_elapsed_time`, `crs_dep_hour` (`0..23`), `crs_arr_hour` (`0..23`), `month` (`1..12`), `day_of_week` (`1..7`); optional `dep_delay` (`-60..600`), `is_weekend`, `is_holiday_window`, `arrivals_scheduled_prev_30m`, `origin_hist_delay_rate`, `origin_prev_day_taxi_out`, `origin_recent_avg_dep_delay`, `carrier_recent_delay_rate` |
| `outbound` | object | Yes | `dest`, `op_unique_carrier`, `distance`, `crs_dep_hour` (`0..23`), `month` (`1..12`), `day_of_week` (`1..7`); optional `is_weekend`, `is_holiday_window`, `departures_scheduled_prev_30m`, `hub_recent_avg_dep_delay`, `carrier_recent_delay_rate` |
| `checkpoint` | object | No | Optional overrides for CBP `I2D`/`I2I`: `target_hour` (`0..23`), `month`, `day_of_week`, `is_weekend`, `is_holiday_window`, `roll28d_lag14_wait_p50`, `roll28d_lag14_wait_p90` |

Optional lagged/rolling fields omitted from `inbound`, `outbound`, or `checkpoint` are resolved from the startup read-only `FeatureStore` with hierarchical fallback.

Response (`PREDICT_RESULT`):

```json
{
  "protocol_version": "1.0.0",
  "type": "PREDICT_RESULT",
  "request_id": "req-001",
  "airport_code": "ATL",
  "transfer_type": "I2D",
  "serving_mode": "postdep",
  "policy_mode": "physical",
  "config_version": "atl-v1.0.0",
  "model_version": "phase25-lgbm-v1",
  "miss_probability": 0.241512,
  "risk_tier": "MODERATE",
  "slack_minutes": {"p10": -12.0, "p50": 18.0, "p90": 46.0},
  "component_breakdown": {
    "inbound_delay": {"expected_min": 14.2, "p90_min": 28.1},
    "deplane": {"expected_min": 8.67, "p90_min": 14.0},
    "walk_and_transit": {"expected_min": 15.27, "p90_min": 20.5},
    "cbp_hall_walk": {"expected_min": 4.27, "p90_min": 7.0},
    "cbp_wait": {"expected_min": 9.45, "p90_min": 19.2},
    "bag_and_tsa": {"expected_min": 27.64, "p90_min": 41.0},
    "boarding_cutoff": {"expected_min": 15.0, "p90_min": 15.0},
    "outbound_delay_credit": {"expected_min": 6.1, "p90_min": 22.0}
  },
  "feature_store_as_of": {
    "store_version": "phase25-snapshot-v1",
    "bts_max_flight_date": "2026-09-30",
    "cbp_max_flight_date": "2026-12-03",
    "bts_snapshot_age_days": 66,
    "cbp_snapshot_age_days": 2
  },
  "server_latency_ms": 2.41
}
```

---

## 3. Deterministic Error Codes (`type: "ERROR"`)

All errors return:

```json
{
  "protocol_version": "1.0.0",
  "type": "ERROR",
  "request_id": "req-001",
  "error": {"code": "VALIDATION_ERROR", "message": "..."}
}
```

| Error Code | Trigger | Connection Behaviour |
|---|---|---|
| `INVALID_JSON` | Malformed UTF-8 or JSON syntax | Connection remains open |
| `FRAME_TOO_LARGE` | Request line exceeds 65,536 bytes | Connection closed cleanly |
| `VALIDATION_ERROR` | Missing/invalid types, out-of-range fields, unknown `type`, `postdep` missing `dep_delay` | Connection remains open |
| `UNSUPPORTED_AIRPORT` | `airport_code` has no loaded config | Connection remains open |
| `INVALID_TRANSFER_ROUTE` | Unknown concourse or `I2D`/`I2I` arriving at a concourse without CBP | Connection remains open |
| `INTERNAL_ERROR` | Unhandled runtime error during execution | Connection remains open |
