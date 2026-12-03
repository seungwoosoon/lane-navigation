"""Confirm the current lane by counting lane lines out to the road's ends.

Lines are counted from the vehicle outwards and the count stops at an *anchor*:
the centre line on the left (the first line that is not white paint), the road edge
(curb) on the right. Lines past the centre line belong to the opposite direction and
are never counted. A line whose paint cannot be seen stops the count without a result,
so road surface is never mistaken for the centre line.

    left:  car in lane k  ->  k - 1 white lines, then the yellow centre line
    right: car in lane k  ->  N - k white lines, then the road edge   (N = map lanes)

Both sides together are the total check: left lane == right lane  <=>  k + m - 1 == N.
Each count is also checked against the anchor's distance, so a line hidden by a
vehicle (count too small) or a crack read as a line (count too large) is rejected
instead of moving the lane.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class SideLine:
    """A detected lane line, metres right (+) or left (-) of the vehicle centre at 6 m ahead.

    anchor means the centre line (not white) for left lines and the road edge for right lines.
    unclear means the paint colour could not be read. saturation/contrast are for tuning only.
    """

    offset_m: float
    anchor: bool = False
    unclear: bool = False
    saturation: float | None = None
    contrast: float | None = None


@dataclass(frozen=True)
class LaneCount:
    lane: int | None          # 1 = leftmost lane of the travel direction
    left_lane: int | None     # from the centre line side
    right_lane: int | None    # from the road edge side
    left_lines: int | None    # lines up to and including the centre line
    right_lines: int | None   # lines up to and including the road edge
    evidence: str


def own_lane_scale(left: list[SideLine], right: list[SideLine], lane_width_m: float) -> float | None:
    """Map lane width divided by the measured gap between the nearest left and right lines.

    The two nearest lines bound the vehicle's own lane, so their gap should equal the map lane
    width. Multiplying offsets by this corrects a camera calibration that stretches distances.
    """
    lefts = [line.offset_m for line in left if line.offset_m < 0]
    rights = [line.offset_m for line in right if line.offset_m > 0]
    if not lefts or not rights or lane_width_m <= 0:
        return None
    gap = min(rights) - max(lefts)
    return lane_width_m / gap if 0.7 * lane_width_m <= gap <= 1.7 * lane_width_m else None


def scale_lines(lines: list[SideLine], scale: float) -> list[SideLine]:
    return [SideLine(line.offset_m * scale, line.anchor, line.unclear) for line in lines]


def merge_lines(lines: list[SideLine], min_gap_m: float = 0.9) -> list[SideLine]:
    """Join detections closer than a lane line pair (double centre line, duplicate outputs)."""
    merged: list[SideLine] = []
    for line in sorted(lines, key=lambda item: abs(item.offset_m)):
        if merged and abs(abs(line.offset_m) - abs(merged[-1].offset_m)) < min_gap_m:
            last = merged[-1]
            merged[-1] = SideLine(last.offset_m, last.anchor or line.anchor, last.unclear and line.unclear)
        else:
            merged.append(line)
    return merged


def _side(lines: list[SideLine], lane_width_m: float) -> tuple[int | None, str]:
    """Lanes from the vehicle to the anchor, counting the vehicle's own lane."""
    for index, line in enumerate(lines):
        if line.unclear and not line.anchor:
            return None, "unclear_line"
        if not line.anchor:
            continue
        counted = index + 1
        by_distance = int(abs(line.offset_m) // lane_width_m) + 1
        return (counted, "ok") if counted == by_distance else (None, "count_distance_mismatch")
    return None, "no_anchor"


def count_lane(left: list[SideLine], right: list[SideLine], total_lanes: int,
               lane_width_m: float = 3.2) -> LaneCount:
    if total_lanes < 1 or lane_width_m <= 0:
        raise ValueError("Expected at least one map lane and a positive lane width")
    left = merge_lines([line for line in left if line.offset_m < 0])
    right = merge_lines([line for line in right if line.offset_m > 0])

    left_count, left_note = _side(left, lane_width_m)
    right_count, right_note = _side(right, lane_width_m)
    left_lane = left_count if left_count is not None and left_count <= total_lanes else None
    right_lane = total_lanes - right_count + 1 if right_count is not None and right_count <= total_lanes else None
    if left_count is not None and left_lane is None:
        left_note = "count_exceeds_map"
    if right_count is not None and right_lane is None:
        right_note = "count_exceeds_map"

    if left_lane is not None and right_lane is not None:
        if left_lane == right_lane:
            return LaneCount(left_lane, left_lane, right_lane, left_count, right_count, "lane_count_both")
        return LaneCount(None, left_lane, right_lane, left_count, right_count, "lane_count_conflict")
    if left_lane is not None:
        return LaneCount(left_lane, left_lane, None, left_count, right_count, "lane_count_centre_line")
    if right_lane is not None:
        return LaneCount(right_lane, None, right_lane, left_count, right_count, "lane_count_road_edge")
    return LaneCount(None, None, None, left_count, right_count, f"left_{left_note}/right_{right_note}")
