"""Experimental right-camera evidence for offline approach tracking."""

from collections import deque
from itertools import combinations
from math import cos, radians, sin, tan
from statistics import median

import cv2
import numpy as np

from .bev import GroundProjection
from .contracts import CameraObservation, PixelBoundary
from .lane_count import SideLine
from .lane_tracking import Crossing

# Paint colour in OpenCV HSV (saturation 0-255). Provisional, not measured on the team's cameras.
# Lane lines between same-direction lanes are white; any other paint is taken as the centre line.
WHITE_MAX_SATURATION = 60   # white paint is bright and almost colourless
PAINT_MIN_CONTRAST = 20     # paint is at least this much brighter (V) than the road beside it


def _translation(before: list[float], after: list[float]):
    matches = []
    for count in range(2, min(len(before), len(after)) + 1):
        for left in combinations(before, count):
            for right in combinations(after, count):
                shifts = [b - a for a, b in zip(left, right)]
                shift = median(shifts)
                spread = max(shifts) - min(shifts)
                if .55 <= abs(shift) <= 2.5 and spread <= .45:
                    matches.append((count, spread, shift, tuple(zip(left, right))))
    if not matches:
        return None
    best = min(matches, key=lambda match: (-match[0], match[1]))
    if any(match[0] == best[0] and match[2] * best[2] < 0 for match in matches):
        return None
    return best


class ApproachVision:
    def __init__(self, projection: GroundProjection, lateral_offset_m: float, count_range_m: float = 11.0):
        self.projection = projection
        self.lateral_offset_m = lateral_offset_m
        self.count_range_m = count_range_m  # lateral reach for counting lines (crossing keeps 11 m)
        self._history: dict[int, list[float]] = {}
        self._last_crossing_ms = float("-inf")
        self._road_edge_votes = deque(maxlen=5)

    def _ground(self, boundary: PixelBoundary) -> list[tuple[float, float]]:
        if not boundary.valid:
            return []
        points = (self.projection.project(u, v) for u, v in boundary.points_xy)
        return [(p[0] + self.lateral_offset_m, p[1]) for p in points if p is not None]

    def _fits(self, observation: CameraObservation, max_lateral_m: float = 11) -> list[tuple[float, PixelBoundary]]:
        """Each usable boundary with its lateral offset 6 m ahead of the camera row."""
        fits = []
        for boundary in observation.boundaries:
            xy = [(x, y) for x, y in self._ground(boundary) if 3 <= y <= 14 and abs(x) < max_lateral_m]
            if len(xy) < 4:
                continue
            x, y = np.array(xy).T
            if np.ptp(y) >= 4 and min(y) <= 6 <= max(y):
                slope, intercept = np.polyfit(y, x, 1)
                fits.append((float(slope * 6 + intercept), boundary))
        return fits

    def _offsets(self, observation: CameraObservation) -> list[float]:
        return sorted(offset for offset, _ in self._fits(observation))

    def side_lines(self, image: np.ndarray, observation: CameraObservation, side: str) -> list[SideLine]:
        """Lines on one side of the vehicle.

        Left: a white line is a lane line, other paint is the centre line (the count stops there),
        and a line with no paint under it is unclear (the count stops without a result).
        Right: a line beside the curb is the road edge.
        """
        if side not in ("left", "right"):
            raise ValueError("side must be left or right")
        hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
        lines = []
        for offset, boundary in self._fits(observation, self.count_range_m):
            colour, saturation, contrast = self.paint_colour(hsv, boundary)
            if side == "left" and offset < 0:
                lines.append(SideLine(offset, colour == "coloured", colour == "unclear", saturation, contrast))
            elif side == "right" and offset > 0:
                lines.append(SideLine(offset, bool(self._curb_outside(image, boundary)), False, saturation, contrast))
        return lines

    def paint_colour(self, hsv: np.ndarray, boundary: PixelBoundary) -> tuple[str, float | None, float | None]:
        """'white', 'coloured' or 'unclear' (no paint found), with median saturation and brightness contrast.

        Each point 3-14 m ahead takes the brightest pixel within 5 px (the paint) and compares it with
        the median of the surrounding 41 px (the road). Most points must find paint.
        """
        height, width = hsv.shape[:2]
        saturations, contrasts, total = [], [], 0
        for u, v in boundary.points_xy:
            ground = self.projection.project(u, v)
            if ground is None or not 3 <= ground[1] <= 14:
                continue
            row, col = int(round(v)), int(round(u))
            if not (0 <= row < height and 0 <= col < width):
                continue
            total += 1
            near = hsv[row, max(0, col - 5):col + 6]
            road = hsv[row, max(0, col - 20):col + 21]
            paint = near[int(np.argmax(near[:, 2]))]
            contrast = float(paint[2]) - float(np.median(road[:, 2]))
            if contrast >= PAINT_MIN_CONTRAST:
                saturations.append(float(paint[1]))
                contrasts.append(contrast)
        if total < 4 or len(saturations) < max(4, total / 2):
            return "unclear", None, None
        saturation, contrast = float(np.median(saturations)), float(np.median(contrasts))
        return ("white" if saturation <= WHITE_MAX_SATURATION else "coloured"), saturation, contrast

    def crossing(self, grid_ms: int, observation: CameraObservation) -> Crossing | None:
        """Confirm at the third observation, after two matching one-second shifts."""
        self._history[grid_ms] = self._offsets(observation)
        expired = [t for t in self._history if t < grid_ms - 2000]
        for t in expired:
            del self._history[t]
        before = self._history.get(grid_ms - 2000)
        middle = self._history.get(grid_ms - 1000)
        if before is None or middle is None or grid_ms - self._last_crossing_ms < 2000:
            return None
        earlier = _translation(before, middle)
        later = _translation(middle, self._history[grid_ms])
        if not earlier or not later or earlier[2] * later[2] <= 0:
            return None
        if not any(a*b < 0 and min(abs(a), abs(b)) >= .25 for a, b in earlier[3]):
            return None
        self._last_crossing_ms = grid_ms
        return "LEFT" if earlier[2] > 0 else "RIGHT"

    def road_edge(self, image: np.ndarray, observation: CameraObservation) -> bool:
        self._road_edge_votes.append(any(self._curb_beside(image, b) for b in observation.boundaries))
        return sum(self._road_edge_votes) >= 3

    def missing_frame(self) -> None:
        self._road_edge_votes.clear()

    def _curb_beside(self, image: np.ndarray, boundary: PixelBoundary) -> bool:
        xy = [(x, y) for x, y in self._ground(boundary) if 3.5 <= y <= 13 and .7 <= x <= 5]
        if len(xy) < 7:
            return False
        x, y = np.array(xy).T
        if np.ptp(y) < 1.5 or not .9 <= np.median(x) <= 3.25:
            return False
        return self._curb_next_to(image, x, y)

    def _curb_outside(self, image: np.ndarray, boundary: PixelBoundary) -> bool:
        """Like _curb_beside, but for a right-side line at any lateral distance in range."""
        xy = [(x, y) for x, y in self._ground(boundary) if 3.5 <= y <= 13 and .7 <= x <= self.count_range_m]
        if len(xy) < 7:
            return False
        x, y = np.array(xy).T
        if np.ptp(y) < 1.5:
            return False
        return self._curb_next_to(image, x, y)

    def _curb_next_to(self, image: np.ndarray, x: np.ndarray, y: np.ndarray) -> bool:
        slope, intercept = np.polyfit(y, x, 1)
        if abs(slope) > .22 or np.median(abs(x - slope*y - intercept)) > .12:
            return False
        inside = self._luma(image, x-.30, y)
        inside_strip = self._luma(image, x+.52, y)
        outside_strip = self._luma(image, x+1.48, y)
        candidates = []
        for distance in (.82, .92, 1.02, 1.12, 1.22):
            curb = self._luma(image, x+distance, y)
            score = min(np.median(curb-inside), np.median(curb-inside_strip), np.median(curb-outside_strip))
            support = np.mean((curb > inside+4) & (curb > outside_strip+6))
            candidates.append((score, support))
        score, support = max(candidates)
        return score >= 7 and support >= .55

    def _luma(self, image: np.ndarray, x: np.ndarray, y: np.ndarray) -> np.ndarray:
        p = self.projection
        x = x - self.lateral_offset_m
        yaw, pitch = radians(p.yaw_deg), radians(p.pitch_down_deg)
        local_x, local_y = cos(yaw)*x - sin(yaw)*y, sin(yaw)*x + cos(yaw)*y
        depth = cos(pitch)*local_y + sin(pitch)*p.height_m
        down = -sin(pitch)*local_y + cos(pitch)*p.height_m
        focal = p.width / (2 * tan(radians(p.horizontal_fov_deg)/2))
        u = ((p.width-1)/2 + focal*local_x/depth).astype("float32").reshape(-1, 1)
        v = ((p.height-1)/2 + focal*down/depth).astype("float32").reshape(-1, 1)
        pixels = cv2.remap(image, u, v, cv2.INTER_LINEAR).reshape(-1, 3).astype(float)
        return pixels @ np.array([.114, .587, .299])
