"""Continuous targets and deterministic routing-aware annealing for legal placements."""
import math
import random

if __package__:
    from .analytical import solve
    from .congestion import evaluate
else:
    from analytical import solve
    from congestion import evaluate


def settings(config):
    options = config.get("optimization", {})
    defaults = dict(seed=42, iterations=40, trials=240, cells=10,
                    pitchMm=config["grid"], congestionWeight=1.0, feedback=[])
    if not isinstance(options, dict) or set(options) - defaults.keys():
        raise ValueError("optimization 参数无效")
    values = {**defaults, **options}
    for key, minimum, maximum in (("seed", 0, 2**32-1), ("iterations", 1, 300),
                                  ("trials", 1, 20000), ("cells", 2, 64)):
        value = values[key]
        if type(value) is not int or not minimum <= value <= maximum:
            raise ValueError(f"optimization.{key} 超出范围")
    for key in ("pitchMm", "congestionWeight"):
        value = values[key]
        if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
            raise ValueError(f"optimization.{key} 必须是正数")
    if not isinstance(values["feedback"], list):
        raise ValueError("feedback 必须为列表")
    for record in values["feedback"]:
        if not isinstance(record, dict):
            raise ValueError("布线反馈格式错误")
        region, severity = record.get("box"), record.get("severity")
        if (not isinstance(region, list) or len(region) != 4
                or not all(type(number) in (float, int) and math.isfinite(number)
                           for number in region + [severity])
                or region[0] >= region[2] or region[1] >= region[3] or severity <= 0
                or not isinstance(record.get("source"), str) or not record["source"].strip()):
            raise ValueError("布线反馈需有效矩形、正严重度和来源")
        boundary = config["boundary"]
        if any(region[axis] >= boundary[axis+2] or region[axis+2] <= boundary[axis]
               for axis in (0, 1)):
            raise ValueError("布线反馈在板框外，请核对版本、单位与坐标系")
    return values


def global_targets(context, settings):
    return solve(context["positions"], context["boxes"], context["pins"],
                 context["nets"], context["rules"] + context["returns"], context["movable"],
                 context["areas"], context["obstacles"], context["gap"], settings["iterations"],
                 context["origin_limits"], context["opposite_pairs"])


def routing_cost(context, settings, length):
    bodies = {ref: context["body"](ref) for ref in context["positions"]}
    penalty, heat = evaluate(context["boundary"], bodies, context["obstacles"], context["nets"],
                             context["points"], settings["pitchMm"], settings["cells"], settings["feedback"])
    return length + settings["congestionWeight"] * penalty, heat


def optimize(context, settings, targets, stats, baseline):
    positions, points, angles = (context[key] for key in ("positions", "points", "angles"))
    grid, names = context["grid"], sorted(context["movable"])
    randomizer = random.Random(settings["seed"])
    groups = context["groups"]
    source = context["sources"]
    state = context["state"]
    counters = {"trials": 0, "valid": 0, "accepted": 0, "acceptedUphill": 0, "improvements": 0}
    stage = {"analytical": stats, "annealing": counters, "seed": settings["seed"],
             "feedbackCount": len(settings["feedback"]), "pitchMm": settings["pitchMm"],
             "cells": settings["cells"], "congestionWeight": settings["congestionWeight"]}

    def save():
        return [field.copy() for field in state]

    def restore(saved):
        for field, original in zip(state, saved):
            field.clear()
            field.update(original)

    def measure(ceiling=None):
        distances = [math.dist(points[first], points[second]) for first, second, _ in context["rules"]]
        worst, total = max(distances, default=0), sum(distances)
        alignment = context["alignment"]()
        local_return = sum(math.dist(points[start], points[end]) for start, end, _ in context["returns"])
        priority = (round(worst, 7), round(total, 7), (round(local_return, 7), alignment))
        if ceiling is not None and priority > ceiling[:3]:
            return None
        length = context["length"]()
        route_cost, heat = routing_cost(context, settings, length)
        crossings = context["crossings"]()
        if not all(math.isfinite(item) for item in (route_cost, worst, total)):
            raise ValueError("布局代价非有限值")
        key = (*priority, round(route_cost, 7), crossings, round(length, 7))
        energy = route_cost + 8 * worst + 4 * total + 2 * local_return + grid * sum(crossings)
        return key, energy, {"worstPinMm": worst, "sumPinMm": total, "lengthMm": length,
                             "sumReturnMm": local_return, "alignment": list(alignment), "crossings": list(crossings),
                             "congestionPenalty": heat["costMm"], "routeCost": route_cost, "congestion": heat}

    def translate_group(group, shift):
        for ref in group:
            positions[ref] = [round(positions[ref][axis] + shift[axis], 10) for axis in (0, 1)]
            for key in source[ref]:
                points[key] = [round(points[key][axis] + shift[axis], 10) for axis in (0, 1)]

    def target_step(group, amount):
        return [grid * round(amount * sum(targets[ref][axis] - positions[ref][axis]
                                           for ref in group) / len(group) / grid) for axis in (0, 1)]

    def propose(group, temperature):
        choice = randomizer.randrange(6)
        if choice == 0 and len(group) == 1:
            ref = group[0]
            alternatives = [value for value in context["rotations"][ref] if value != angles[ref]]
            if alternatives:
                context["rotate"](ref, randomizer.choice(alternatives))
                return group
        if choice == 1 and len(groups) > 1:
            other = randomizer.choice(groups)
            if set(group).isdisjoint(other):
                shift = [positions[other[0]][axis] - positions[group[0]][axis] for axis in (0, 1)]
                translate_group(group, shift)
                translate_group(other, [-value for value in shift])
                return group + other
        if choice == 2:
            shift = target_step(group, randomizer.random())
        else:
            limit = max(1, round(temperature * 8))
            shift = [grid * randomizer.randint(-limit, limit) for _ in (0, 1)]
        if not any(shift):
            shift[randomizer.randrange(2)] = grid * randomizer.choice((-1, 1))
        translate_group(group, shift)
        return group

    best = save()
    best_key, energy, report = measure()
    stage["discrete"] = report
    stage["baseline"] = None
    if baseline is not None:
        restore(baseline)
        original_key, original_energy, original_report = measure()
        stage["baseline"] = original_report
        if original_key <= best_key:
            best_key, energy, report, best = original_key, original_energy, original_report, baseline
        else:
            restore(best)
    stage["before"] = report
    starts = sorted(groups, key=lambda group: (-len(group), group))
    stats["legalSteps"] = 0
    for group in starts:
        for amount in (1.0, 0.5, 0.25):
            shift = target_step(group, amount)
            if not any(shift):
                continue
            translate_group(group, shift)
            if context["legal"](group):
                key, candidate_energy, candidate_report = measure()
                if key < best_key:
                    best_key, energy, report, best = key, candidate_energy, candidate_report, save()
                    stats["legalSteps"] += 1
                    break
            restore(best)
    stage["afterProjection"] = report
    best_energy = energy
    if groups and names:
        initial_temp = max(grid, energy / max(1, len(names)) * 0.18)
        for trial in range(settings["trials"]):
            fraction = trial / max(1, settings["trials"] - 1)
            cooling = 0.01 ** fraction
            previous = save()
            group = groups[trial % len(groups)] if trial < len(groups) else randomizer.choice(groups)
            changed = propose(group, cooling)
            counters["trials"] += 1
            if not context["legal"](changed):
                restore(previous)
                continue
            counters["valid"] += 1
            key, candidate_energy, candidate_report = measure()
            difference = candidate_energy - energy
            if key < best_key:
                best_key, best_energy, best, report = key, candidate_energy, save(), candidate_report
                counters["improvements"] += 1
            if difference <= 0 or randomizer.random() < math.exp(-difference / (initial_temp * cooling)):
                counters["accepted"] += 1
                counters["acceptedUphill"] += int(difference > 0)
                energy = candidate_energy
            else:
                restore(previous)
            if (trial+1) % max(1, settings["trials"] // 4) == 0:
                restore(best)
                energy = best_energy
    restore(best)

    def refine(group):
        nonlocal best, best_key, report
        candidate = measure(best_key) if context["legal"](group) else None
        if candidate and candidate[0] < best_key:
            best_key, _, report = candidate
            best = save()
        restore(best)

    stage["refinement"] = []
    for sweep in range(context["max_passes"] if starts else 0):
        prior_key = best_key
        for group in (starts if sweep % 2 == 0 else reversed(starts)):
            for direction in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                translate_group(group, [grid * value for value in direction])
                refine(group)
            if len(group) != 1:
                continue
            ref = group[0]
            for angle in context["rotations"][ref]:
                if angles[ref] == angle:
                    continue
                context["rotate"](ref, angle)
                refine(group)
        stage["refinement"].append({"pass": sweep + 1, "improved": best_key < prior_key,
                                    "lengthMm": report["lengthMm"], "routeCost": report["routeCost"]})
        if best_key == prior_key:
            break
    stage["congestionToleranceMm"] = min(grid, settings["pitchMm"]) * 0.1
    if (baseline is not None and best_key[:3] == original_key[:3]
            and best_key[4] >= original_key[4] and best_key[5] >= original_key[5]
            and original_report["routeCost"] - report["routeCost"] < stage["congestionToleranceMm"]):
        restore(baseline)
        report = original_report
    stage["after"] = report
    stage["keptBaseline"] = report is stage["baseline"]
    return stage
