"""Placement-only RUDY proxy with one effective routing layer and optional feedback."""
import math


def evaluate(boundary, boxes, obstacles, nets, points, pitch, cells, feedback):
    """Return a length-equivalent congestion cost and the five highest-risk bins."""
    if (type(cells) is not int or not 1 <= cells <= 256 or
            type(pitch) not in (float, int) or not math.isfinite(pitch) or pitch <= 0):
        raise ValueError("拥塞网格数须为 1 至 256，布线节距须为正值")
    left, bottom, right, top = boundary
    if not (left < right and bottom < top and all(map(math.isfinite, boundary))):
        raise ValueError("拥塞估算的板框无效")
    width, height = (right - left) / cells, (top - bottom) / cells
    area = width * height
    demand = [0.0] * (cells * cells)
    obstruction = [0.0] * len(demand)
    warnings = [0.0] * len(demand)

    def deposit(target, xmin, ymin, xmax, ymax, density):
        start_col = max(0, math.floor((xmin - left) / width))
        stop_col = min(cells, math.ceil((xmax - left) / width))
        start_row = max(0, math.floor((ymin - bottom) / height))
        stop_row = min(cells, math.ceil((ymax - bottom) / height))
        for row in range(start_row, stop_row):
            base = bottom + row * height
            factor = max(0, min(ymax, base + height) - max(ymin, base)) * density
            for col in range(start_col, stop_col):
                edge = left + col * width
                target[row * cells + col] += factor * max(0, min(xmax, edge + width) - max(xmin, edge))

    for box in boxes.values():
        deposit(obstruction, *box, 0.5 / area)
    for box in obstacles:
        deposit(obstruction, *box, 1 / area)
    for record in feedback:
        box, severity = record["box"], record["severity"]
        if (len(box) != 4 or not all(map(math.isfinite, box)) or
                box[0] >= box[2] or box[1] >= box[3] or
                type(severity) not in (int, float) or not math.isfinite(severity) or severity < 0):
            raise ValueError("布线反馈区域或严重度无效")
        deposit(warnings, *box, severity / area)

    for pads in nets.values():
        if len(pads) < 2:
            continue
        horizontal, vertical = zip(*(points[pad] for pad in pads))
        xmin, xmax = min(horizontal), max(horizontal)
        ymin, ymax = min(vertical), max(vertical)
        length = (xmax - xmin) + (ymax - ymin)
        if not length:
            continue
        span_x, span_y = max(pitch, xmax - xmin), max(pitch, ymax - ymin)
        xmin = min(max(left, (xmin + xmax - span_x) / 2), right - span_x)
        ymin = min(max(bottom, (ymin + ymax - span_y) / 2), top - span_y)
        deposit(demand, xmin, ymin, xmin + span_x, ymin + span_y, length / (span_x * span_y))

    overflow = peak = cost = feedback_cost = 0.0
    scores = []
    for index, load in enumerate(demand):
        if load <= 0:
            continue
        capacity = area / pitch * max(0.05, 1.0 - obstruction[index])
        usage = load / capacity
        excess = max(0.0, load - capacity)
        penalty = load * warnings[index]
        local_cost = excess + load * 0.1 * usage + penalty
        cost += local_cost
        feedback_cost += penalty
        peak = max(peak, usage)
        overflow += excess
        scores.append((local_cost, index, usage))

    hotspots = []
    for local_cost, index, usage in sorted(scores, reverse=True)[:5]:
        row, col = divmod(index, cells)
        region = [left + col * width, bottom + row * height,
                  left + (col + 1) * width, bottom + (row + 1) * height]
        hotspots.append({"box": region, "utilization": usage, "costMm": local_cost})
    if not math.isfinite(cost):
        raise ValueError("布线拥塞代价异常，请检查输入范围")
    return cost, {"costMm": cost, "peakUtilization": peak, "overflowMm": overflow,
                  "feedbackMm": feedback_cost, "hotspots": hotspots}
