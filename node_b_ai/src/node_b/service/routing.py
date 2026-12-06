"""Airport-agnostic config loader, validator, and shortest-path transfer router."""

from __future__ import annotations

import heapq
import json
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any


VALID_TRANSFER_TYPES = ("D2D", "D2I", "I2D", "I2I")
VALID_MODES = ("walk", "automated_people_mover", "bus", "landside_train")
VALID_ZONES = ("airside", "landside")
VALID_TIERS = ("LOW", "MODERATE", "HIGH", "CRITICAL")


@dataclass(frozen=True)
class QuantileTriple:
    p10: float
    p50: float
    p90: float

    def __post_init__(self) -> None:
        ordered = sorted((float(self.p10), float(self.p50), float(self.p90)))
        object.__setattr__(self, "p10", ordered[0])
        object.__setattr__(self, "p50", ordered[1])
        object.__setattr__(self, "p90", ordered[2])

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "QuantileTriple":
        return cls(p10=float(data["p10"]), p50=float(data["p50"]), p90=float(data["p90"]))

    def to_dict(self) -> dict[str, float]:
        return {"p10": round(self.p10, 4), "p50": round(self.p50, 4), "p90": round(self.p90, 4)}


@dataclass(frozen=True)
class ResolvedTransfer:
    airport_code: str
    config_version: str
    arrival_concourse: str
    departure_concourse: str
    transfer_type: str
    path_nodes: tuple[str, ...]
    path_modes: tuple[str, ...]
    crossed_landside: bool
    requires_cbp: bool
    cbp_terminal_id: str | None
    requires_bag_recheck: bool
    requires_tsa_recheck: bool
    walk_and_transit_min: QuantileTriple
    deplane_min: QuantileTriple
    cbp_hall_walk_min: QuantileTriple
    baggage_recheck_min: QuantileTriple
    tsa_recheck_min: QuantileTriple
    boarding_cutoff_min: float


def _check_triple(obj: Any, label: str) -> None:
    if not isinstance(obj, dict) or set(obj) != {"p10", "p50", "p90"}:
        raise ValueError(f"{label} must have exact keys p10, p50, p90")
    vals = [obj["p10"], obj["p50"], obj["p90"]]
    if not all(isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0 for v in vals):
        raise ValueError(f"{label} values must be nonnegative numbers")
    if not (vals[0] <= vals[1] <= vals[2]):
        raise ValueError(f"{label} must satisfy p10 <= p50 <= p90: {vals}")


def validate_airport_config(config: dict[str, Any], schema_path: Path | None = None) -> None:
    if schema_path is not None:
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        required = set(schema["required"])
    else:
        required = {
            "schema_version", "config_version", "airport_code", "airport_name",
            "time_zone", "default_transfer_type", "walk_speed_m_per_min",
            "same_node_walk_min", "nodes", "edges", "operational_stages",
            "transfer_types", "risk_policy",
        }
    if not isinstance(config, dict) or not required.issubset(config):
        raise ValueError(f"Airport config missing required top-level fields: {sorted(required - set(config or {}))}")
    if set(config) - required:
        raise ValueError(f"Airport config contains unexpected top-level fields: {sorted(set(config) - required)}")
    if config["schema_version"] != "1.0.0":
        raise ValueError(f"Unsupported schema_version: {config['schema_version']!r}")
    code = config["airport_code"]
    if not isinstance(code, str) or len(code) != 3 or not code.isalpha() or not code.isupper():
        raise ValueError(f"Invalid airport_code: {code!r}")
    if config["default_transfer_type"] not in VALID_TRANSFER_TYPES:
        raise ValueError(f"Invalid default_transfer_type: {config['default_transfer_type']!r}")
    if not isinstance(config["walk_speed_m_per_min"], (int, float)) or config["walk_speed_m_per_min"] <= 0:
        raise ValueError("walk_speed_m_per_min must be > 0")
    _check_triple(config["same_node_walk_min"], "same_node_walk_min")

    node_ids: set[str] = set()
    for node in config["nodes"]:
        if set(node) != {"id", "name", "node_type", "zone", "has_cbp", "cbp_terminal_id"}:
            raise ValueError(f"Invalid node fields: {node}")
        if node["id"] in node_ids:
            raise ValueError(f"Duplicate node id: {node['id']}")
        if node["node_type"] not in ("concourse", "transit_station"):
            raise ValueError(f"Invalid node_type: {node['node_type']}")
        if node["zone"] not in VALID_ZONES:
            raise ValueError(f"Invalid node zone: {node['zone']}")
        if not isinstance(node["has_cbp"], bool):
            raise ValueError(f"has_cbp must be bool: {node['id']}")
        node_ids.add(node["id"])

    for edge in config["edges"]:
        if set(edge) != {"from", "to", "mode", "zone", "distance_m", "ride_min", "wait_min", "walk_buffer_min"}:
            raise ValueError(f"Invalid edge fields: {edge}")
        if edge["from"] not in node_ids or edge["to"] not in node_ids:
            raise ValueError(f"Edge references unknown node: {edge['from']} -> {edge['to']}")
        if edge["mode"] not in VALID_MODES:
            raise ValueError(f"Invalid edge mode: {edge['mode']}")
        if edge["zone"] not in VALID_ZONES:
            raise ValueError(f"Invalid edge zone: {edge['zone']}")
        if edge["distance_m"] < 0 or edge["ride_min"] < 0:
            raise ValueError(f"Negative edge distance_m or ride_min: {edge}")
        _check_triple(edge["wait_min"], f"edge {edge['from']}->{edge['to']} wait_min")
        _check_triple(edge["walk_buffer_min"], f"edge {edge['from']}->{edge['to']} walk_buffer_min")

    stages = config["operational_stages"]
    if set(stages) != {"deplane_min", "cbp_hall_walk_min", "baggage_recheck_min", "tsa_recheck_min", "boarding_cutoff_min"}:
        raise ValueError("Invalid operational_stages fields")
    for name in ("deplane_min", "cbp_hall_walk_min", "baggage_recheck_min", "tsa_recheck_min"):
        _check_triple(stages[name], f"operational_stages.{name}")
    cutoffs = stages["boarding_cutoff_min"]
    if set(cutoffs) != {"domestic", "international"} or cutoffs["domestic"] < 0 or cutoffs["international"] < 0:
        raise ValueError("Invalid boarding_cutoff_min")

    ttypes = config["transfer_types"]
    if set(ttypes) != set(VALID_TRANSFER_TYPES):
        raise ValueError("transfer_types must define D2D, D2I, I2D, I2I")
    for ttype, rule in ttypes.items():
        if set(rule) != {"requires_cbp", "requires_bag_recheck", "requires_tsa_recheck", "outbound_scope"}:
            raise ValueError(f"Invalid transfer rule for {ttype}")
        if rule["outbound_scope"] not in ("domestic", "international"):
            raise ValueError(f"Invalid outbound_scope for {ttype}")

    policy = config["risk_policy"]
    if set(policy) != {"outbound_delay_credit_factor", "risk_tiers"}:
        raise ValueError("Invalid risk_policy fields")
    if not (0.0 <= policy["outbound_delay_credit_factor"] <= 1.0):
        raise ValueError("outbound_delay_credit_factor must be in [0, 1]")
    tiers = policy["risk_tiers"]
    if [t["name"] for t in tiers] != list(VALID_TIERS):
        raise ValueError("risk_tiers must be ordered LOW, MODERATE, HIGH, CRITICAL")
    thresholds = [t["min_prob_inclusive"] for t in tiers]
    if thresholds[0] != 0.0 or thresholds != sorted(thresholds) or len(set(thresholds)) != len(thresholds):
        raise ValueError(f"Invalid risk_tiers thresholds: {thresholds}")


class AirportRouter:
    """Config-driven shortest-path concourse router and transfer rule resolver."""

    def __init__(self, config: dict[str, Any], schema_path: Path | None = None) -> None:
        validate_airport_config(config, schema_path=schema_path)
        self.config = config
        self.airport_code: str = config["airport_code"]
        self.config_version: str = config["config_version"]
        self.time_zone: str = config["time_zone"]
        self.walk_speed: float = float(config["walk_speed_m_per_min"])
        self.same_node_walk = QuantileTriple.from_dict(config["same_node_walk_min"])
        self.nodes: dict[str, dict[str, Any]] = {n["id"]: n for n in config["nodes"]}
        self.concourses: tuple[str, ...] = tuple(
            n["id"] for n in config["nodes"] if n["node_type"] == "concourse"
        )
        self.adj: dict[str, list[dict[str, Any]]] = {nid: [] for nid in self.nodes}
        for edge in config["edges"]:
            self.adj[edge["from"]].append(edge)

        stages = config["operational_stages"]
        self.deplane_min = QuantileTriple.from_dict(stages["deplane_min"])
        self.cbp_hall_walk_min = QuantileTriple.from_dict(stages["cbp_hall_walk_min"])
        self.baggage_recheck_min = QuantileTriple.from_dict(stages["baggage_recheck_min"])
        self.tsa_recheck_min = QuantileTriple.from_dict(stages["tsa_recheck_min"])
        self.boarding_cutoffs = {
            k: float(v) for k, v in stages["boarding_cutoff_min"].items()
        }
        self.transfer_rules: dict[str, dict[str, Any]] = config["transfer_types"]
        self.default_transfer_type: str = config["default_transfer_type"]
        self.default_credit_factor: float = float(config["risk_policy"]["outbound_delay_credit_factor"])
        self.risk_tiers: tuple[tuple[str, float], ...] = tuple(
            (item["name"], float(item["min_prob_inclusive"]))
            for item in reversed(config["risk_policy"]["risk_tiers"])
        )
        self._path_cache: dict[tuple[str, str], tuple[tuple[str, ...], tuple[str, ...], bool, QuantileTriple]] = {}
        self._precompute_routes()

    @classmethod
    def from_json(cls, config_path: Path | str, schema_path: Path | str | None = None) -> "AirportRouter":
        cfg_path = Path(config_path)
        sch_path = Path(schema_path) if schema_path is not None else None
        config = json.loads(cfg_path.read_text(encoding="utf-8"))
        return cls(config, schema_path=sch_path)

    def _edge_median_cost(self, edge: dict[str, Any]) -> float:
        walk_min = float(edge["distance_m"]) / self.walk_speed
        return walk_min + float(edge["ride_min"]) + float(edge["wait_min"]["p50"]) + float(edge["walk_buffer_min"]["p50"])

    def _combine_edges(self, edges: list[dict[str, Any]]) -> tuple[bool, QuantileTriple]:
        det_min = 0.0
        med_unc = 0.0
        var_left = 0.0
        var_right = 0.0
        crossed_landside = False
        for edge in edges:
            if edge["zone"] == "landside":
                crossed_landside = True
            det_min += float(edge["distance_m"]) / self.walk_speed + float(edge["ride_min"])
            for field in ("wait_min", "walk_buffer_min"):
                tri = edge[field]
                p10, p50, p90 = float(tri["p10"]), float(tri["p50"]), float(tri["p90"])
                med_unc += p50
                var_left += (p50 - p10) ** 2
                var_right += (p90 - p50) ** 2
        total_p50 = det_min + med_unc
        total_p10 = max(0.0, total_p50 - math.sqrt(var_left))
        total_p90 = total_p50 + math.sqrt(var_right)
        return crossed_landside, QuantileTriple(p10=total_p10, p50=total_p50, p90=total_p90)

    def _dijkstra(self, src: str, dst: str) -> tuple[tuple[str, ...], tuple[str, ...], bool, QuantileTriple]:
        if src == dst:
            node_landside = self.nodes[src]["zone"] == "landside"
            return (src,), ("walk",), node_landside, self.same_node_walk
        dist: dict[str, float] = {src: 0.0}
        prev: dict[str, tuple[str, dict[str, Any]]] = {}
        heap: list[tuple[float, str]] = [(0.0, src)]
        while heap:
            cost, u = heapq.heappop(heap)
            if u == dst:
                break
            if cost > dist.get(u, math.inf):
                continue
            for edge in self.adj[u]:
                v = edge["to"]
                ncost = cost + self._edge_median_cost(edge)
                if ncost < dist.get(v, math.inf):
                    dist[v] = ncost
                    prev[v] = (u, edge)
                    heapq.heappush(heap, (ncost, v))
        if dst not in prev:
            raise ValueError(f"No path from {src!r} to {dst!r} in {self.airport_code}")
        nodes_rev = [dst]
        edges_rev: list[dict[str, Any]] = []
        cur = dst
        while cur != src:
            parent, edge = prev[cur]
            edges_rev.append(edge)
            nodes_rev.append(parent)
            cur = parent
        edges = list(reversed(edges_rev))
        path_nodes = tuple(reversed(nodes_rev))
        path_modes = tuple(edge["mode"] for edge in edges)
        crossed_landside, triple = self._combine_edges(edges)
        return path_nodes, path_modes, crossed_landside, triple

    def _precompute_routes(self) -> None:
        for src in self.concourses:
            for dst in self.concourses:
                self._path_cache[(src, dst)] = self._dijkstra(src, dst)

    def classify_tier(self, miss_probability: float) -> str:
        for name, threshold in self.risk_tiers:
            if miss_probability >= threshold:
                return name
        return self.risk_tiers[-1][0]

    def resolve(
        self,
        arrival_concourse: str,
        departure_concourse: str,
        transfer_type: str | None = None,
    ) -> ResolvedTransfer:
        if arrival_concourse not in self.nodes or self.nodes[arrival_concourse]["node_type"] != "concourse":
            raise ValueError(f"Unknown arrival concourse {arrival_concourse!r} for {self.airport_code}")
        if departure_concourse not in self.nodes or self.nodes[departure_concourse]["node_type"] != "concourse":
            raise ValueError(f"Unknown departure concourse {departure_concourse!r} for {self.airport_code}")
        ttype = transfer_type or self.default_transfer_type
        if ttype not in self.transfer_rules:
            raise ValueError(f"Unknown transfer_type {ttype!r}")

        rule = self.transfer_rules[ttype]
        path_nodes, path_modes, crossed_landside, walk_triple = self._path_cache[(arrival_concourse, departure_concourse)]
        requires_cbp = bool(rule["requires_cbp"])
        arr_node = self.nodes[arrival_concourse]
        cbp_terminal_id = arr_node["cbp_terminal_id"] if requires_cbp else None
        if requires_cbp and (not arr_node["has_cbp"] or not cbp_terminal_id):
            raise ValueError(
                f"Arrival concourse {arrival_concourse!r} at {self.airport_code} has no CBP facility for {ttype}"
            )

        requires_bag = bool(rule["requires_bag_recheck"])
        requires_tsa = bool(rule["requires_tsa_recheck"]) or crossed_landside
        cutoff = self.boarding_cutoffs[rule["outbound_scope"]]

        return ResolvedTransfer(
            airport_code=self.airport_code,
            config_version=self.config_version,
            arrival_concourse=arrival_concourse,
            departure_concourse=departure_concourse,
            transfer_type=ttype,
            path_nodes=path_nodes,
            path_modes=path_modes,
            crossed_landside=crossed_landside,
            requires_cbp=requires_cbp,
            cbp_terminal_id=cbp_terminal_id,
            requires_bag_recheck=requires_bag,
            requires_tsa_recheck=requires_tsa,
            walk_and_transit_min=walk_triple,
            deplane_min=self.deplane_min,
            cbp_hall_walk_min=self.cbp_hall_walk_min if requires_cbp else QuantileTriple(0.0, 0.0, 0.0),
            baggage_recheck_min=self.baggage_recheck_min if requires_bag else QuantileTriple(0.0, 0.0, 0.0),
            tsa_recheck_min=self.tsa_recheck_min if requires_tsa else QuantileTriple(0.0, 0.0, 0.0),
            boarding_cutoff_min=cutoff,
        )
