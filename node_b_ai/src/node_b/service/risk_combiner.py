"""Probabilistic Risk Combiner using two-piece normal distributions & 1-min FFT convolution."""

from __future__ import annotations

import math
from typing import Any

import numpy as np
from scipy.special import ndtr

from node_b.service.routing import AirportRouter, QuantileTriple, ResolvedTransfer


Z_90 = 1.2815515655446004  # norm.ppf(0.90)
INV_SQRT_2PI = 0.3989422804014327

# Support grid for individual component PMFs: [-120, +360] minutes (481 bins).
# Convolution of multiple stages fits cleanly inside N_FFT = 2048 without wraparound.
COMP_MIN = -120
COMP_MAX = 360
COMP_GRID = np.arange(COMP_MIN, COMP_MAX + 1, dtype=np.float64)
COMP_EDGES = np.arange(COMP_MIN - 0.5, COMP_MAX + 1.5, dtype=np.float64)
NONNEG_GRID = np.arange(0, COMP_MAX + 1, dtype=np.float64)
NONNEG_EDGES = np.arange(-0.5, COMP_MAX + 1.5, dtype=np.float64)
N_FFT = 2048


def _split_normal_params(q: QuantileTriple) -> tuple[float, float, float]:
    mu = q.p50
    sigma_l = max((q.p50 - q.p10) / Z_90, 0.5)
    sigma_r = max((q.p90 - q.p50) / Z_90, 0.5)
    return mu, sigma_l, sigma_r


def _split_normal_cdf(edges: np.ndarray, mu: float, sigma_l: float, sigma_r: float) -> np.ndarray:
    z = np.empty_like(edges, dtype=np.float64)
    left = edges < mu
    z[left] = (edges[left] - mu) / sigma_l
    z[~left] = (edges[~left] - mu) / sigma_r
    return ndtr(z)


def component_pmf_signed(q: QuantileTriple) -> tuple[np.ndarray, float, float]:
    mu, sl, sr = _split_normal_params(q)
    cdf = _split_normal_cdf(COMP_EDGES, mu, sl, sr)
    cdf[0] = 0.0
    cdf[-1] = 1.0
    pmf = np.maximum(0.0, np.diff(cdf))
    s = pmf.sum()
    if s > 0.0:
        pmf /= s
    expected = mu + (sr - sl) * INV_SQRT_2PI
    return pmf, expected, q.p90


def component_pmf_nonneg(q: QuantileTriple) -> tuple[np.ndarray, float, float]:
    if q.p90 <= 0.0:
        pmf = np.zeros_like(NONNEG_GRID)
        pmf[0] = 1.0
        return pmf, 0.0, 0.0
    mu, sl, sr = _split_normal_params(q)
    cdf = _split_normal_cdf(NONNEG_EDGES, mu, sl, sr)
    cdf[0] = 0.0  # Left tail <= -0.5 folds into bin 0 via diff starting from 0.0
    cdf[-1] = 1.0
    pmf = np.maximum(0.0, np.diff(cdf))
    s = pmf.sum()
    if s > 0.0:
        pmf /= s
    expected = float(np.dot(NONNEG_GRID, pmf))
    return pmf, expected, max(0.0, q.p90)


def _scaled_outbound_pmf(q: QuantileTriple, credit_factor: float) -> tuple[np.ndarray, float, float]:
    """Scale positive outbound delays by credit_factor while keeping early departures un-discounted."""
    if credit_factor >= 1.0:
        return component_pmf_signed(q)
    mu, sl, sr = _split_normal_params(q)
    neg_mask = COMP_EDGES < 0.0
    query_edges = np.empty_like(COMP_EDGES)
    query_edges[neg_mask] = COMP_EDGES[neg_mask]
    if credit_factor <= 0.0:
        cdf = np.ones_like(COMP_EDGES)
        cdf[neg_mask] = _split_normal_cdf(query_edges[neg_mask], mu, sl, sr)
    else:
        query_edges[~neg_mask] = COMP_EDGES[~neg_mask] / credit_factor
        cdf = _split_normal_cdf(query_edges, mu, sl, sr)
    cdf[0] = 0.0
    cdf[-1] = 1.0
    pmf = np.maximum(0.0, np.diff(cdf))
    s = pmf.sum()
    if s > 0.0:
        pmf /= s
    expected = float(np.dot(COMP_GRID, pmf))
    p90 = _pmf_quantiles(COMP_GRID, pmf, (0.90,))[0]
    return pmf, expected, p90


def _pmf_quantiles(values: np.ndarray, pmf: np.ndarray, probs: tuple[float, ...]) -> tuple[float, ...]:
    cdf = np.cumsum(pmf)
    cdf[-1] = 1.0
    out: list[float] = []
    for p in probs:
        idx = int(np.searchsorted(cdf, p, side="left"))
        idx = min(max(idx, 0), len(values) - 1)
        out.append(float(values[idx]))
    return tuple(out)


class ProbabilisticRiskCombiner:
    """Combines ML quantile forecasts with airport operational stages via 1-min FFT convolution."""

    def __init__(self, router: AirportRouter) -> None:
        self.router = router
        self._stage_cache: dict[tuple[str, str, str], dict[str, Any]] = {}
        self._build_stage_cache()

    def _build_stage_cache(self) -> None:
        for arr in self.router.concourses:
            for dep in self.router.concourses:
                for ttype in self.router.transfer_rules:
                    try:
                        res = self.router.resolve(arr, dep, ttype)
                    except ValueError:
                        continue
                    deplane_pmf, deplane_mean, deplane_p90 = component_pmf_nonneg(res.deplane_min)
                    walk_pmf, walk_mean, walk_p90 = component_pmf_nonneg(res.walk_and_transit_min)
                    static_fft = np.fft.rfft(deplane_pmf, n=N_FFT) * np.fft.rfft(walk_pmf, n=N_FFT)
                    offset = 0  # Both start at 0

                    cbp_walk_mean = 0.0
                    cbp_walk_p90 = 0.0
                    if res.requires_cbp:
                        cw_pmf, cbp_walk_mean, cbp_walk_p90 = component_pmf_nonneg(res.cbp_hall_walk_min)
                        static_fft *= np.fft.rfft(cw_pmf, n=N_FFT)

                    bag_mean = 0.0
                    bag_p90 = 0.0
                    if res.requires_bag_recheck:
                        bg_pmf, bag_mean, bag_p90 = component_pmf_nonneg(res.baggage_recheck_min)
                        static_fft *= np.fft.rfft(bg_pmf, n=N_FFT)

                    tsa_mean = 0.0
                    tsa_p90 = 0.0
                    if res.requires_tsa_recheck:
                        ts_pmf, tsa_mean, tsa_p90 = component_pmf_nonneg(res.tsa_recheck_min)
                        static_fft *= np.fft.rfft(ts_pmf, n=N_FFT)

                    bag_tsa_mean = bag_mean + tsa_mean
                    bag_tsa_p90 = bag_p90 + tsa_p90
                    if res.requires_bag_recheck and res.requires_tsa_recheck:
                        bt_pmf = np.fft.irfft(
                            np.fft.rfft(bg_pmf, n=N_FFT) * np.fft.rfft(ts_pmf, n=N_FFT), n=N_FFT
                        )
                        bag_tsa_p90 = _pmf_quantiles(np.arange(N_FFT, dtype=np.float64), bt_pmf, (0.90,))[0]

                    self._stage_cache[(arr, dep, ttype)] = {
                        "resolved": res,
                        "static_fft": static_fft,
                        "static_offset": offset,
                        "deplane": (deplane_mean, deplane_p90),
                        "walk_and_transit": (walk_mean, walk_p90),
                        "cbp_hall_walk": (cbp_walk_mean, cbp_walk_p90),
                        "bag_and_tsa": (bag_tsa_mean, bag_tsa_p90),
                    }

    def combine(
        self,
        *,
        arrival_concourse: str,
        departure_concourse: str,
        transfer_type: str,
        scheduled_layover_min: float,
        inbound_delay: QuantileTriple,
        outbound_delay: QuantileTriple,
        cbp_wait: QuantileTriple | None = None,
        serving_mode: str = "predep",
        outbound_delay_credit_factor: float | None = None,
    ) -> dict[str, Any]:
        if serving_mode not in ("predep", "postdep"):
            raise ValueError(f"Invalid serving_mode {serving_mode!r}")
        credit = (
            self.router.default_credit_factor
            if outbound_delay_credit_factor is None
            else float(outbound_delay_credit_factor)
        )
        if not (0.0 <= credit <= 1.0):
            raise ValueError(f"outbound_delay_credit_factor must be in [0, 1], got {credit}")

        key = (arrival_concourse, departure_concourse, transfer_type)
        if key not in self._stage_cache:
            # Raise informative routing error
            self.router.resolve(arrival_concourse, departure_concourse, transfer_type)
        cached = self._stage_cache[key]
        res: ResolvedTransfer = cached["resolved"]

        in_pmf, in_mean, in_p90 = component_pmf_signed(inbound_delay)
        out_pmf, out_mean, out_p90 = _scaled_outbound_pmf(outbound_delay, credit)

        # Total_Required_Without_Cutoff - Credit * Outbound_Delay:
        # Negate outbound credit PMF by reversing it around 0 on [-COMP_MAX, -COMP_MIN]
        neg_out_pmf = out_pmf[::-1]
        neg_out_offset = -COMP_MAX

        req_fft = cached["static_fft"] * np.fft.rfft(in_pmf, n=N_FFT)
        total_offset = cached["static_offset"] + COMP_MIN

        cbp_mean = 0.0
        cbp_p90 = 0.0
        if res.requires_cbp:
            if cbp_wait is None:
                raise ValueError(f"cbp_wait is required for transfer_type {transfer_type}")
            cbp_pmf, cbp_mean, cbp_p90 = component_pmf_nonneg(cbp_wait)
            req_fft = req_fft * np.fft.rfft(cbp_pmf, n=N_FFT)
            # nonneg offset is 0

        net_fft = req_fft * np.fft.rfft(neg_out_pmf, n=N_FFT)
        total_offset += neg_out_offset

        net_pmf = np.maximum(0.0, np.fft.irfft(net_fft, n=N_FFT))
        s = net_pmf.sum()
        if s > 0.0:
            net_pmf /= s

        # Net_Need = Required_Except_Cutoff - Credit * Outbound_Delay + Cutoff
        # Slack = Scheduled_Layover - Net_Need
        net_values = np.arange(N_FFT, dtype=np.float64) + total_offset + res.boarding_cutoff_min
        slack_values = float(scheduled_layover_min) - net_values

        # Ordered from lowest slack (highest net_need) to highest slack.
        # Each 1-min bin centered at s represents [s - 0.5, s + 0.5]; clip(0.5 - s, 0, 1) integrates P(Slack < 0).
        slack_asc = slack_values[::-1]
        slack_pmf_asc = net_pmf[::-1]
        miss_weights = np.clip(0.5 - slack_asc, 0.0, 1.0)
        miss_prob = float(np.clip(np.dot(slack_pmf_asc, miss_weights), 0.0, 1.0))
        sp10, sp50, sp90 = _pmf_quantiles(slack_asc, slack_pmf_asc, (0.10, 0.50, 0.90))

        return {
            "airport_code": res.airport_code,
            "config_version": res.config_version,
            "serving_mode": serving_mode,
            "transfer_type": res.transfer_type,
            "arrival_concourse": res.arrival_concourse,
            "departure_concourse": res.departure_concourse,
            "cbp_terminal_id": res.cbp_terminal_id,
            "crossed_landside": res.crossed_landside,
            "miss_probability": round(miss_prob, 6),
            "risk_tier": self.router.classify_tier(miss_prob),
            "slack_minutes": {
                "p10": round(sp10, 2),
                "p50": round(sp50, 2),
                "p90": round(sp90, 2),
            },
            "outbound_delay_credit_factor": credit,
            "component_breakdown": {
                "inbound_delay": {"expected_min": round(in_mean, 2), "p90_min": round(in_p90, 2)},
                "deplane": {"expected_min": round(cached["deplane"][0], 2), "p90_min": round(cached["deplane"][1], 2)},
                "walk_and_transit": {
                    "expected_min": round(cached["walk_and_transit"][0], 2),
                    "p90_min": round(cached["walk_and_transit"][1], 2),
                },
                "cbp_hall_walk": {
                    "expected_min": round(cached["cbp_hall_walk"][0], 2),
                    "p90_min": round(cached["cbp_hall_walk"][1], 2),
                },
                "cbp_wait": {"expected_min": round(cbp_mean, 2), "p90_min": round(cbp_p90, 2)},
                "bag_and_tsa": {
                    "expected_min": round(cached["bag_and_tsa"][0], 2),
                    "p90_min": round(cached["bag_and_tsa"][1], 2),
                },
                "boarding_cutoff": {"expected_min": round(res.boarding_cutoff_min, 2), "p90_min": round(res.boarding_cutoff_min, 2)},
                "outbound_delay_credit": {"expected_min": round(out_mean, 2), "p90_min": round(out_p90, 2)},
            },
        }
