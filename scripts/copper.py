"""Plan verified copper pours, isolated-copper cleanup, edge stitching, and GND fallback routes."""
import argparse
import copy
import json
import math
from pathlib import Path

try:
    from .layout import expand, inside, overlaps, pathfind, rect, require, segment, vector
except ImportError:
    from layout import expand, inside, overlaps, pathfind, rect, require, segment, vector


DEFAULT_CLEARANCE_MIL = 10.0
DEFAULT_EDGE_PITCH_MIL = 100.0
DEFAULT_EDGE_INSET_MIL = 50.0
DEFAULT_VIA_DIAMETER_MM = 0.6
DEFAULT_GND_WIDTH_MM = 0.25


def millimeters(mil):
    return mil * 0.0254


def _number(value, name, minimum=0.0):
    require(type(value) in (int, float) and math.isfinite(value) and value > minimum,
            f"{name} 必须为正数")
    return float(value)


def settings(config):
    options = config.get("copper", {})
    require(isinstance(options, dict), "copper 必须是对象")
    allowed = {"clearanceMil", "edgeViaPitchMil", "edgeViaInsetMil", "edgeViaDiameterMm",
               "groundNets", "layers", "powerLayers", "removeIsolatedCopper",
               "groundRouteWidthMm", "groundRouteGridMm", "edgeViaEnabled"}
    require(not set(options) - allowed, "copper 存在未知参数")
    clearance = _number(options.get("clearanceMil", DEFAULT_CLEARANCE_MIL), "copper.clearanceMil")
    pitch = _number(options.get("edgeViaPitchMil", DEFAULT_EDGE_PITCH_MIL), "copper.edgeViaPitchMil")
    inset = _number(options.get("edgeViaInsetMil", DEFAULT_EDGE_INSET_MIL), "copper.edgeViaInsetMil")
    diameter = _number(options.get("edgeViaDiameterMm", DEFAULT_VIA_DIAMETER_MM),
                       "copper.edgeViaDiameterMm")
    width = _number(options.get("groundRouteWidthMm", DEFAULT_GND_WIDTH_MM),
                    "copper.groundRouteWidthMm")
    grid = _number(options.get("groundRouteGridMm", config.get("grid", 0.1)),
                   "copper.groundRouteGridMm")
    layers = options.get("layers", [])
    power_layers = options.get("powerLayers", [])
    ground = options.get("groundNets", config.get("groundNets", ["GND"]))
    require(isinstance(layers, list) and layers and all(isinstance(item, str) and item.strip() for item in layers),
            "copper.layers 必须列出实际电气铜层")
    require(isinstance(power_layers, list) and all(item in layers for item in power_layers),
            "copper.powerLayers 必须是 copper.layers 的子集")
    require(isinstance(ground, list) and ground and all(isinstance(item, str) and item.strip() for item in ground),
            "copper.groundNets 必须列出已确认的地网")
    require(options.get("removeIsolatedCopper", True) is True, "禁止关闭孤铜清理")
    return dict(clearanceMm=millimeters(clearance), clearanceMil=clearance,
                edgeViaPitchMm=millimeters(pitch), edgeViaPitchMil=pitch,
                edgeViaInsetMm=millimeters(inset), edgeViaDiameterMm=diameter,
                groundRouteWidthMm=width, groundRouteGridMm=grid, layers=layers,
                powerLayers=power_layers, groundNets=ground,
                edgeViaEnabled=options.get("edgeViaEnabled", True))


def _board_boundary(snapshot, config):
    boundary = config.get("boundary")
    require(boundary is not None, "铺铜必须有已核实板框 boundary")
    return rect(boundary)


def _part_boxes(snapshot, config):
    boxes = []
    envelopes = config.get("envelopes", {})
    for part in snapshot.get("parts", []):
        if part.get("ref") in envelopes:
            box = [envelopes[part["ref"]][index] + part["xy"][index % 2]
                   for index in range(4)]
            boxes.append(box)
    return boxes


def _keepouts(snapshot, config, clearance):
    blocked = [rect(item) for item in config.get("blocked", [])]
    blocked.extend(_part_boxes(snapshot, config))
    for line in snapshot.get("lines", []):
        blocked.append(segment(vector(line["start"], 2), vector(line["end"], 2), line["width"] / 2))
    for via in snapshot.get("vias", []):
        blocked.append(segment(vector(via["xy"], 2), vector(via["xy"], 2), via["diameter"] / 2))
    return [expand(item, clearance) for item in blocked]


def _isolated(snapshot, ground):
    isolated = []
    for item in snapshot.get("copper", snapshot.get("copperRegions", [])):
        net = item.get("net", "")
        if item.get("connected") is False or not net:
            isolated.append({key: item[key] for key in ("id", "layer", "net", "area") if key in item})
    return isolated


def _edge_points(boundary, inset, pitch):
    left, bottom, right, top = boundary
    require(right - left > 2 * inset and top - bottom > 2 * inset,
            "板框小于边缘地孔内缩距离")
    points = []
    segments = [([left + inset, bottom + inset], [right - inset, bottom + inset]),
                ([right - inset, bottom + inset], [right - inset, top - inset]),
                ([right - inset, top - inset], [left + inset, top - inset]),
                ([left + inset, top - inset], [left + inset, bottom + inset])]
    for start, end in segments:
        length = math.dist(start, end)
        count = max(1, math.floor(length / pitch))
        for index in range(count + 1):
            ratio = index / count
            point = [round(start[axis] + (end[axis] - start[axis]) * ratio, 8) for axis in (0, 1)]
            if not points or point != points[-1]:
                points.append(point)
    return points


def _valid_edge_points(points, keepouts, boundary, inset, diameter):
    result = []
    clearance = diameter / 2
    for point in points:
        body = segment(point, point, clearance)
        if not inside(body, boundary):
            continue
        if any(overlaps(body, item) for item in keepouts):
            continue
        if any(math.dist(point, old) < diameter + 1e-7 for old in result):
            continue
        result.append(point)
    return result


def _flight_points(record):
    if not isinstance(record, dict):
        return None
    start = record.get("from", record.get("start"))
    end = record.get("to", record.get("end"))
    if isinstance(start, dict):
        start = start.get("xy")
    if isinstance(end, dict):
        end = end.get("xy")
    if (isinstance(start, list) and isinstance(end, list) and len(start) == len(end) == 2
            and all(type(value) in (int, float) and math.isfinite(value) for value in start + end)):
        return list(map(float, start)), list(map(float, end))
    return None


def plan(snapshot, config, approval=None, copper_readback=None):
    require(snapshot.get("unit") == "mm", "铺铜快照必须使用 mm")
    require(config.get("geometryVerified") is True and config.get("board") == snapshot.get("board")
            and config.get("revision") == snapshot.get("revision"), "铺铜版本或几何未核实")
    require(isinstance(approval, dict) and approval.get("approved") is True
            and isinstance(approval.get("layoutId"), str) and approval["layoutId"].strip(),
            "铺铜前必须取得当前布局的明确确认")
    options = settings(config)
    boundary = _board_boundary(snapshot, config)
    keepouts = _keepouts(snapshot, config, options["clearanceMm"])
    isolated = _isolated(snapshot, options["groundNets"])
    layers = []
    for layer in options["layers"]:
        layers.append({"layer": layer, "net": options["groundNets"][0],
                       "mode": "power-first-then-ground" if layer in options["powerLayers"] else "ground",
                       "boundary": boundary, "clearanceMm": options["clearanceMm"],
                       "keepouts": keepouts})
    edge_vias = []
    if options["edgeViaEnabled"]:
        edge_vias = [{"xy": point, "net": options["groundNets"][0],
                      "diameter": options["edgeViaDiameterMm"], "reason": "edge stitching"}
                     for point in _valid_edge_points(
                         _edge_points(boundary, options["edgeViaInsetMm"], options["edgeViaPitchMm"]),
                         keepouts, boundary, options["edgeViaInsetMm"], options["edgeViaDiameterMm"])]
    flights = []
    ground_routes = []
    readback_available = isinstance(copper_readback, dict)
    if readback_available:
        records = copper_readback.get("unconnected", copper_readback.get("flights", []))
        for record in records:
            if record.get("net") not in options["groundNets"]:
                continue
            points = _flight_points(record)
            if not points:
                flights.append({"record": record, "reason": "GND 飞线端点坐标缺失"})
                continue
            start, end = points
            route_points = pathfind(start, end, options["groundRouteGridMm"],
                                    options["clearanceMm"] + options["groundRouteWidthMm"] / 2,
                                    boundary, keepouts)
            if not route_points:
                flights.append({"record": record, "reason": "铺铜后仍有 GND 飞线且无合法兜底路径"})
                continue
            ground_routes.append({"net": record["net"], "from": record.get("from", start),
                                  "to": record.get("to", end), "width": options["groundRouteWidthMm"],
                                  "layer": "TOP", "points": route_points,
                                  "reason": "铺铜回读后 GND 飞线兜底"})
    return {"baseline": snapshot, "approval": approval, "copper": layers,
            "clearanceMm": options["clearanceMm"], "clearanceMil": options["clearanceMil"],
            "isolatedCopperRemoved": isolated, "edgeVias": edge_vias,
            "edgeViaPitchMm": options["edgeViaPitchMm"], "edgeViaPitchMil": options["edgeViaPitchMil"],
            "groundFlightsAfterPour": flights, "groundRoutes": ground_routes,
            "readbackRequired": not readback_available, "state": "stop_for_copper_review"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("constraints", type=Path)
    parser.add_argument("--approval", type=Path, required=True)
    parser.add_argument("--copper-readback", type=Path)
    parser.add_argument("-o", type=Path, required=True)
    args = parser.parse_args()
    try:
        snapshot = json.loads(args.snapshot.read_text(encoding="utf-8-sig"))
        config = json.loads(args.constraints.read_text(encoding="utf-8-sig"))
        approval = json.loads(args.approval.read_text(encoding="utf-8-sig"))
        readback = json.loads(args.copper_readback.read_text(encoding="utf-8-sig")) if args.copper_readback else None
        result = plan(snapshot, config, approval, readback)
        args.o.write_text(json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2), encoding="utf-8")
        print(f"铺铜层 {len(result['copper'])}，孤铜 {len(result['isolatedCopperRemoved'])}，边缘地孔 {len(result['edgeVias'])}，GND兜底线 {len(result['groundRoutes'])}")
    except (ValueError, KeyError, TypeError, OSError, OverflowError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
