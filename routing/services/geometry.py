from __future__ import annotations

import numpy as np


def _rdp_mask(points: np.ndarray, tolerance: float) -> np.ndarray:
    """Ramer-Douglas-Peucker mask using a stack (no recursion limit issues)."""
    count = len(points)
    keep = np.zeros(count, dtype=bool)
    keep[0] = keep[-1] = True
    stack = [(0, count - 1)]
    while stack:
        start, end = stack.pop()
        if end <= start + 1:
            continue
        origin = points[start]
        line = points[end] - origin
        segment = points[start + 1 : end] - origin
        line_norm = float(np.hypot(line[0], line[1]))
        if line_norm == 0.0:
            distances = np.hypot(segment[:, 0], segment[:, 1])
        else:
            distances = np.abs(segment[:, 0] * line[1] - segment[:, 1] * line[0]) / line_norm
        index = int(np.argmax(distances))
        if distances[index] > tolerance:
            split = start + 1 + index
            keep[split] = True
            stack.append((start, split))
            stack.append((split, end))
    return keep


def simplify_coordinates(
    coordinates: list[list[float]],
    *,
    max_points: int = 4000,
    tolerance: float = 0.0012,
) -> list[list[float]]:
    """Simplify a GeoJSON LineString for compact API responses."""
    if len(coordinates) <= max_points:
        return [[float(point[0]), float(point[1])] for point in coordinates]

    points = np.asarray(coordinates, dtype=float)[:, :2]
    current_tolerance = tolerance
    simplified = points
    for _ in range(8):
        mask = _rdp_mask(points, current_tolerance)
        simplified = points[mask]
        if len(simplified) <= max_points:
            return [[float(point[0]), float(point[1])] for point in simplified]
        current_tolerance *= 1.8

    step = int(np.ceil(len(simplified) / max_points))
    simplified = simplified[::step]
    if not np.array_equal(simplified[-1], points[-1]):
        simplified = np.vstack([simplified, points[-1]])
    return [[float(point[0]), float(point[1])] for point in simplified]
