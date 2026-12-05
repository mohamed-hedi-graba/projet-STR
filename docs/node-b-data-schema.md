# Node B data schema — v1

This specification accompanies the [Node B Master Plan](../real_world_ai_engine_implementation_plan_node_b.md). Phase 1 writes normalized source Parquet and coverage manifests. Phase 2 derives features and splits from those files on Kaggle.

**Hub set:** `ATL`, `JFK`, `ORD`, `LAX`, `MIA`, `DFW`, `EWR`, `IAD`, `SFO`, `BOS`. Training and global evaluation use all 10 hubs. ATL is the v1 deployment and the separate reference holdout slice.

## BTS flight records

**Source:** U.S. DOT BTS Reporting Carrier On-Time Performance, domestic nonstop flights. Ingest January 2022 through September 2026 (57 months). Keep a source row once if `origin` or `dest` is in the hub set, including canceled and diverted flights. An inter-hub flight can enter both model cohorts without being duplicated in the source dataset.

**Partition layout:** `bts_YYYY_MM.parquet`, one file per month by published `FlightDate`. The inbound cohort uses `dest` in the hub set; the outbound cohort uses `origin` in the hub set.

| Canonical field | Type | Source or meaning |
|---|---|---|
| `flight_date` | date32 | `FlightDate`, source service date in local time |
| `origin`, `dest` | string | `Origin`, `Dest`; uppercase airport codes |
| `op_unique_carrier`, `flight_number` | string, nullable string | Operating/reporting carrier and its flight number; normalize BTS aliases to these names. Preserve missing source flight numbers as null. |
| `crs_dep_time`, `crs_arr_time` | nullable uint16 | `CRSDepTime`, `CRSArrTime`; local HHMM |
| `dep_time`, `arr_time`, `wheels_off`, `wheels_on` | nullable uint16 | `DepTime`, `ArrTime`, `WheelsOff`, `WheelsOn`; local HHMM, with origin/destination time zones as applicable |
| `dep_delay`, `arr_delay` | nullable float32 | `DepDelay`, `ArrDelay`; signed minutes |
| `taxi_out` | nullable float32 | **Historical observation.** `TaxiOut` / `taxi_out` / `TAXI_OUT`; nonnegative minutes. The column is required and values must be present for flights with recorded takeoff (`wheels_off`). Report null counts and rates for all rows, flights with recorded takeoff and flights with recorded gate departure; investigate missing values on recorded takeoffs before accepting a partition. |
| `crs_elapsed_time`, `actual_elapsed_time`, `distance` | nullable float32 | `CRSElapsedTime`, `ActualElapsedTime` in minutes and `Distance` in miles |
| `cancelled`, `diverted` | bool | `Cancelled`, `Diverted`; keep in Phase 1 and filter by model in Phase 2 |

Retain source dates and clock values. For rolling windows and cross-airport comparisons, resolve timestamps with the applicable local time zone and day rollover (`2400` means next midnight); use elapsed times to check chronology. Do not use exact dates or `year` as model features. Both delay models include `origin`, `dest` and `op_unique_carrier` as categoricals. Group schedule counts by the applicable departure or arrival hub; compute historical rates and rolling delays using only events available before prediction.

Do not include same-flight `taxi_out` in a live prediction feature vector. Any Phase 2 taxi-out feature must come from other flights with recorded takeoffs strictly before the forecast. Parquet stores `taxi_out` with field metadata `feature_availability=historical_only`.

## CBP passport-control records

**Source:** `awt.cbp.gov` rolling three-year public archive, bounded by December 2023 through December 2026. Retain all available hours for the 10 hubs; the portal's published bounds and the coverage manifest determine the exact range. Archive availability can differ by airport and terminal. Do not attempt to recover 2022 or early-2023 rows.

**Partition layout:** `cbp_AAA_YYYY_MM.parquet`, one file per hub and month. The logical row key is `airport_code`, `terminal_id`, `flight_date`, `hour_of_day`. Flag duplicate keys for review. Preserve the source hour label and terminal name for audit.

| Canonical field | Type | Source or meaning |
|---|---|---|
| `airport_code`, `terminal_id`, `terminal_name` | string | `AirportCode`, `SiteId` and `TerminalName`. If a row only supplies the name, resolve the ID using the CBP airport/facility list. |
| `flight_date`, `hour_of_day`, `hour_range` | date32, uint8, string | Published local date, start hour `0–23`, and original hour label |
| `avg_wait_min`, `max_wait_min` | nullable float32 | Published average (Model 3 target) and maximum wait; minutes |
| `us_citizen_avg_wait_min`, `non_us_citizen_avg_wait_min` | nullable float32 | Published average waits by citizenship category; minutes |
| `total_passengers`, `flights_count` | nullable int16 | CBP's observed passenger and flight counts for the hour; an observed flight count is not a future schedule |
| `booths_used` | nullable int16 | **Historical observation.** CBP `BoothsUsed`, the reported number of booths used for that hour. Parquet field metadata: `feature_availability=historical_only`. |
| `source_last_updated` | nullable string | CBP `LastUpdated`, retained as published for audit; it can be later than the observation hour |

Phase 2 trains on hours with a reported average wait and a positive passenger count. The prediction unit is an airport/facility/hour, not an individual passenger. Keep the following feature meanings consistent across training and serving:

| Model 3 feature | Type / availability rule |
|---|---|
| `airport_code`, `terminal_id` | Categorical; identifies the facility |
| `terminal_p95_hourly_pax` | Nonnegative float; facility p95 hourly passenger count fitted on the Train split only, then frozen for validation, test and serving |
| `hourly_pax` | Nullable; count from a completed hour available at forecast time, or an independently available load estimate. Do not use the realized passenger count from the target hour. |
| `load_ratio` | Nullable float; `hourly_pax / terminal_p95_hourly_pax`; null when inputs are missing or the denominator is zero |
| `flights` | Nullable; scheduled arrivals for the target hour if available at forecast time, or an observed count from a completed hour. Record which source and hour were used. |
| `booths` | Nullable nonnegative count; strictly lagged `booths_used` from earlier hours whose values were known before prediction. Never use same-hour booth usage as a live feature. |
| `passenger_backlog_2h` | Nullable; rolling passenger backlog over the preceding two hours from actual queue observations or documented demand and service data; absent unless the necessary inputs are available |
| `current_queue_wait` | Nullable minutes; live T2 checkpoint reading or most recent completed hourly average that was available at prediction time |
| `target_hour`, `month`, `day_of_week`, `is_weekend`, `is_holiday_window` | Calendar features for the forecast target; no exact dates or years as model inputs |

The public archive can publish or revise a completed hour later. Treat lagged archive values as historical proxies for live telemetry only when explicitly documented. Do not assume an archived value was available to a live forecast at the end of its observation hour.

## Dataset windows and coverage

| Dataset | Train | Validation | Test |
|---|---|---|---|
| BTS | Jan 2022–Dec 2024 | 2025 | Jan–Sep 2026 |
| CBP | Available Dec 2023–Dec 2024 | 2025 | Available 2026 records through December |
| Combined engine | — | Verified BTS + CBP overlap in 2025 | Verified BTS + CBP overlap in Jan–Sep 2026 |

Never zero-fill unpublished CBP values. Set `cbp_available = false` and leave CBP fields null before December 2023 and anywhere the required observation is missing. Keep all BTS history for the delay models. For the combined backtest, exclude candidate pairs outside the verified overlap and CBP-required pairs without a matching facility/hour record. A route known to bypass CBP has zero checkpoint time by rule; that does not turn a missing CBP record into an observed zero.

- **BTS coverage manifest:** One row per requested month, with source, status, first and last service dates, retained row count, inbound and outbound counts, `taxi_out` null count and rate overall and for flights with recorded takeoff, and any missing months or validation failures. Include source aliases used when applicable.
- **CBP coverage manifest:** One row per requested airport/month, with zero records explicitly reported as missing. For supplied data, record first and last published dates, total rows, facility counts, and missing dates or partial periods. Record the portal bounds and acquisition date. Report no-traffic or omitted hours separately from request failures; neither implies zero wait.
- **Test reporting:** Report row counts, median MAE/RMSE, p10/p50/p90 pinball loss and quantile calibration both globally and on the ATL-only slice: `dest == 'ATL'` for inbound, `origin == 'ATL'` for outbound, `airport_code == 'ATL'` for CBP.

Production Phase 1 runs off-Kaggle with a five-second network preflight and retries with backoff. The successful BTS month or CBP hub/month is checkpointed only after Parquet validation. Publish validated Parquet and manifests to private Kaggle Datasets. Upload each Parquet intact with a flat filename (`bts_YYYY_MM.parquet`, `cbp_AAA_YYYY_MM.parquet`) so Kaggle mounts it directly without archive extraction or conversion. Phase 2 reads those files from `/kaggle/input/` offline after the uploaded paths have been verified.

From the repository root, use Python 3.11 or newer on a host with `curl` and outbound HTTPS. Keep the output directory across retries:

```sh
python -m pip install pandas pyarrow requests 'urllib3>=2'
python -m node_b_ai.ingest_real_data bts --output /path/to/phase1
python -m node_b_ai.ingest_real_data cbp --output /path/to/phase1
```

Parquet and coverage manifests go under `bts/` and `cbp/`; `checkpoints/` stays on the host and records each verified partition's row count and content hash. Rerun the same command to resume after a source failure.

**Verified Phase 1 inputs (private Kaggle datasets, v1):**

| Input | Kaggle dataset | Mount observed in the offline verification run |
|---|---|---|
| BTS | [`mohamedhedigraba/node-b-bts-10-hub-2022-2026`](https://www.kaggle.com/datasets/mohamedhedigraba/node-b-bts-10-hub-2022-2026) | `/kaggle/input/node-b-bts-10-hub-2022-2026` |
| CBP | [`mohamedhedigraba/node-b-cbp-10-hub-2023-2026`](https://www.kaggle.com/datasets/mohamedhedigraba/node-b-cbp-10-hub-2023-2026) | `/kaggle/input/datasets/mohamedhedigraba/node-b-cbp-10-hub-2023-2026` |

The [offline verification notebook](https://www.kaggle.com/code/mohamedhedigraba/node-b-phase-1-offline-verification) located each dataset by its coverage manifest under `/kaggle/input/`, then compared file checksums and read every Parquet partition. The CBP dataset includes `cbp_monthly_coverage.csv` and `cbp_terminal_coverage.csv`.

## Airport configuration contract

Deploy ATL via external `atl.json`; the routing and risk code do not contain hardcoded airport names, gates or transfer rules. The v1 config includes a schema version, airport code and time zone; graph nodes and directed transfer edges (including distances and transit times); terminal-to-CBP facility mappings and checkpoint rules by transfer type; and walking speed, deplaning parameters and boarding cutoff defaults or overrides. The routing layer identifies whether CBP applies and supplies the deterministic transfer times to the same probabilistic risk combiner for any supported airport. This config does not change the `FLIGHT_DELAY` → `RISK_RESULT` TCP envelope or risk levels.
