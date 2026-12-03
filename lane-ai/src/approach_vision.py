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

# Yellow paint in OpenCV HSV (hue 0-179). Provisional thresholds, not measured on the team's cameras.
YELLOW_HUE = (12, 38)
YELLOW_MIN_SATURATION = 80
YELLOW_MIN_VALUE = 80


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
        """Lines on one side of the vehicle. Left lines mark the yellow centre line, right lines the road edge."""
        if side not in ("left", "right"):
            raise ValueError("side must be left or right")
        hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV) if side == "left" else None
        lines = []
        for offset, boundary in self._fits(observation, self.count_range_m):
            if side == "left" and offset < 0:
                lines.append(SideLine(offset, bool(self._is_yellow(hsv, boundary))))
            elif side == "right" and offset > 0:
                lines.append(SideLine(offset, bool(self._curb_outside(image, boundary))))
        return lines

    def _is_yellow(self, hsv: np.ndarray, boundary: PixelBoundary) -> bool:
        """Most samples 3-14 m ahead are yellow paint (the most saturated pixel within 3 px)."""
        height, width = hsv.shape[:2]
        yellow = total = 0
        for u, v in boundary.points_xy:
            ground = self.projection.project(u, v)
            if ground is None or not 3 <= ground[1] <= 14:
                continue
            row, col = int(round(v)), int(round(u))
            if not (0 <= row < height and 0 <= col < width):
                continue
            window = hsv[row, max(0, col - 3):col + 4]
            hue, saturation, value = window[int(np.argmax(window[:, 1]))]
            total += 1
            yellow += (YELLOW_HUE[0] <= hue <= YELLOW_HUE[1]
                       and saturation >= YELLOW_MIN_SATURATION and value >= YELLOW_MIN_VALUE)
        return bool(total >= 4 and yellow >= total / 2)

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
