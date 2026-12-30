"""Hybrid PCB placement and guarded single-layer routing in mm."""
import argparse
import copy
import heapq
import hashlib
import json
import math
from pathlib import Path

if __package__:
    from . import placement_search
else:
    import placement_search


def require(condition, message):
    if not condition:
        raise ValueError(message)


def vector(value, length):
    require(isinstance(value, list) and len(value) == length and all(
        type(item) in (int, float) and math.isfinite(item) for item in value
    ), f"坐标或尺寸无效 {value}")
    return value


def rect(value):
    left, bottom, right, top = vector(value, 4)
    require(left < right and bottom < top, "矩形边界错误")
    return value


def expand(box, margin):
    left, bottom, right, top = box
    return [left - margin, bottom - margin, right + margin, top + margin]


def inside(box, boundary):
    return all(box[index] >= boundary[index] and box[index+2] <= boundary[index+2]
               for index in (0, 1))


def overlaps(first, second):
    return all(first[index] <= second[index+2] and second[index] <= first[index+2]
               for index in (0, 1))


def translate(box, point):
    return [value + point[index % 2] for index, value in enumerate(box)]


def segment(first, second, radius):
    return expand([*map(min, first, second), *map(max, first, second)], radius)


def pinmap(parts):
    pins = {}
    for part in parts:
        for pad in part["pads"]:
            name = part["ref"] + "." + pad["pin"]
            require(name not in pins, "重复焊盘 " + name)
            vector(pad["xy"], 2)
            pins[name] = (part["ref"], pad["net"], pad["xy"])
    return pins


def pathfind(start, goal, grid, margin, boundary, obstacles):
    limit = expand(boundary, -margin)
    columns, rows = (round((goal[axis] - start[axis]) / grid) for axis in (0, 1))
    end = columns, rows

    def location(cell):
        return [start[axis] + grid * cell[axis] for axis in (0, 1)]

    if math.dist(location(end), goal) > 1e-7 or end == (0, 0):
        return None
    straight = 10**9
    diagonal = round(math.sqrt(2) * straight)
    initial = ((0, 0), (0, 0))
    queue = [(0, 0, 0, initial)]
    cost = {initial: (0, 0)}
    previous = {initial: None}
    while queue and len(previous) <= 100000:
        _, bends, distance, state = heapq.heappop(queue)
        cell, incoming = state
        if (distance, bends) > cost[state]:
            continue
        if cell == end:
            chain = []
            while state is not None:
                chain.append(state[0])
                state = previous[state]
            chain.reverse()
            corners = [start]
            for index in range(1, len(chain) - 1):
                if any(chain[index-1][axis] + chain[index+1][axis] != 2 * chain[index][axis]
                       for axis in (0, 1)):
                    corners.append(location(chain[index]))
            return corners + [goal]
        for delta in ((1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (-1, 1), (1, -1), (-1, -1)):
            neighbor = cell[0] + delta[0], cell[1] + delta[1]
            next_state = neighbor, delta
            length = distance + (diagonal if all(delta) else straight)
            turns = bends + int(state != initial and incoming != delta)
            if (length, turns) >= cost.get(next_state, (math.inf, math.inf)):
                continue
            box = segment(location(cell), location(neighbor), 0)
            if not inside(box, limit) or any(overlaps(box, item) for item in obstacles):
                continue
            cost[next_state] = length, turns
            previous[next_state] = state
            major, minor = sorted((abs(neighbor[axis] - end[axis]) for axis in (0, 1)), reverse=True)
            remaining = (major - minor) * straight + minor * diagonal
            heapq.heappush(queue, (length + remaining, turns, length, next_state))
    return None


def compact_offsets(names, boxes, axis, gap, alignment):
    along = 0 if axis == "x" else 1
    across = 1 - along
    offsets = []
    end = None
    for name in names:
        box = boxes[name]
        point = [0.0, 0.0]
        point[along] = 0.0 if end is None else end + gap - box[along]
        end = point[along] + box[along+2]
        edges = (box[across], box[across+2])
        datum = {"center": sum(edges)/2, "min": edges[0], "max": edges[1]}[alignment]
        if not offsets:
            first = datum
        point[across] = first - datum
        offsets.append(point)
    return offsets


def check_rows(rows, parts, pins):
    problems = []
    for row in rows:
        previous = None
        first = None
        for item in row["items"]:
            name, source, anchor = item["ref"], item["source"], item["anchor"]
            if name not in parts or source not in pins or anchor not in pins:
                problems.append((name, "缺少阻容或锚点回读"))
                continue
            part = parts[name]
            if part.get("rotation") != item.get("rotation", row["rotation"]) or part.get("side") != item.get("side", "TOP"):
                problems.append((name, "同排朝向或所在面异常"))
            if not pins[source][1] or pins[source][1] != pins[anchor][1]:
                problems.append((name, "阻容与锚点网络不符"))
            distance = math.dist(pins[source][2], pins[anchor][2])
            if distance > item["maxMm"] + 1e-7:
                problems.append((name, f"距 {anchor} {distance:.4f} mm，超过 {item['maxMm']} mm"))
            if "returnPair" in item:
                start, end, limit = item["returnPair"]
                if (start not in pins or end not in pins or pins[start][1] != item["returnNet"]
                        or pins[end][1] != item["returnNet"]):
                    problems.append((name, "回流焊盘缺失或地网变化"))
                elif math.dist(pins[start][2], pins[end][2]) > limit + 1e-7:
                    problems.append((name, f"回流焊盘距 {end} 超过 {limit} mm"))
            xy = vector(part["xy"], 2)
            if first is None:
                first = xy
            along = 0 if row["axis"] == "x" else 1
            across = 1 - along
            deviation = xy[across] - first[across] - item["offset"][across]
            if abs(deviation) > 0.0001:
                problems.append((name, f"未对齐，偏移 {deviation:.5f} mm"))
            if previous is not None:
                clearance = xy[along] + item["box"][along] - previous
                target_gap = item.get("targetGap", row["gap"])
                if clearance < row["gap"] - 1e-7 or abs(clearance - target_gap) > 0.0001:
                    problems.append((name, f"相邻净距 {clearance:.5f} mm，目标 {target_gap:.5f} mm"))
            previous = xy[along] + item["box"][along+2]
    return problems


def wire_distance(start, end):
    dx, dy = abs(end[0] - start[0]), abs(end[1] - start[1])
    return max(dx, dy) + (math.sqrt(2) - 1) * min(dx, dy)


def net_length(keys, point):
    if len(keys) == 2:
        return wire_distance(point(keys[0]), point(keys[1]))
    coords = [point(key) for key in keys]
    if len(keys) > 16:
        return sum(max(axis) - min(axis) for axis in zip(*coords))
    nearest = {index: wire_distance(coords[0], coords[index]) for index in range(1, len(coords))}
    total = 0.0
    while nearest:
        found = min(nearest, key=nearest.get)
        total += nearest.pop(found)
        for index, distance in nearest.items():
            nearest[index] = min(distance, wire_distance(coords[found], coords[index]))
    return total


def network_index(pins):
    nets, unnamed = {}, []
    for key, (_, net, _) in sorted(pins.items()):
        if not net or not net.strip():
            unnamed.append(key)
        else:
            nets.setdefault(net, []).append(key)
    singles = {net: keys[0] for net, keys in nets.items() if len(keys) == 1}
    connected = {net: keys for net, keys in nets.items() if len(keys) >= 2}
    coverage = {"totalPads": len(pins), "scoredPads": sum(map(len, connected.values())),
                "unnamedPads": unnamed, "singlePadNets": singles,
                "scoredNets": {net: {"pads": len(keys), "model":
                    "octile" if len(keys) == 2 else "MST" if len(keys) <= 16 else "HPWL"}
                    for net, keys in connected.items()}}
    return connected, coverage


def turn_point(point, degrees):
    horizontal, vertical = point
    return {0: [horizontal, vertical], 90: [-vertical, horizontal],
            180: [-horizontal, -vertical], 270: [vertical, -horizontal]}[degrees % 360]


def turn_box(box, degrees):
    corners = [turn_point([horizontal, vertical], degrees)
               for horizontal in (box[0], box[2]) for vertical in (box[1], box[3])]
    return [*map(min, zip(*corners)), *map(max, zip(*corners))]


def angles_for(part, constraints, copper, sign):
    angle = part.get("rotation")
    attached = any(pad["net"] in copper for pad in part["pads"])
    if part["locked"] is not False or constraints.get("fixed") or attached:
        return [angle], "锁定、结构固定或已布铜"
    if part["side"] not in ("TOP", "BOTTOM") or not part["pads"]:
        return [angle], "所在面或焊盘未核实"
    if type(angle) not in (int, float) or angle not in (0, 90, 180, 270):
        return [angle], "缺少角度或非直角"
    permitted = constraints.get("allowedRotations", [0, 90, 180, 270])
    require(isinstance(permitted, list) and angle in permitted and
            all(type(value) in (float, int) and value in (0, 90, 180, 270)
                for value in permitted), "允许角度需包含当前方向和合法直角")
    options = [value for value in dict.fromkeys([angle, *permitted])
               if sign or (value - angle) % 180 == 0]
    return options, ""


def orientations(options, current):
    from itertools import product

    if math.prod(map(len, options)) <= 64:
        yield from product(*options)
        return
    trials = [current]
    for angle in (0, 90, 180, 270):
        trials.append(tuple(angle if angle in values else old
                            for values, old in zip(options, current)))
    for index, values in enumerate(options):
        for value in values:
            trials.append(current[:index] + (value,) + current[index+1:])
    yield from dict.fromkeys(trials)


def candidate_origins(region, grid, initial, limits):
    starts = [math.ceil((limits[index] - region[index]) / grid - 1e-9) for index in (0, 1)]
    stops = [math.floor((limits[index+2] - region[index]) / grid + 1e-9) for index in (0, 1)]
    require(math.prod(max(0, last - first + 1) for first, last in zip(starts, stops)) <= 100000,
            "请缩小候选区或放大步长")
    if inside(initial + initial, region):
        yield initial
    for column in range(starts[0], stops[0]+1):
        for line in range(starts[1], stops[1]+1):
            yield [region[0] + column * grid, region[1] + line * grid]


def relocation_origins(zone, grid, initial, vacancies, box, obstacles, gap):
    for point in vacancies:
        if inside(point + point, zone):
            yield point
    counts = [(zone[axis+2] - zone[axis]) / grid for axis in (0, 1)]
    stride = max(1, math.ceil(math.sqrt((counts[0]+1) * (counts[1]+1) / 4096)),
                 math.ceil(max(counts) / 4096))
    yield from candidate_origins(zone, grid * stride, initial, zone)
    for block in obstacles:
        for axis in (0, 1):
            for edge in (block[axis] - gap - box[axis+2], block[axis+2] + gap - box[axis]):
                step = (edge - zone[axis]) / grid
                for index in (math.ceil(step)-1, math.floor(step)+1):
                    point = initial.copy()
                    point[axis] = zone[axis] + index * grid
                    if inside(point + point, zone):
                        yield point


def flow_metrics(flows, point):
    def turn(first, second, third):
        return ((second[0] - first[0]) * (third[1] - first[1])
                - (second[1] - first[1]) * (third[0] - first[0]))

    crossings = 0
    reversals = 0
    length = 0.0
    segments = []
    for net, source, target, direction in flows:
        start, end = point(source), point(target)
        length += math.dist(start, end)
        if direction and sum((end[axis] - start[axis]) * direction[axis]
                             for axis in (0, 1)) < -1e-8:
            reversals += 1
        for previous_net, left, right in segments:
            if (net != previous_net and turn(left, right, start) * turn(left, right, end) < 0
                    and turn(start, end, left) * turn(start, end, right) < 0):
                crossings += 1
        segments.append((net, start, end))
    return crossings, reversals, length


def layout_id(snapshot, config):
    parts = []
    for part in snapshot["parts"]:
        pads = sorted(part["pads"], key=lambda pad: pad["pin"])
        parts.append(dict(part, pads=pads))
    context = {key: config[key] for key in ("boundary", "blocked", "modules", "power", "envelopes", "gap")}
    context.update(groundNets=config.get("groundNets", []), devices=config.get("devices", {}),
                   bottomRotationSign=config.get("bottomRotationSign"), rotationSign=config.get("rotationSign"), grid=config["grid"], padBoxes=config.get("padBoxes", {}))
    context["rearrangeExisting"] = config.get("rearrangeExisting", True)
    context["optimization"] = config.get("optimization", {})
    context["flows"] = config.get("flows", [])
    context["existingNets"] = sorted({net for net in config["existingNets"] if net})
    for key in ("lines", "vias"):
        context[key] = sorted(snapshot.get(key, []), key=lambda item: json.dumps(item, sort_keys=True))
    record = [snapshot["board"], snapshot["revision"], sorted(parts, key=lambda part: part["ref"]), context]
    encoded = json.dumps(record, sort_keys=True, allow_nan=False).encode()
    return hashlib.sha256(encoded).hexdigest()


def check_power(config):
    power = config["power"]
    require(isinstance(power, dict) and isinstance(power.get("paths"), list),
            "请向用户核对大电流路径与铺铜范围")
    if not power["paths"]:
        require(power.get("notApplicable") is True and isinstance(power.get("reason"), str)
                and power["reason"].strip()
                and all(module["kind"] != "power" for module in config["modules"]),
                "需确认电源路径、电流与铜区，或说明不涉及电源的依据")
    for path in power["paths"]:
        continuous, peak = vector([path.get("continuousA"), path.get("peakA")], 2)
        require(peak >= continuous >= 0 and peak > 0 and path["confirmed"] is True
                and all(isinstance(path.get(key), str) and path[key].strip() not in
                        ("", "待确认", "未知", "?", "待定", "TODO")
                        for key in ("net", "segment", "returnPath", "copper", "evidence")),
                "请向用户确认电源起止点、连续/峰值电流、返回路径和铺铜策略")
    for module in config["modules"]:
        if module["kind"] == "power":
            require(any(path.get("core") == module["core"] for path in power["paths"]),
                    "缺少电源模块核实记录 " + module["core"])


def plan(snapshot, config, approval=None):
    require(snapshot["unit"] == "mm" and snapshot["board"] and snapshot["revision"],
            "需要毫米快照、板标识和版本")
    require(config["geometryVerified"] is True and config["board"] == snapshot["board"]
            and config["revision"] == snapshot["revision"], "几何未核实或板版本不符")
    stage = config["stage"]
    require(stage in ("placement", "routing"), "请选择布局或布线阶段")
    require(isinstance(config["modules"], list) and config["modules"], "缺少模块归属")
    require(isinstance(config["route"], list) and "place" not in config, "请改用分模块排布")
    rearrange = config.get("rearrangeExisting", True)
    require(type(rearrange) is bool, "rearrangeExisting 必须是布尔值")
    routing = stage == "routing"
    require(routing == bool(config["route"]), "布局与布线必须分批，布局阶段 route 为空")
    require("power" in config, "请先向用户核实大电流路径、电流和铺铜范围")
    check_power(config)
    identity = layout_id(snapshot, config)
    if routing:
        require(isinstance(approval, dict) and approval.get("approved") is True
                and approval.get("layoutId") == identity and isinstance(approval.get("userReply"), str)
                and approval["userReply"].strip() not in ("", "待确认", "继续", "TODO"),
                "停止。需用户明确确认当前布局，变更后必须重新确认")
    boundary = rect(config["boundary"])
    grid, gap = vector([config["grid"], config["gap"]], 2)
    require(grid > 0 and gap > 0, "步长、间距必须为正")
    obstacles = [rect(item) for item in config["blocked"]]
    parts = {part["ref"]: part for part in snapshot["parts"]}
    require(len(parts) == len(snapshot["parts"]) and parts and all(parts), "位号不唯一或为空")
    pins = pinmap(parts.values())
    positions = {name: vector(part["xy"], 2) for name, part in parts.items()}
    boxes = {name: rect(config["envelopes"][name]) for name in parts}
    moves, routes, unresolved = [], [], []
    copper = set(config["existingNets"]) - {"", None}
    for via in snapshot.get("vias", []):
        diameter = vector([via["diameter"]], 1)[0]
        require(diameter > 0, "孔盘尺寸错误")
        center = vector(via["xy"], 2)
        obstacles.append(segment(center, center, diameter/2))
        if via["net"]:
            copper.add(via["net"])
    for line in snapshot["lines"]:
        width = vector([line["width"]], 1)[0]
        require(width > 0, "线宽错误")
        obstacles.append(segment(vector(line["start"], 2), vector(line["end"], 2), width/2))
        if line["net"]:
            copper.add(line["net"])

    def pad_location(key):
        owner, _, point = pins[key]
        return [point[axis] + (positions[owner][axis] - parts[owner]["xy"][axis])
                for axis in (0, 1)]

    def body(name):
        return translate(boxes[name], positions[name])

    aliases = config.get("groundNets", [])
    require(isinstance(aliases, list) and all(isinstance(net, str) and net.strip() for net in aliases),
            "groundNets 必须为已确认的地网名列表")
    ground = {net for _, net, _ in pins.values() if net and net.upper() == "GND"} | set(aliases)
    flows = []
    for flow in config.get("flows", []):
        source, target = flow["from"], flow["to"]
        net = pins[source][1]
        require(source != target and net and net == pins[target][1], "流向段必须连接同网焊盘")
        if net in ground:
            continue
        direction = flow.get("direction")
        if direction is not None:
            require(any(vector(direction, 2)), "流向向量不能为零")
        flows.append((net, source, target, direction))
    initial_flow = flow_metrics(flows, pad_location) if flows else None
    sign = config.get("rotationSign")
    require(sign is None or (type(sign) is int and sign in (-1, 1)), "旋转方向须经核实")
    bottom_sign = config.get("bottomRotationSign")
    require(bottom_sign is None or (type(bottom_sign) is int and bottom_sign in (-1, 1)),
            "底层旋转方向须经核实")
    devices = config.get("devices", {})
    require(isinstance(devices, dict) and devices.keys() <= parts.keys(), "器件约束位号错误")
    max_passes = config.get("maxPasses", 8)
    require(type(max_passes) is int and 2 <= max_passes <= 40, "迭代上限为 2 至 40")
    angles = {name: part.get("rotation") for name, part in parts.items()}
    original_boxes = boxes.copy()
    nets, coverage = network_index(pins)
    coverage["groundNetsExcluded"] = {}
    for net in sorted(ground.intersection(nets)):
        coverage["groundNetsExcluded"][net] = len(nets.pop(net))
        coverage["scoredNets"].pop(net)
    coverage["scoredPads"] = sum(map(len, nets.values()))
    rules = []
    returns = {}
    opposite_pairs = set()

    def shared_space(first, second):
        return (first, second) in opposite_pairs or (second, first) in opposite_pairs

    def return_ok(lookup, pairs):
        return all(math.dist(lookup(start), lookup(end)) <= limit + 1e-7 for start, end, limit in pairs)

    def return_sum(lookup, pairs):
        return round(sum(math.dist(lookup(start), lookup(end)) for start, end, _ in pairs), 8)

    assigned = set()
    prepared = []
    metrics = []
    row_checks = []
    fixed = set()
    rotations = {}
    restrictions = {}
    centers = []
    def configure_rotation(name, item):
        part = parts[name]
        device = devices.get(name, {})
        direction = bottom_sign if part["side"] == "BOTTOM" else sign
        verified = device.get("unattachedGroundPins", [])
        require(isinstance(verified, list) and all(isinstance(pin, str) for pin in verified),
                "未接铜的地脚应为引脚编号列表")
        eligible_ground = [pad for pad in part["pads"] if pad["net"] in ground.intersection(copper)]
        no_ground_contact = (eligible_ground and all(pad["pin"] in verified for pad in eligible_ground)
                             and str(device.get("contactEvidence") or "").strip())
        protected = copper - ground if no_ground_contact else copper
        options, reason = angles_for(part, {**item, **device}, protected, direction)
        rotations[name] = options
        if reason:
            fixed.add(name)
            restrictions[name] = reason
        elif len(options) < 4:
            restrictions[name] = "允许角度或坐标方向限制"

    for module in config["modules"]:
        core = module["core"]
        area = rect(module["area"])
        members = module["members"]
        require(core in members and len(set(members)) == len(members)
                and not assigned.intersection(members) and set(members) <= parts.keys(),
                "模块归属重复或无效 " + core)
        assigned.update(members)
        require(inside(area, boundary) and inside(body(core), area), "核心不在模块区 " + core)
        arranged = {core}
        for row in module["rows"]:
            items = row["items"]
            names = [item["ref"] for item in items]
            require(names and len(set(names)) == len(names) and set(names) <= set(members)
                    and not arranged.intersection(names), "阻容组归属错误")
            axis = row["axis"]
            alignment = row.get("align", "center")
            spacing = vector([row.get("minGapMm", gap)], 1)[0]
            require(axis in ("x", "y") and alignment in ("center", "min", "max")
                    and spacing >= gap, "行列、对齐基准或间距错误")
            anchors = []
            for name, item in zip(names, items):
                part = parts[name]
                require(part["side"] in ("TOP", "BOTTOM") and
                        part["side"] == parts[names[0]]["side"], "同排必须在同一已核实板面")
                configure_rotation(name, item)
                source = name + "." + item["pin"]
                anchor = item["anchor"]
                require(pins[anchor][0] in arranged and pins[source][1] not in ground and pins[source][1] and
                        pins[source][1] == pins[anchor][1], "必须指向本模块已定位的非地同网功能脚 " + source)
                if name.upper().startswith(("R", "C")) and name[1:2].isdigit():
                    direct_nets = {pad["net"] for pad in parts[core]["pads"]} - ground - {"", None}
                    if any(pad["net"] in direct_nets for pad in part["pads"]):
                        require(pins[anchor][0] == core or item.get("anchorReason", "").strip(),
                                "阻容优先锚定核心 IC 对应引脚，其他功能端须说明依据 " + name)
                limit = vector([item["maxMm"]], 1)[0]
                require(limit > 0, "需给出经确认的距离上限")
                anchors.append((source, anchor, limit))
                if "returnPath" in item:
                    path = item["returnPath"]
                    require(isinstance(path, dict), "需明确局部回流焊盘 " + name)
                    start, end = name + "." + path["pin"], path["anchor"]
                    maximum = vector([path["maxMm"]], 1)[0]
                    require(maximum > 0 and pins[end][0] == pins[anchor][0]
                            and pins[start][1] in ground and pins[start][1] == pins[end][1],
                            "局部回流必须指向目标器件的同域地脚 " + name)
                    returns[name] = (start, end, maximum)
                if "backsideEvidence" in item:
                    require(part["side"] != parts[core]["side"] and parts[core]["side"] in ("TOP", "BOTTOM")
                            and pins[anchor][0] == core and row.get("hardRegion") is True
                            and devices.get(name, {}).get("region") is not None
                            and isinstance(item["backsideEvidence"], str) and item["backsideEvidence"].strip()
                            and devices.get(core, {}).get("fixed") is True,
                            "异面投影需固定核心、硬区域、逐件安全范围和装配依据 " + name)
                    rect(devices[name]["region"])
                    opposite_pairs.add((name, core))
            rules.extend(anchors)
            arranged.update(names)
            region = rect(row["region"]) if not routing else None
            if rearrange and not routing and not row.get("hardRegion", False):
                region = area
            prepared.append((core, names, area, axis, spacing, alignment, anchors, region))
        missing = [name for name in members if name not in arranged and
                   name.upper().startswith(("R", "C")) and name[1:2].isdigit()]
        require(not missing, "阻容未纳入行列复检 " + ",".join(missing))
        for name in [core, *sorted(set(members) - arranged)]:
            configure_rotation(name, {})
            require(inside(body(name), area), "未分排器件不在模块内 " + name)
            centers.append((name, area))
    require(assigned == set(parts), "未归属模块的器件 " + str(sorted(set(parts) - assigned)))

    points = {key: point for key, (_, _, point) in pins.items()}

    def total_length():
        return sum(net_length(keys, points.__getitem__) for keys in nets.values())

    def delta(name, angle):
        return 0 if angle == parts[name].get("rotation") else (
            ((bottom_sign if parts[name]["side"] == "BOTTOM" else sign) or 1)
            * (angle - parts[name]["rotation"])) % 360

    def score_for(lookup, affected, impacted, misaligned, changed, turns, travel, pairs):
        distances = [math.dist(lookup(source), lookup(anchor))
                     for source, anchor, _ in impacted]
        length = sum(net_length(nets[net], lookup) for net in affected)
        conflicts = flow_metrics(flows, lookup)[:2] if flows else ()
        return (round(max(distances, default=0), 8), round(sum(distances), 8),
                return_sum(lookup, pairs), misaligned, round(length, 8), conflicts, changed, turns, travel)

    def optimize_center(name, area):
        if len(rotations[name]) < 2:
            return False
        affected = sorted({pad["net"] for pad in parts[name]["pads"] if pad["net"] in nets})
        impacted = [rule for rule in rules if pins[rule[1]][0] == name]
        pairs = [pair for pair in returns.values() if pins[pair[1]][0] == name]
        others = obstacles + [body(ref) for ref in parts if ref != name and not shared_space(name, ref)]
        best = None
        for trial in rotations[name]:
            degrees = delta(name, trial)
            box = turn_box(original_boxes[name], degrees)
            placed = translate(box, positions[name])
            envelope = expand(placed, gap)
            if trial != angles[name] and (not inside(placed, area) or not inside(envelope, boundary)
                                          or any(overlaps(envelope, other) for other in others)):
                continue
            transformed = {}
            for pad in parts[name]["pads"]:
                local = [pad["xy"][dim] - parts[name]["xy"][dim] for dim in (0, 1)]
                turned = turn_point(local, degrees)
                transformed[name + "." + pad["pin"]] = [positions[name][dim] + turned[dim]
                                                         for dim in (0, 1)]

            def lookup(key):
                return transformed.get(key, points[key])

            if any(math.dist(lookup(source), lookup(anchor)) > limit + 1e-7
                   and math.dist(points[source], points[anchor]) <= limit + 1e-7
                   for source, anchor, limit in impacted):
                continue
            if not return_ok(lookup, pairs):
                continue
            score = score_for(lookup, affected, impacted, 0, trial != angles[name], 0, 0, pairs)
            if best is None or score < best[0]:
                best = score, trial, box, transformed
        if best and best[1] != angles[name]:
            _, angles[name], boxes[name], transformed = best
            points.update(transformed)
            return True
        return False

    def optimize_row(entry, lifted=()):
        core, names, area, axis, spacing, alignment, anchors, region = entry
        other = {ref: body(ref) for ref in parts if ref not in names and ref not in lifted}
        pairs = [pair for ref, pair in returns.items()
                 if ref in names or (pins[pair[1]][0] in names and ref not in lifted
                                     and return_ok(points.__getitem__, [pair]))]
        affected = sorted({pad["net"] for name in names for pad in parts[name]["pads"]
                           if pad["net"] in nets})
        related = [rule for rule in rules if pins[rule[1]][0] in names and pins[rule[0]][0] not in lifted and
                   math.dist(points[rule[0]], points[rule[1]]) <= rule[2] + 1e-7]
        current = tuple(angles[name] for name in names)
        best = None
        options = [rotations[name] for name in names]
        for trial in orientations(options, current):
            rotated = {name: turn_box(original_boxes[name], delta(name, angle))
                       for name, angle in zip(names, trial)}
            offsets = compact_offsets(names, rotated, axis, spacing, alignment)
            relative = {}
            for name, angle, offset in zip(names, trial, offsets):
                for pad in parts[name]["pads"]:
                    local = [pad["xy"][dim] - parts[name]["xy"][dim] for dim in (0, 1)]
                    turned = turn_point(local, delta(name, angle))
                    relative[name + "." + pad["pin"]] = [turned[dim] + offset[dim] for dim in (0, 1)]
            along = 0 if axis == "x" else 1
            preferred = [points[anchor][along] - relative[source][along]
                         for source, anchor, _ in anchors]
            spread = [0.0]
            for value in preferred[1:]:
                spread.append(max(spread[-1], value - preferred[0]))
            variants = [[0.0] * len(names)]
            if spread[-1] > 1e-7:
                variants.append(spread)
            for shifts in variants:
                if any(shifts):
                    offsets = [offset.copy() for offset in offsets]
                    for name, offset, shift in zip(names, offsets, shifts):
                        offset[along] += shift
                        for pad in parts[name]["pads"]:
                            relative[name + "." + pad["pin"]][along] += shift
                limits = region.copy()
                for source, anchor, limit in anchors:
                    for dim in (0, 1):
                        center = points[anchor][dim] - relative[source][dim]
                        limits[dim] = max(limits[dim], center - limit - 1e-7)
                        limits[dim+2] = min(limits[dim+2], center + limit + 1e-7)
                if any(limits[dim] > limits[dim+2] for dim in (0, 1)):
                    continue
                initial = positions[names[0]]
                for origin in candidate_origins(region, grid, initial, limits):
                    candidate = {key: [origin[0] + point[0], origin[1] + point[1]]
                                 for key, point in relative.items()}

                    def lookup(key):
                        return candidate.get(key, points[key])

                    distances = [math.dist(lookup(source), lookup(anchor))
                                 for source, anchor, _ in anchors]
                    if any(distance > rule[2] + 1e-7 for distance, rule in zip(distances, anchors)):
                        continue
                    if not return_ok(lookup, pairs):
                        continue
                    if any(math.dist(lookup(source), lookup(anchor)) > limit + 1e-7
                           for source, anchor, limit in related):
                        continue
                    locations = {}
                    for name, offset in zip(names, offsets):
                        point = [origin[dim] + offset[dim] for dim in (0, 1)]
                        allowed = devices.get(name, {}).get("region")
                        if allowed is not None and not inside(point + point, rect(allowed)):
                            break
                        if name in fixed and math.dist(point, positions[name]) > 1e-8:
                            break
                        box = translate(rotated[name], point)
                        envelope = expand(box, gap)
                        if (not inside(box, area) or not inside(envelope, boundary) or
                                any(overlaps(envelope, block) for block in obstacles) or
                                any(overlaps(envelope, block) and not shared_space(name, ref)
                                    for ref, block in other.items())):
                            break
                        locations[name] = point
                    if len(locations) != len(names):
                        continue
                    changed = (current != trial or any(math.dist(positions[name], locations[name]) > 1e-8
                                                       for name in names))
                    axes = {value % 180 for value in trial if value is not None}
                    score = score_for(lookup, affected, anchors + related, (len(axes), int(any(shifts))), changed,
                                      sum(old != new for old, new in zip(current, trial)),
                                      sum(math.dist(locations[name], positions[name]) for name in names), pairs)
                    if best is None or score < best[0]:
                        best = score, locations, trial, rotated, candidate, changed, shifts
        if best is None:
            return None
        _, locations, trial, rotated, candidate, changed, shifts = best
        for name, shift in zip(names, shifts):
            extra_spacing[name] = shift
        if changed:
            positions.update(locations)
            points.update(candidate)
            angles.update(zip(names, trial))
            boxes.update(rotated)
        return changed

    extra_spacing = {}
    initial_length = total_length()
    reflow = {"enabled": rearrange and not routing, "attempts": [], "displaced": []}
    state = (positions, angles, boxes, points, extra_spacing)

    def restore(saved):
        for target, source in zip(state, saved):
            target.clear()
            target.update(source)

    def conflicts_with(name, lifted):
        envelope = expand(body(name), gap - 1e-8)
        return (not inside(envelope, boundary)
                or any(overlaps(envelope, item) for item in obstacles)
                or any(overlaps(envelope, body(ref)) for ref in parts
                       if ref != name and ref not in lifted and not shared_space(name, ref)))

    def relocate(name, area, lifted, vacancies):
        if not conflicts_with(name, lifted):
            return True
        zone = rect(devices.get(name, {}).get("region", area))
        others = obstacles + [body(ref) for ref in parts if ref != name and ref not in lifted]
        affected = sorted({pad["net"] for pad in parts[name]["pads"] if pad["net"] in nets})
        best = None
        for trial in rotations[name]:
            degrees = delta(name, trial)
            box = turn_box(original_boxes[name], degrees)
            offsets = {}
            for pad in parts[name]["pads"]:
                local = [pad["xy"][dim] - parts[name]["xy"][dim] for dim in (0, 1)]
                offsets[name + "." + pad["pin"]] = turn_point(local, degrees)
            for origin in relocation_origins(zone, grid, positions[name], vacancies, box, others, gap):
                placed = translate(box, origin)
                envelope = expand(placed, gap)
                if (not inside(placed, area) or not inside(envelope, boundary)
                        or any(overlaps(envelope, item) for item in others)):
                    continue
                candidate = {key: [origin[0] + offset[0], origin[1] + offset[1]]
                             for key, offset in offsets.items()}

                def lookup(key):
                    return candidate.get(key, points[key])

                length = sum(net_length(nets[net], lookup) for net in affected)
                score = (round(length, 8), math.dist(origin, positions[name]), trial != angles[name])
                if best is None or score < best[0]:
                    best = score, origin, trial, box, candidate
        if best is None:
            return False
        _, positions[name], angles[name], boxes[name], transformed = best
        points.update(transformed)
        return True

    def alignment():
        mixed = sum(len({angles[name] % 180 for name in entry[1] if angles[name] is not None}) > 1
                    for entry in prepared)
        return mixed, round(sum(extra_spacing.get(entry[1][-1], 0) for entry in prepared), 7)

    def reassemble():
        anchored = {pins[anchor][0] for _, anchor, _ in rules}
        loose = [(name, area) for name, area in centers if name not in fixed and name not in anchored]
        seeds = {}
        for name, area in centers:
            if name in fixed or name not in anchored:
                continue
            origin = [round(positions[name][axis] + grid * math.trunc(
                (targets[name][axis] - positions[name][axis]) / grid), 10) for axis in (0, 1)]
            region = rect(devices.get(name, {}).get("region", area))
            if (math.dist(origin, positions[name]) > 1e-8 and inside(origin + origin, region)
                    and inside(translate(boxes[name], origin), area)):
                seeds[name] = origin
        row_members = {name for entry in prepared for name in entry[1]}
        available = (row_members - fixed) | {name for name, _ in loose}
        initial = [values.copy() for values in state]
        winner = None
        winner_score = None
        orders = [("original", prepared), ("forward", prepared),
                  ("reverse", list(reversed(prepared))),
                  ("tight", sorted(prepared, key=lambda entry: min(rule[2] for rule in entry[6])))]
        if seeds:
            orders.append(("analytical", prepared))
        tried = set()
        for label, order in orders:
            restore(initial)
            lifted = available.copy() if label != "original" else set()
            signature = (bool(lifted), label == "analytical", tuple(entry[1][0] for entry in order))
            if signature in tried:
                continue
            tried.add(signature)
            waiting = list(order)
            failed = []
            displaced = []
            if label == "analytical":
                for name, origin in seeds.items():
                    positions[name] = origin
                    for key in source_keys[name]:
                        points[key] = pad_location(key)
                for name in seeds:
                    if conflicts_with(name, lifted):
                        positions[name] = initial[0][name]
                        for key in source_keys[name]:
                            points[key] = initial[3][key]
                    else:
                        displaced.append(name)
                if not displaced:
                    continue
            while waiting:
                entry = next((item for item in waiting
                              if all(pins[anchor][0] not in lifted for _, anchor, _ in item[6])), None)
                if entry is None:
                    failed.append("锚点依赖未解")
                    break
                waiting.remove(entry)
                lifted.difference_update(entry[1])
                if optimize_row(entry, lifted) is None:
                    failed.extend(entry[1])
                    break
            if not failed:
                vacancies = [initial[0][name] for name in sorted(available)
                             if positions[name] != initial[0][name]]
                for name, area in loose:
                    lifted.discard(name)
                    if not relocate(name, area, lifted, vacancies):
                        failed.append(name)
                        break
                    if positions[name] != initial[0][name] or angles[name] != initial[1][name]:
                        displaced.append(name)
                        vacancies.append(initial[0][name])
            if not failed:
                failed = [name for name in sorted(available.union(displaced)) if conflicts_with(name, ())]
            distances = [math.dist(points[source], points[anchor]) for source, anchor, _ in rules]
            if not failed:
                failed = [name for name, pair in returns.items() if not return_ok(points.__getitem__, [pair])]
            if not failed:
                failed = [source for distance, (source, _, limit) in zip(distances, rules)
                          if distance > limit + 1e-7]
            attempt = {"order": label, "blocked": failed}
            reflow["attempts"].append(attempt)
            if failed:
                continue
            length = total_length()
            route_cost, _ = placement_search.routing_cost(context, search_options, length)
            attempt.update(worstPinMm=max(distances, default=0), totalPinMm=sum(distances),
                           estimatedMm=length, routeCost=route_cost, displaced=displaced)
            score = (round(attempt["worstPinMm"], 8), round(sum(distances), 8),
                     return_sum(points.__getitem__, returns.values()), alignment(), round(route_cost, 8),
                     flow_metrics(flows, points.__getitem__)[:2],
                     round(length, 8),
                     sum(math.dist(positions[name], initial[0][name]) for name in sorted(available.union(displaced))))
            if winner is None or score < winner_score:
                winner_score = score
                winner = [values.copy() for values in state]
                reflow.update(selected=label, displaced=displaced)
        restore(winner if winner is not None else initial)
        return winner is not None and (positions != initial[0] or angles != initial[1])

    search_options = placement_search.settings(config)
    hybrid = {"enabled": False, "reason": "布线阶段或保留原布局"}
    targets = None
    if not routing and rearrange:
        original_state = [field.copy() for field in state]
        areas = {name: module["area"] for module in config["modules"] for name in module["members"]}
        movable = set(parts) - fixed
        source_keys = {name: [name + "." + pad["pin"] for pad in part["pads"]]
                       for name, part in parts.items()}
        groups = [tuple(entry[1]) for entry in prepared]
        groups.extend((name,) for name, _ in centers)
        groups.extend(tuple(module["members"]) for module in config["modules"])
        groups = list(dict.fromkeys(group for group in groups if set(group) <= movable))
        regions = {entry[1][0]: entry[7] for entry in prepared}
        origin_limits = {name: [rect(region) for region in
                               (regions.get(name), devices.get(name, {}).get("region"))
                               if region is not None] for name in movable}
        context = dict(state=state, positions=positions, points=points, angles=angles, boxes=boxes,
                       obstacles=obstacles, boundary=boundary, nets=nets, rules=rules, pins=pins,
                       areas=areas, gap=gap, grid=grid, movable=movable, groups=groups,
                       origin_limits=origin_limits, max_passes=max_passes,
                       returns=list(returns.values()), opposite_pairs=opposite_pairs,
                       rotations=rotations, sources=source_keys, length=total_length, body=body,
                       crossings=lambda: flow_metrics(flows, points.__getitem__)[:2])
        targets, analytical_stats = placement_search.global_targets(context, search_options)

    preplaced = rearrange and not routing and bool(prepared) and reassemble()
    history = []
    converged = routing
    if not routing:
        for iteration in range(max_passes):
            failed, changed_rows = [], 0
            changed_centers = sum(optimize_center(name, area) for name, area in
                                  (centers if iteration % 2 == 0 else reversed(centers)))
            for entry in (prepared if iteration % 2 == 0 else reversed(prepared)):
                changed = optimize_row(entry)
                if changed is None:
                    failed.append({"ref": entry[0], "reason": "无合法位置或角度 " + ",".join(entry[1])})
                elif changed:
                    changed_rows += 1
            if not iteration and preplaced:
                changed_rows += 1
            history.append({"pass": iteration+1, "changedRows": changed_rows, "changedCenters": changed_centers,
                            "estimatedMm": total_length(), "unresolvedRows": len(failed)})
            if not changed_rows and not changed_centers:
                unresolved.extend(failed)
                converged = not failed
                break
        else:
            unresolved.extend(failed)
            unresolved.append({"ref": "布局", "reason": "达到迭代上限仍有变更，未收敛"})
    if not routing:
        conflicts = [name for name, part in parts.items()
                     if (name not in fixed and (positions[name] != part["xy"]
                         or angles[name] != part.get("rotation"))) and conflicts_with(name, ())]
        if conflicts:
            converged = False
            unresolved.append({"ref": ",".join(conflicts), "reason": "重排后几何冲突，禁止执行"})
    if targets is not None and not unresolved and converged:
        def rotate_trial(name, angle):
            degrees = delta(name, angle)
            angles[name] = angle
            boxes[name] = turn_box(original_boxes[name], degrees)
            for key in source_keys[name]:
                local = [pins[key][2][axis] - parts[name]["xy"][axis] for axis in (0, 1)]
                turned = turn_point(local, degrees)
                points[key] = [positions[name][axis] + turned[axis] for axis in (0, 1)]

        def legal_trial(changed):
            for name in changed:
                if name not in movable or not inside(body(name), areas[name]):
                    return False
                for region in origin_limits[name]:
                    if not inside(positions[name] + positions[name], region):
                        return False
                placed = expand(body(name), gap - 1e-8)
                if not inside(placed, boundary) or any(overlaps(placed, item) for item in obstacles):
                    return False
                if any(overlaps(placed, body(other)) for other in parts
                       if other != name and not shared_space(name, other)):
                    return False
            return return_ok(points.__getitem__, returns.values()) and all(
                math.dist(points[first], points[second]) <= limit + 1e-7 for first, second, limit in rules)

        def aligned_baseline():
            if not legal_trial(movable):
                return None
            for _, names, area, axis, spacing, align, anchors, _ in prepared:
                offsets = compact_offsets(names, boxes, axis, spacing, align)
                along = 0 if axis == "x" else 1
                across = 1 - along
                origin = positions[names[0]]
                previous = 0
                for name, offset, (source, anchor, _) in zip(names, offsets, anchors):
                    shift = positions[name][along] - origin[along] - offset[along]
                    if (not inside(body(name), area) or shift < previous - 1e-7
                            or abs(positions[name][across] - origin[across] - offset[across]) > 1e-7):
                        return None
                    if name == names[0]:
                        first = points[anchor][along] - points[source][along]
                    elif shift > previous + 1e-7 and abs(points[anchor][along] - points[source][along] - first) > 1e-7:
                        return None
                    previous = extra_spacing[name] = max(previous, shift)
            return [field.copy() for field in state]

        context.update(rotate=rotate_trial, legal=legal_trial, alignment=alignment)
        if legal_trial(movable):
            discrete = [field.copy() for field in state]
            restore(original_state)
            baseline = aligned_baseline()
            restore(discrete)
            hybrid = placement_search.optimize(context, search_options, targets, analytical_stats, baseline)
            hybrid["enabled"] = True
            if not legal_trial(movable):
                unresolved.append({"ref": "布局", "reason": "优化后几何或引脚约束复检失败"})
                converged = False
        else:
            hybrid = {"enabled": False, "reason": "初始离散方案未通过几何复核",
                      "analytical": analytical_stats}
            unresolved.append({"ref": "布局", "reason": hybrid["reason"]})
            converged = False
    elif targets is not None:
        hybrid = {"enabled": False, "reason": "离散布局未完成", "analytical": analytical_stats}
    readback_config = None
    for core, names, area, axis, spacing, alignment, anchors, _ in prepared:
        offsets = compact_offsets(names, boxes, axis, spacing, alignment)
        along = 0 if axis == "x" else 1
        for index, name in enumerate(names):
            if routing:
                extra_spacing[name] = positions[name][along] - positions[names[0]][along] - offsets[index][along]
            offsets[index][along] += extra_spacing.get(name, 0)
        row_checks.append({"core": core, "axis": axis, "gap": spacing, "align": alignment,
                           "rotation": angles[names[0]],
                           "items": [dict(ref=name, side=parts[name]["side"], box=boxes[name], offset=offset,
                                          targetGap=spacing + extra_spacing.get(name, 0)
                                          - extra_spacing.get(names[names.index(name)-1], 0)
                                          if name != names[0] else spacing,
                                          source=source, anchor=anchor, maxMm=limit, rotation=angles[name])
                                     for name, offset, (source, anchor, limit)
                                     in zip(names, offsets, anchors)]})
        for check, name, (source, anchor, limit) in zip(row_checks[-1]["items"], names, anchors):
            part = parts[name]
            angle = angles[name]
            distance = math.dist(points[source], points[anchor])
            metrics.append({"core": core, "ref": name, "xy": positions[name],
                            "pin": source, "anchor": anchor, "limitMm": limit,
                            "beforeMm": math.dist(pins[source][2], pins[anchor][2]),
                            "pinAlignmentShiftMm": extra_spacing.get(name, 0),
                            "rotation": angle, "distanceMm": distance})
            if name in returns:
                start, end, maximum = returns[name]
                check.update(returnPair=list(returns[name]), returnNet=pins[start][1])
                metrics[-1].update(returnPin=start, returnAnchor=end, returnLimitMm=maximum,
                                   returnDistanceMm=math.dist(points[start], points[end]))
                if not unresolved:
                    require(return_ok(points.__getitem__, [returns[name]]), "局部回流距离异常 " + name)
            if not unresolved:
                require(inside(body(name), area) and distance <= limit + 1e-7, "模块或锚点异常 " + name)
    for name, part in parts.items():
        angle = angles[name]
        if angle != part.get("rotation") or math.dist(positions[name], part["xy"]) > 1e-8:
            move = {"ref": name, "side": part["side"], "from": part["xy"], "to": positions[name]}
            if angle != part.get("rotation"):
                move.update(fromRotation=part["rotation"], toRotation=angle,
                            expectedPads=[{"pin": pad["pin"], "net": pad["net"],
                                           "xy": points[name + "." + pad["pin"]]}
                                          for pad in part["pads"]])
                if readback_config is None:
                    readback_config = copy.deepcopy(config)
                readback_config["envelopes"][name] = boxes[name]
                for pad in part["pads"]:
                    key = name + "." + pad["pin"]
                    pad_boxes = readback_config.get("padBoxes", {})
                    if key in pad_boxes:
                        pad_boxes[key] = turn_box(rect(pad_boxes[key]), delta(name, angle))
            moves.append(move)
    if not moves and not unresolved:
        errors = check_rows(row_checks, parts, pins)
        require(not errors, f"布局复检未通过 {errors}")
    seen = set()
    for job in config["route"]:
        net, first, second = job["net"], job["from"], job["to"]
        require(net not in ground, "普通信号布线器不处理铺铜地网")
        require(all(net != path["net"] for path in config["power"]["paths"]),
                "电源网络不能交给普通信号路由器")
        require(job["class"] == "low_speed" and isinstance(net, str) and net.strip()
                and net not in seen and net not in copper,
                "只处理未布低速网络，每网一次")
        seen.add(net)
        require(first != second and {first, second} == {key for key in pins if pins[key][1] == net},
                "非同网双端 " + net)
        owners = {pins[key][0] for key in (first, second)}
        require(all(parts[name]["side"] == "TOP" for name in owners), "非顶层端点")
        width = vector([job["width"]], 1)[0]
        require(width > 0, "无效线宽")
        margin = gap + width / 2
        blocked = obstacles + [body(name) for name in parts if name not in owners]
        for key in pins:
            if key not in (first, second) and pins[key][0] in owners:
                blocked.append(translate(rect(config["padBoxes"][key]), pad_location(key)))
        route_points = pathfind(pad_location(first), pad_location(second), grid, margin, boundary,
                          [expand(item, margin) for item in blocked])
        if not route_points:
            unresolved.append({"net": net, "reason": "端点不共栅格、无路径或超出搜索预算"})
            continue
        length = sum(math.dist(left, right) for left, right in zip(route_points, route_points[1:]))
        routes.append({"net": net, "from": first, "to": second, "width": width,
                       "lengthMm": length, "bends": len(route_points) - 2,
                       "detourRatio": length / math.dist(route_points[0], route_points[-1]),
                       "layer": "TOP", "points": route_points})
        obstacles.extend(segment(left, right, width/2) for left, right in zip(route_points, route_points[1:]))
    return {"baseline": snapshot, "moves": moves, "routes": routes, "unresolved": unresolved,
            "optimization": hybrid,
            "stage": stage, "placementMetrics": metrics, "rowChecks": row_checks,
            "estimatedLengthMm": {"before": initial_length, "after": total_length(),
                                  "segments": sum(len(keys)-1 for keys in nets.values())},
            "netCoverage": coverage, "rotationCandidates": rotations, "rotationRestrictions": restrictions,
            "search": {"history": history, "discreteConverged": converged,
                       "converged": converged and not moves and not unresolved}, "rearrangement": reflow,
            "readbackConfig": readback_config,
            "flowBefore": initial_flow,
            "flowAfter": flow_metrics(flows, points.__getitem__) if flows else None,
            "layoutId": None if moves or unresolved else identity,
            "state": "routing" if routing else "stop_for_layout_review"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("constraints", type=Path)
    parser.add_argument("--approval", type=Path, help="仅布线，当前布局的用户确认记录")
    parser.add_argument("-o", type=Path, required=True)
    args = parser.parse_args()
    try:
        require(args.o.resolve() not in (item.resolve() for item in (args.snapshot, args.constraints, args.approval) if item),
                "输出不能覆盖输入")
        result = plan(*(json.loads(path.read_text(encoding="utf-8-sig"))
                        for path in (args.snapshot, args.constraints)),
                      approval=json.loads(args.approval.read_text(encoding="utf-8-sig"))
                      if args.approval else None)
        args.o.write_text(json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2),
                          encoding="utf-8")
        print(f"候选移动 {len(result['moves'])}，走线 {len(result['routes'])}，未解 {len(result['unresolved'])}")
        if result["stage"] == "placement":
            search = result["search"]
            coverage = result["netCoverage"]
            print(f"遍历 {len(search['history'])} 轮，当前布局已稳定 {search['converged']}，"
                  f"计分焊盘 {coverage['scoredPads']}/{coverage['totalPads']}")
            hybrid = result["optimization"]
            if hybrid["enabled"]:
                print(f"解析 {hybrid['analytical']['iterations']} 轮，退火 {hybrid['annealing']['trials']} 次，"
                      f"估算线长 {hybrid['before']['lengthMm']:.3f} → {hybrid['after']['lengthMm']:.3f} mm，"
                      f"拥塞代价 {hybrid['before']['congestionPenalty']:.3f} → "
                      f"{hybrid['after']['congestionPenalty']:.3f}")
            else:
                print(f"未执行联合搜索，{hybrid['reason']}")
            if result["unresolved"]:
                print("尚有阻断，禁止写入或布线。")
            elif result["moves"]:
                print("执行净变更后自动回读、重算并复核。")
            else:
                print("停止。展示布局，等待用户确认。")
        return 2 if result["unresolved"] else 0
    except (ValueError, KeyError, TypeError, OSError, OverflowError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    raise SystemExit(main())
