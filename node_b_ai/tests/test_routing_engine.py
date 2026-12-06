"""Unit tests for airport-agnostic routing, schema validation, and risk combiner accuracy."""

import unittest
from pathlib import Path

import numpy as np

from node_b.service.risk_combiner import ProbabilisticRiskCombiner, _split_normal_params
from node_b.service.routing import AirportRouter, QuantileTriple


ROOT = Path(__file__).resolve().parent.parent
SCHEMA_PATH = ROOT / "configs" / "airports" / "schema.json"
ATL_PATH = ROOT / "configs" / "airports" / "atl.json"
JFK_STUB_PATH = ROOT / "tests" / "fixtures" / "jfk_stub.json"


def _mc_sample_split_normal(rng: np.random.Generator, q: QuantileTriple, n: int, nonneg: bool) -> np.ndarray:
    mu, sl, sr = _split_normal_params(q)
    z = rng.standard_normal(n)
    x = np.where(z < 0.0, mu + sl * z, mu + sr * z)
    return np.maximum(0.0, x) if nonneg else x


class RoutingAndCombinerTests(unittest.TestCase):
    def test_atl_config_and_routes(self) -> None:
        router = AirportRouter.from_json(ATL_PATH, SCHEMA_PATH)
        self.assertEqual(router.airport_code, "ATL")
        self.assertEqual(router.concourses, ("T", "A", "B", "C", "D", "E", "F"))

        d2d = router.resolve("A", "D", "D2D")
        self.assertFalse(d2d.requires_cbp)
        self.assertFalse(d2d.requires_bag_recheck)
        self.assertFalse(d2d.requires_tsa_recheck)
        self.assertFalse(d2d.crossed_landside)
        self.assertEqual(d2d.boarding_cutoff_min, 15.0)
        self.assertIsNone(d2d.cbp_terminal_id)
        self.assertIn("automated_people_mover", d2d.path_modes)

        i2d_e = router.resolve("E", "B", "I2D")
        self.assertTrue(i2d_e.requires_cbp)
        self.assertEqual(i2d_e.cbp_terminal_id, "A171")
        self.assertTrue(i2d_e.requires_bag_recheck)
        self.assertTrue(i2d_e.requires_tsa_recheck)
        self.assertEqual(i2d_e.boarding_cutoff_min, 15.0)

        d2i_f = router.resolve("B", "F", "D2I")
        self.assertFalse(d2i_f.requires_cbp)
        self.assertEqual(d2i_f.boarding_cutoff_min, 20.0)

        with self.assertRaises(ValueError):
            router.resolve("A", "B", "I2D")  # Concourse A has no CBP

    def test_jfk_stub_landside_transfer_through_same_engine(self) -> None:
        router = AirportRouter.from_json(JFK_STUB_PATH, SCHEMA_PATH)
        self.assertEqual(router.airport_code, "JFK")
        self.assertEqual(router.concourses, ("T1", "T4"))

        # Even on D2D, crossing landside AirTrain must trigger TSA re-check (no CBP, no bag recheck)
        d2d_landside = router.resolve("T4", "T1", "D2D")
        self.assertTrue(d2d_landside.crossed_landside)
        self.assertFalse(d2d_landside.requires_cbp)
        self.assertFalse(d2d_landside.requires_bag_recheck)
        self.assertTrue(d2d_landside.requires_tsa_recheck)
        self.assertIn("landside_train", d2d_landside.path_modes)

        # Same-terminal D2D stays airside (no TSA re-check)
        d2d_same = router.resolve("T4", "T4", "D2D")
        self.assertFalse(d2d_same.crossed_landside)
        self.assertFalse(d2d_same.requires_tsa_recheck)

        # I2D at T1 picks up JFK CBP facility A477
        i2d = router.resolve("T1", "T4", "I2D")
        self.assertTrue(i2d.requires_cbp)
        self.assertEqual(i2d.cbp_terminal_id, "A477")
        self.assertTrue(i2d.requires_bag_recheck)
        self.assertTrue(i2d.requires_tsa_recheck)

        combiner = ProbabilisticRiskCombiner(router)
        out = combiner.combine(
            arrival_concourse="T4",
            departure_concourse="T1",
            transfer_type="D2D",
            scheduled_layover_min=65.0,
            inbound_delay=QuantileTriple(-4.0, 5.0, 22.0),
            outbound_delay=QuantileTriple(-3.0, 2.0, 18.0),
            serving_mode="predep",
        )
        self.assertEqual(out["airport_code"], "JFK")
        self.assertEqual(out["config_version"], "jfk-stub-v1.0.0")
        self.assertTrue(out["crossed_landside"])
        self.assertGreater(out["component_breakdown"]["bag_and_tsa"]["expected_min"], 0.0)
        self.assertEqual(out["component_breakdown"]["cbp_wait"]["expected_min"], 0.0)

    def test_fft_combiner_matches_monte_carlo_d2d_and_i2d(self) -> None:
        router = AirportRouter.from_json(ATL_PATH, SCHEMA_PATH)
        combiner = ProbabilisticRiskCombiner(router)
        rng = np.random.default_rng(701)
        n_mc = 250_000

        # 1) D2D A -> D with credit_factor = 0.5
        in_q = QuantileTriple(-6.0, 4.0, 28.0)
        out_q = QuantileTriple(-4.0, 1.0, 25.0)
        res_d2d = router.resolve("A", "D", "D2D")
        out = combiner.combine(
            arrival_concourse="A",
            departure_concourse="D",
            transfer_type="D2D",
            scheduled_layover_min=48.0,
            inbound_delay=in_q,
            outbound_delay=out_q,
            serving_mode="predep",
            outbound_delay_credit_factor=0.5,
        )
        mc_req = (
            _mc_sample_split_normal(rng, in_q, n_mc, nonneg=False)
            + _mc_sample_split_normal(rng, res_d2d.deplane_min, n_mc, nonneg=True)
            + _mc_sample_split_normal(rng, res_d2d.walk_and_transit_min, n_mc, nonneg=True)
            + res_d2d.boarding_cutoff_min
        )
        mc_out = _mc_sample_split_normal(rng, out_q, n_mc, nonneg=False)
        mc_avail = 48.0 + np.where(mc_out > 0.0, 0.5 * mc_out, mc_out)
        mc_slack = mc_avail - mc_req
        mc_miss = float(np.mean(mc_slack < 0.0))
        self.assertAlmostEqual(out["miss_probability"], mc_miss, delta=0.005)
        self.assertAlmostEqual(out["slack_minutes"]["p50"], float(np.median(mc_slack)), delta=1.0)

        # 2) I2D E -> B with CBP wait and credit_factor = 0.0
        cbp_q = QuantileTriple(2.0, 8.5, 22.0)
        res_i2d = router.resolve("E", "B", "I2D")
        out_i2d = combiner.combine(
            arrival_concourse="E",
            departure_concourse="B",
            transfer_type="I2D",
            scheduled_layover_min=85.0,
            inbound_delay=in_q,
            outbound_delay=out_q,
            cbp_wait=cbp_q,
            serving_mode="postdep",
            outbound_delay_credit_factor=0.0,
        )
        mc_req_i2d = (
            _mc_sample_split_normal(rng, in_q, n_mc, nonneg=False)
            + _mc_sample_split_normal(rng, res_i2d.deplane_min, n_mc, nonneg=True)
            + _mc_sample_split_normal(rng, res_i2d.walk_and_transit_min, n_mc, nonneg=True)
            + _mc_sample_split_normal(rng, res_i2d.cbp_hall_walk_min, n_mc, nonneg=True)
            + _mc_sample_split_normal(rng, cbp_q, n_mc, nonneg=True)
            + _mc_sample_split_normal(rng, res_i2d.baggage_recheck_min, n_mc, nonneg=True)
            + _mc_sample_split_normal(rng, res_i2d.tsa_recheck_min, n_mc, nonneg=True)
            + res_i2d.boarding_cutoff_min
        )
        mc_out_i2d = _mc_sample_split_normal(rng, out_q, n_mc, nonneg=False)
        mc_slack_i2d = (85.0 + np.minimum(0.0, mc_out_i2d)) - mc_req_i2d
        mc_miss_i2d = float(np.mean(mc_slack_i2d < 0.0))
        self.assertAlmostEqual(out_i2d["miss_probability"], mc_miss_i2d, delta=0.005)
        self.assertAlmostEqual(out_i2d["slack_minutes"]["p50"], float(np.median(mc_slack_i2d)), delta=1.0)


if __name__ == "__main__":
    unittest.main()
