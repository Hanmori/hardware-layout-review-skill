"""Continuous placement seeds for the discrete placement and legality checks."""

import math


def _separate(points, boxes, bounds, obstacles, gap, opposite_pairs):
    fixed = [(None, box) for box in obstacles]
    moving = []
    for name, point in points.items():
        box = [edge + point[index % 2] for index, edge in enumerate(boxes[name])]
        (moving if name in bounds else fixed).append((name, box))

    corrections = {name: [0.0, 0.0, 0] for name in bounds}
    contacts = 0
    for index, (name, box) in enumerate(moving):
        for others, start in ((fixed, 0), (moving, index + 1)):
            for other_index in range(start, len(others)):
                neighbor, other = others[other_index]
                if (name, neighbor) in opposite_pairs or (neighbor, name) in opposite_pairs:
                    continue
                if (box[2] + gap <= other[0] or other[2] + gap <= box[0]
                        or box[3] + gap <= other[1] or other[3] + gap <= box[1]):
                    continue
                contacts += 1
                options = []
                for axis in (0, 1):
                    for direction in (-1, 1):
                        edge = axis + (2 if direction > 0 else 0)
                        facing = axis + (0 if direction > 0 else 2)
                        depth = gap + 1e-5 + direction * (other[edge] - box[facing])
                        room = direction * (bounds[name][edge] - points[name][axis])
                        opposite = (direction * (points[neighbor][axis] - bounds[neighbor][facing])
                                    if neighbor in bounds else 0.0)
                        options.append((max(0, depth - room - opposite), depth, axis,
                                        direction, room, opposite))
                _, depth, axis, direction, room, opposite = min(options)
                share = min(room, max(depth / 2, depth - opposite))
                corrections[name][axis] += direction * share
                corrections[name][2] += 1
                if neighbor in bounds:
                    corrections[neighbor][axis] -= direction * min(opposite, depth - share)
                    corrections[neighbor][2] += 1
    return corrections, contacts


def solve(positions, boxes, pins, nets, rules, movable, areas, obstacles, gap, iterations,
          origin_limits=None, opposite_pairs=()):
    """Minimize weighted squared pin-to-net-center and anchor distances with spreading."""
    if type(iterations) is not int or iterations < 1:
        raise ValueError("解析式布局的迭代数须为正整数")
    points = {name: list(positions[name]) for name in sorted(positions)}
    bounds = {}
    for name in sorted(movable):
        limits = [edge - offset for edge, offset in zip(areas[name], boxes[name])]
        for region in (origin_limits or {}).get(name, ()):
            for axis in (0, 1):
                limits[axis] = max(limits[axis], region[axis])
                limits[axis+2] = min(limits[axis+2], region[axis+2])
        if all(limits[axis] <= limits[axis+2] for axis in (0, 1)):
            bounds[name] = limits

    def project(name, point):
        limits = bounds[name]
        return [min(limits[axis+2], max(limits[axis], point[axis])) for axis in (0, 1)]

    offsets = {key: (owner, pad[0] - positions[owner][0], pad[1] - positions[owner][1])
               for key, (owner, _, pad) in pins.items()}
    springs = [(2.0 / len(keys), [offsets[key] for key in keys])
               for keys in nets.values() if len(keys) >= 2]
    springs.extend((12.0 / max(1.0, limit), [offsets[source], offsets[anchor]])
                   for source, anchor, limit in rules)

    def gradient():
        forces = {name: [0.0, 0.0, 0.0] for name in bounds}
        energy = 0.0
        for weight, terminals in springs:
            coords = [(name, points[name][0] + dx, points[name][1] + dy)
                      for name, dx, dy in terminals]
            mean_x = sum(coord[1] for coord in coords) / len(coords)
            mean_y = sum(coord[2] for coord in coords) / len(coords)
            for name, pos_x, pos_y in coords:
                delta_x, delta_y = mean_x - pos_x, mean_y - pos_y
                energy += 0.5 * weight * (delta_x**2 + delta_y**2)
                if name in forces:
                    forces[name][0] += weight * delta_x
                    forces[name][1] += weight * delta_y
                    forces[name][2] += weight
        return energy, forces

    initial, _ = gradient()
    for name in bounds:
        points[name] = project(name, points[name])
    completed = 0
    for step in range(iterations if bounds else 0):
        previous = points.copy()
        _, forces = gradient()
        rate = 0.85 * max(0.0, 1.0 - step / max(1, int(iterations * 0.75)))
        for name, (delta_x, delta_y, mass) in forces.items():
            if mass:
                points[name] = project(name, [points[name][0] + rate * delta_x / mass,
                                              points[name][1] + rate * delta_y / mass])
        corrections, _ = _separate(points, boxes, bounds, obstacles, gap, opposite_pairs)
        for name, (delta_x, delta_y, count) in corrections.items():
            if count:
                points[name] = project(name, [points[name][0] + delta_x / count,
                                              points[name][1] + delta_y / count])
        completed += 1
        if all(math.dist(previous[name], points[name]) < 1e-7 for name in bounds):
            break

    final, _ = gradient()
    _, remaining = _separate(points, boxes, bounds, obstacles, gap, opposite_pairs)
    return points, {"iterations": completed, "movable": len(bounds),
                    "infeasibleAreas": sorted(set(movable) - bounds.keys()),
                    "initialQuadratic": initial, "finalQuadratic": final,
                    "residualContacts": remaining,
                    "moved": sum(math.dist(positions[name], points[name]) > 1e-7
                                 for name in bounds)}
