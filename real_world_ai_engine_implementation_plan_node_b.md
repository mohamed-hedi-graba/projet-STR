# AI Smart Airport — Final Real-World Node B AI Engine Plan

**Project:** Systèmes Temps Réel (INSAT · Université de Carthage)  
**Component:** Node B — Multi-Model Probabilistic Risk Engine  
**v1 deployment and reference hub:** **ATL** (Hartsfield-Jackson Atlanta International Airport)  
**Training hubs:** `ATL`, `JFK`, `ORD`, `LAX`, `MIA`, `DFW`, `EWR`, `IAD`, `SFO`, `BOS`  
**Data contract:** [Node B data schema](docs/node-b-data-schema.md)  
**Goal:** Replace the circular synthetic linear generator with a genuine, real-world Machine Learning pipeline trained on multi-year official aviation and checkpoint wait-time datasets, while keeping the existing TCP contract (`FLIGHT_DELAY` $\rightarrow$ `RISK_RESULT`) and the strict $200\text{ ms}$ real-time deadline for task T3.

---

## 1. Executive Decision & High-Level Architecture

Node B separates **operational uncertainty** (three multi-hub LightGBM quantile model suites, each predicting p10, p50 and p90) from **airport topology and transfer rules** (a deterministic routing graph and probabilistic risk combiner that are both airport-agnostic in code). Airport topology and transfer rules come from external JSON; `atl.json` is the v1 deployment config. Adding another airport's rules does not require a code change to the graph or combiner.

### Why train across 10 hubs and deploy at ATL first?
1. **Flight network:** Train the BTS arrival and departure models across the 10 hubs so they can learn shared delay patterns and account for congestion across routes and carriers. The selected BTS On-Time Performance product covers U.S. domestic nonstop flights; it does not directly validate flight-delay forecasts for international arrivals.
2. **Checkpoint history:** Pool CBP passport-control records across the same hubs to expand beyond roughly 15,000 ATL rows. The planning estimate is 150,000–250,000+ rows across all hubs; Phase 1 will establish actual counts. CBP data are relevant only to transfers that require passport control; an airside domestic connection does not pass through CBP.
3. **ATL deployment:** Configure the seven ATL concourses (**T, A, B, C, D, E, F**), the Plane Train, and checkpoint routing for E and F in `atl.json`. Evaluate each model on the full holdout and a separate ATL-only slice; ATL is the first airport for the combined backtest and deployment.

```text
[Node A / Node C] ──(TCP JSON: FLIGHT_DELAY + Live Checkpoint Snapshot)──► [Node B: AI Engine]
                                                                                   │
           ┌───────────────────────────┬───────────────────────────────────────────┴──────────────┐
           ▼                           ▼                                                          ▼
┌─────────────────────┐     ┌─────────────────────┐                                    ┌─────────────────────────┐
│ Model 1: Inbound    │     │ Model 2: Outbound   │                                    │ Model 3: Checkpoint     │
│ Arrival Delay       │     │ Departure Delay     │                                    │ Wait Forecast (CBP)     │
│ LGBM (p10, p50, p90)│     │ LGBM (p10, p50, p90)│                                    │ LGBM (p10, p50, p90)    │
└──────────┬──────────┘     └──────────┬──────────┘                                    └────────────┬────────────┘
           │                           │                                                            │
           └───────────────────────────┴────────────────────────┬───────────────────────────────────┘
                                                                ▼
                                                 ┌──────────────────────────────┐
                                                 │  Static & Operational Layer  │
                                                  │  • Airport JSON (atl v1)    │
                                                 │  • Deplaning & Gate Cutoff   │
                                                 └──────────────┬───────────────┘
                                                                ▼
                                                 ┌──────────────────────────────┐
                                                 │ Probabilistic Risk Combiner  │
                                                 │ P(Time Needed > Time Avail.) │
                                                 └──────────────┬───────────────┘
                                                                ▼
                                 [TCP JSON: RISK_RESULT {risk, level, latency_ms}] ──► [Node C]
```

---

## 2. Temporal Splits and CBP Coverage Policy

**Strict Rule:** Never use random shuffling (`train_test_split(shuffle=True)`) on aviation time-series data, as it leaks same-day weather and congestion across splits. Skip **2020–2021** to avoid COVID-19 traffic anomalies.

| Dataset / evaluation | Training | Validation | Test |
|---|---|---|---|
| **BTS — Models 1 and 2** | Jan 2022–Dec 2024 | Jan–Dec 2025 | Jan–Sep 2026 |
| **CBP — Model 3** | Dec 2023–Dec 2024, as available | Jan–Dec 2025 | Available 2026 records through the portal's latest date in December 2026 |
| **Combined engine (BTS + CBP)** | No separate fit | Verified overlap within Jan–Dec 2025 | Verified overlap within Jan–Sep 2026 |

- **BTS:** Request January 2022 through September 2026 (57 months). If an official download fails and a validated fallback ends in 2025, report the exact missing 2026 months rather than silently shortening the test set.
- **CBP:** Pull the rolling three-year records offered by `awt.cbp.gov` across the 10 hubs, bounded by the Dec 2023–Dec 2026 project window. Record the actual first and last dates, partial months and gaps per airport and facility; do not search for 2022 or early-2023 records. The Hugging Face mirror starts in April 2026 and does not fill the historical gap.
- **Missing CBP data:** Preserve full BTS history for Models 1 and 2. In joined records, CBP fields before December 2023 and in any other uncovered period are null with `cbp_available = false`; they are never filled with zero. The combined backtest uses only verified overlaps in the designated validation and test periods. For routes that require CBP, a missing wait record makes that pair ineligible; a route that legitimately bypasses CBP has a known wait of zero by rule.

**Calendar Feature Rule:** Keep dates for partitioning, joining and auditing, but exclude raw `year` and exact calendar dates from model features. Keep only repeating seasonal/calendar signals: `month` ($1$–$12$), `day_of_week` ($1$–$7$), `hour` ($0$–$23$), `is_weekend` ($0/1$), and `is_holiday_window` ($1$ if within $\pm 3$ days of Thanksgiving, Christmas, New Year's, or July 4th). Freeze fitted statistics such as facility p95 throughput after training; compute rolling signals with data available at forecast time.

---

## 3. Sub-Model 1: Inbound Arrival Delay (`arr_delay`)

### 3.1 Objective
Predict the gate arrival delay (`arr_delay`, in minutes) before an incoming flight lands, capturing airborne recovery time, schedule padding, and congestion at the destination hub.

### 3.2 Dataset & Cleaning
* **Source:** US DOT BTS *Reporting Carrier On-Time Performance* (**Jan 2022–Sep 2026**).
* **Filtering:** Keep rows with `dest` among the 10 hubs, `cancelled == false`, `diverted == false` and observed `arr_delay`. Clip `arr_delay` targets to $[-60, +300]$ minutes. Phase 1 keeps the source rows for audit and checks that `TaxiOut` is non-null on flights that took off. `TaxiOut` is a historical observation; only features derived from strictly earlier flights are allowed.

### 3.3 Features (Strictly Known Before Landing)

| Feature | Type | Description |
|---|---|---|
| `dep_delay` | Numeric, conditional | Actual gate departure delay at origin (minutes), available only for a post-pushback forecast; exclude it from pre-departure predictions |
| `origin_recent_taxi_out` | Numeric, nullable | Taxi-out history at the origin from other flights with observed takeoffs strictly before the forecast |
| `op_unique_carrier` | Categorical | Airline code (e.g., `DL`, `AA`, `UA`) |
| `origin` | Categorical | Origin airport code |
| `dest` | Categorical | Destination hub code |
| `distance` | Numeric | Flight distance (miles) |
| `crs_elapsed_time` | Numeric | Scheduled block time (minutes) |
| `crs_arr_hour` | Int | Scheduled arrival hour ($0$–$23$) |
| `day_of_week`, `month` | Categorical | Day ($1$–$7$) and Month ($1$–$12$) |
| `is_weekend`, `is_holiday_window` | Binary | Weekend and major US travel holiday flags |
| `arrivals_in_30m_window` | Engineered | Count of flights scheduled to arrive at `dest` within $\pm 15\text{ min}$ of the scheduled arrival |
| `origin_hist_delay_rate` | Engineered | Expanding mean delay rate of the origin airport (strictly past data) |

### 3.4 Model & Training
* **Algorithm:** `LGBMRegressor(objective="quantile")` trained for $\alpha \in \{0.10, 0.50, 0.90\}$.
* **Baseline Hyperparameters:** `n_estimators=500`, `learning_rate=0.05`, `num_leaves=31`, `min_child_samples=50`, `early_stopping_rounds=30`.

---

## 4. Sub-Model 2: Outbound Departure Delay (`dep_delay`)

### 4.1 Objective
Predict the outbound flight's departure delay (`dep_delay`, in minutes) before pushback. A delayed onward flight may give passengers more time to connect.

### 4.2 Dataset & Cleaning
* **Source:** Same US DOT BTS datasets (**Jan 2022–Sep 2026**).
* **Filtering:** Keep rows with `origin` among the 10 hubs, `cancelled == false`, `diverted == false` and observed `dep_delay`. Clip `dep_delay` to $[-30, +300]$ minutes.

### 4.3 Features (Strictly Known Before Outbound Pushback)

| Feature | Type | Description |
|---|---|---|
| `op_unique_carrier` | Categorical | Airline operating the connecting flight |
| `origin` | Categorical | Departure hub code |
| `dest` | Categorical | Destination airport of the connecting flight |
| `crs_dep_hour` | Int | Scheduled departure hour ($0$–$23$) |
| `day_of_week`, `month` | Categorical | Day ($1$–$7$) and Month ($1$–$12$) |
| `is_weekend`, `is_holiday_window` | Binary | Weekend and major US travel holiday flags |
| `distance` | Numeric | Outbound flight distance (miles) |
| `departures_in_30m_window` | Engineered | Count of flights scheduled to depart `origin` within $\pm 15\text{ min}$ of the scheduled departure |
| `hub_recent_avg_dep_delay` | Engineered | Rolling average departure delay at `origin` over the previous $60\text{ min}$, using only departures observed before prediction |
| `carrier_recent_delay_rate` | Engineered | Rolling departure delay rate for the carrier at `origin` over the previous $2\text{ hours}$ |

### 4.4 Model & Training
* **Algorithm:** `LGBMRegressor(objective="quantile")` trained for $\alpha \in \{0.10, 0.50, 0.90\}$.

---

## 5. Sub-Model 3: Future Checkpoint Wait Time (`checkpoint_wait_min`)

### 5.1 Objective
Forecast the checkpoint wait time at the **future hour when the delayed passengers will actually reach the queue** ($t_{\text{queue}} = t_{\text{sched\_arr}} + \widehat{\text{arr\_delay}} + t_{\text{deplane}}$), rather than assuming the current wait time stays flat.

### 5.2 Dataset & Cleaning
* **Source:** Official **U.S. CBP Airport Wait Times (`awt.cbp.gov`)**, rolling Dec 2023–Dec 2026 coverage for all 10 hubs, as published. Retain airport and terminal identifiers and the hour of the report.
* **Target:** Published `AverageWait`, normalized to `avg_wait_min`, for the target airport, facility and arrival hour. It is an hourly aggregate, not a measured wait for an individual traveler.
* **Cleaning:** Preserve published rows in Phase 1. Exclude target hours without a reported average or with no passengers from training. Join only completed hours known at forecast time; do not forward-fill missing hours as zero. Use the forecast-time T2 snapshot or a time-aligned historical equivalent.

### 5.3 Features

| Feature | Type | Description |
|---|---|---|
| `airport_code`, `terminal_id` | Categorical | Hub and stable CBP facility identifier |
| `target_hour` | Int | Hour of day when passengers will reach the checkpoint ($0$–$23$) |
| `day_of_week`, `month` | Categorical | Day ($1$–$7$) and Month ($1$–$12$) |
| `is_weekend`, `is_holiday_window` | Binary | Weekend and major US travel holiday flags |
| `current_queue_wait` | Numeric | Live checkpoint wait reported by T2 or most recent available completed hourly average |
| `hourly_pax` | Numeric | Hourly passenger load available at forecast time (completed-hour count or independently supplied estimate) |
| `terminal_p95_hourly_pax` | Numeric | 95th percentile of observed hourly passenger counts at the facility, fitted on training data only |
| `load_ratio` | Numeric | `hourly_pax / terminal_p95_hourly_pax`; null if either part is unavailable or the denominator is zero |
| `flights` | Numeric | Known scheduled flight count for the target hour, or observed count from a completed hour; historical CBP counts for the target hour are not schedules |
| `booths` | Numeric, nullable | Strictly lagged booth usage from earlier hours known at prediction time. Phase 1 preserves CBP `BoothsUsed` as a historical observation, never as a contemporaneous feature. |
| `passenger_backlog_2h` | Numeric, nullable | Rolling two-hour passenger backlog from previously observed queue data; passenger throughput alone does not measure backlog |

### 5.4 Model & Training
* **Algorithm:** `LGBMRegressor(objective="quantile")` trained for $\alpha \in \{0.10, 0.50, 0.90\}$.

---

## 6. Static Operational Layer & Probabilistic Risk Combiner

### 6.1 Static Operational Layer (No ML Needed)
* **Airport config (`atl.json` for v1):** Load a versioned external JSON file containing nodes, transfers, walking distances, train times, checkpoint routing, deplaning parameters and boarding cutoffs. The same graph and risk code work with another airport's compatible config. Route edges use the configured walking speed and transit time; v1 assumes 75 m/min:
  $$t_{\text{walk}} = \frac{\text{distance\_m}}{75\text{ m/min}} + t_{\text{train}}$$
* **Deplaning Time:** Configured rule based on group/aircraft size (v1 assumption: $6\text{ min}$ base $+ 0.05 \times \text{connecting\_passengers}$).
* **Boarding Gate Cutoff:** Configured default or airline override (v1 default assumption: $15\text{ min}$ before outbound departure).

### 6.2 Probabilistic Risk Combiner
From each applicable LightGBM quantile suite, extract the median ($\mu$) and a normal-approximation standard deviation ($\sigma$) from the central 80% interval ($p_{90} - p_{10}$):
$$\mu_i = p_{50, i}, \qquad \sigma_i = \max\!\left(\frac{p_{90, i} - p_{10, i}}{2.563}, \; 1.0\right)$$

1. **Available Transfer Time Distribution:**
   $$\mu_{\text{avail}} = (\text{sched\_dep}_{\text{out}} - \text{sched\_arr}_{\text{in}}) - \mu_{\text{arr\_delay}} + \mu_{\text{dep\_delay}}$$
   $$\sigma_{\text{avail}} = \sqrt{\sigma_{\text{arr\_delay}}^2 + \sigma_{\text{dep\_delay}}^2}$$

2. **Required Transfer Time Distribution:**
   $$\mu_{\text{req}} = t_{\text{deplane}} + t_{\text{walk}} + t_{\text{cutoff}} + \mu_{\text{ckpt\_wait}}, \qquad \sigma_{\text{req}} = \sigma_{\text{ckpt\_wait}}$$
   If the route is known to bypass CBP, use zero wait and zero wait variance. Missing input for a CBP-required route is unavailable, not a zero-wait route. The variance sums approximate the modeled quantities as independent; validate the combined probabilities on the overlap backtest.

3. **Final Missed Connection Risk ($0\%$ to $100\%$):**
   $$\text{Risk} = \Phi\!\left(\frac{\mu_{\text{req}} - \mu_{\text{avail}}}{\sqrt{\sigma_{\text{avail}}^2 + \sigma_{\text{req}}^2}}\right)$$
   where $\Phi$ is the standard normal cumulative distribution function.

4. **Decision Levels (100% Compatible with Node C):**
   * `NORMAL`: $\text{Risk} < 0.40$
   * `ELEVATED`: $0.40 \le \text{Risk} < 0.75$
   * `CRITICAL`: $\text{Risk} \ge 0.75$

---

## 7. Evaluation & Real-Time Validation Plan

### 7.1 Sub-Model Evaluation (2026 Holdouts)
For each of the three suites, report the same metrics and row counts on **both the global multi-hub holdout and the ATL-only slice**. Slice by `dest == 'ATL'` for arrivals, `origin == 'ATL'` for departures and `airport_code == 'ATL'` for CBP. Use the BTS Jan–Sep 2026 tests and the available 2026 CBP test records. Use 2025 for tuning and calibration. To check whether pooling hubs hurts ATL accuracy, compare the multi-hub models with ATL-only baselines on the same ATL rows.

* **MAE & RMSE** on the median ($p_{50}$) prediction (in minutes).
* **Pinball Loss (Quantile Loss)** for $\alpha = 0.10, 0.50, 0.90$.
* **Quantile calibration:** Report empirical coverage at p10, p50 and p90, and the percentage of actual values falling between p10 and p90 (target $\approx 80\%$).

### 7.2 End-to-End Connection Backtest at ATL (Verified Overlap Only)
1. Pair real inbound and outbound ATL flights with scheduled transfer windows between $40$ and $120\text{ min}$ within the verified **2025 validation** and **Jan–Sep 2026 test** overlap. Keep the periods separate.
2. Compute the true realized transfer window from the dataset's actual timestamps:
   $$T_{\text{true\_avail}} = \text{actual\_dep}_{\text{out}} - \text{actual\_arr}_{\text{in}}$$
3. Compare the actual time available against the estimated requirement: routing, deplaning and cutoff rules from `atl.json`, plus the published CBP wait for the matched facility and hour when required. Exclude CBP-required cases without an observed wait. This yields a **transfer-feasibility proxy** (`1` = insufficient time, `0` = enough time under the rules), not passenger-level boarding outcomes. If a BTS domestic inbound leg is paired with a CBP-required scenario, label the scenario as simulated and report it separately from ordinary domestic transfers.
4. Evaluate Node B's predicted `Risk` against the proxy with **Brier Score**, **ECE (Expected Calibration Error)**, **ROC-AUC**, and **PR-AUC**. Report retained and excluded pair counts and coverage; the scores do not establish real passenger missed-connection accuracy.

### 7.3 Real-Time Latency Benchmark (Node B Integration)
* **Startup:** Load all 9 LightGBM models into memory once at Node B startup.
* **Benchmark:** Run $3{,}000$ single-row end-to-end predictions (feature prep + 9 quantile calls + CDF combiner) using `time.perf_counter_ns()`.
* **Target:** Keep p99 local inference under $10\text{ ms}$ and p99 TCP round-trip (`C ↔ B`) well below the $200\text{ ms}$ deadline for task T3.
* **Optimization Fallback:** Export models to **ONNX** (`onnxmltools` + `onnxruntime`) if Python LightGBM single-row overhead exceeds $10\text{ ms}$.

---

## 8. Implementation Roadmap

1. **Phase 1 — Data Acquisition:** Run ingestion on an internet-enabled host, with a 5-second startup DNS/network preflight for the selected source hosts. After the one-month smoke tests, acquire all 57 requested BTS months and the verified rolling CBP window for all 10 hubs. Use retry/backoff and resume from validated per-month BTS and per-hub/month CBP checkpoints. Write compact Parquet with source and coverage manifests. BTS fallbacks are allowed only when the official download fails; audit `TaxiOut`, schema and month coverage first. Upload the intact files as private Kaggle Dataset inputs; later Kaggle notebooks read them offline. Report BTS row counts, coverage out of 57, `TaxiOut` null rates and Parquet size, plus CBP row counts and date coverage by airport/month. Verify the uploaded `/kaggle/input/` paths before Phase 2.
2. **Phase 2 — Feature Engineering & Temporal Split:** On Kaggle, read the uploaded Parquet offline, build calendar and strictly point-in-time congestion and facility features, and export source-specific splits from §2.
3. **Phase 3 — Quantile Model Training:** Train the three multi-hub LightGBM suites on Kaggle; report held-out metrics globally and for ATL, with an ATL-only baseline.
4. **Phase 4 — ATL Backtest:** Run the paired-flight proxy backtest on verified 2025 validation and Jan–Sep 2026 test overlap separately.
5. **Phase 5 — Node B Integration:** Drop the new engine into Node B behind the existing TCP JSON interface, verify `RISK_RESULT` delivery to Node C, and re-run the $3{,}000$-call latency benchmark.

**Approval gate:** Review the Master Plan and schema before running full ingestion. The one-month smoke tests may run for that review. Phase 2 requires validated and uploaded Phase 1 outputs and explicit approval.
