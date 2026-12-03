import json
import unittest

from src.lane_count import SideLine, count_lane, merge_lines, own_lane_scale, scale_lines
from src.lane_tracking import LaneSnapshot, replay_count_tracking

W = 3.2  # lane width used in these synthetic roads


class CountLaneTests(unittest.TestCase):
    def test_lines_past_the_centre_line_are_not_counted(self):
        # Car in lane 2 of 4: one white line, the yellow centre line, then opposite-direction lines.
        left = [SideLine(-1.6), SideLine(-4.8, anchor=True), SideLine(-8.0), SideLine(-11.0)]
        result = count_lane(left, [], total_lanes=4, lane_width_m=W)
        self.assertEqual((2, 2, "lane_count_centre_line"), (result.lane, result.left_lines, result.evidence))

    def test_road_edge_counts_from_the_right(self):
        # Car in lane 3 of 4: one white line, then the edge line beside the curb.
        result = count_lane([], [SideLine(1.6), SideLine(4.8, anchor=True)], total_lanes=4, lane_width_m=W)
        self.assertEqual((3, 2, "lane_count_road_edge"), (result.lane, result.right_lines, result.evidence))

    def test_both_ends_must_match_the_map_total(self):
        left = [SideLine(-1.6), SideLine(-4.8, anchor=True)]
        right = [SideLine(1.6), SideLine(4.8, anchor=True)]
        agree = count_lane(left, right, total_lanes=3, lane_width_m=W)   # 2 + 2 - 1 == 3
        self.assertEqual((2, "lane_count_both"), (agree.lane, agree.evidence))
        conflict = count_lane(left, right, total_lanes=4, lane_width_m=W)
        self.assertEqual((None, 2, 3, "lane_count_conflict"),
                         (conflict.lane, conflict.left_lane, conflict.right_lane, conflict.evidence))

    def test_hidden_line_is_rejected_by_distance(self):
        # The white line at -1.6 m is hidden by a car, so counting alone would say lane 1.
        result = count_lane([SideLine(-4.8, anchor=True)], [], total_lanes=4, lane_width_m=W)
        self.assertIsNone(result.lane)
        self.assertIn("count_distance_mismatch", result.evidence)

    def test_double_centre_line_counts_once(self):
        left = [SideLine(-1.6), SideLine(-4.7, anchor=True), SideLine(-5.0, anchor=True), SideLine(-8.1)]
        self.assertEqual(2, len(merge_lines(left[1:3] + left[:1])))
        self.assertEqual(2, count_lane(left, [], total_lanes=3, lane_width_m=W).lane)

    def test_count_beyond_map_lanes_is_rejected(self):
        left = [SideLine(-1.6), SideLine(-4.8), SideLine(-8.0, anchor=True)]
        result = count_lane(left, [], total_lanes=2, lane_width_m=W)
        self.assertIsNone(result.lane)
        self.assertIn("count_exceeds_map", result.evidence)

    def test_unclear_line_stops_the_count_without_a_lane(self):
        left = [SideLine(-1.6, unclear=True), SideLine(-4.8, anchor=True)]
        result = count_lane(left, [], total_lanes=4, lane_width_m=W)
        self.assertIsNone(result.lane)
        self.assertIn("unclear_line", result.evidence)

    def test_no_anchor_means_no_lane(self):
        result = count_lane([SideLine(-1.6), SideLine(-4.8)], [SideLine(1.6)], total_lanes=4, lane_width_m=W)
        self.assertIsNone(result.lane)


class CountTrackingTests(unittest.TestCase):
    ROAD = ("a1", "a2", "a3")
    NEXT = ("b1", "b2", "b3")
    SUCCESSORS = {"a1": ("b1",), "a2": ("b2",), "a3": ("b3",)}
    NUMBERS = {"a1": "1", "a2": "2", "a3": "3", "b1": "1", "b2": "2", "b3": "3"}

    def run_track(self, rows):
        snapshots = [LaneSnapshot(t, lanes, counted, frozenset(), crossing, True) for t, lanes, counted, crossing in rows]
        return replay_count_tracking(snapshots, self.SUCCESSORS, self.NUMBERS, votes_required=3)

    def test_three_matching_counts_confirm_then_map_links_carry_the_lane(self):
        rows = [(0.0, self.ROAD, "a2", None), (0.2, self.ROAD, "a2", None), (0.4, self.ROAD, "a2", None),
                (0.6, self.ROAD, None, None), (0.8, self.NEXT, None, None)]
        replay = self.run_track(rows)
        self.assertEqual([None, None, 2, 2, 2], [r.display_lane for r in replay])
        self.assertEqual(["lane_count", "map_link_continuity", "map_link_continuity"],
                         [r.evidence for r in replay[2:]])

    def test_counts_continue_across_a_link_boundary(self):
        rows = [(0.0, self.ROAD, "a1", None), (0.2, self.ROAD, "a1", None), (0.4, self.NEXT, "b1", None)]
        self.assertEqual(1, self.run_track(rows)[-1].display_lane)

    def test_repeated_count_corrects_a_wrong_lane(self):
        rows = [(t / 5, self.ROAD, "a2", None) for t in range(3)] + [(t / 5, self.ROAD, "a3", None) for t in range(3, 6)]
        replay = self.run_track(rows)
        self.assertEqual([2, 2, 2, 3], [r.display_lane for r in replay[2:]])
        self.assertEqual("lane_count_correction", replay[-1].evidence)

    def test_crossing_moves_the_lane_and_drops_old_counts(self):
        rows = [(0.0, self.ROAD, "a2", None), (0.2, self.ROAD, "a2", None), (0.4, self.ROAD, "a2", None),
                (0.6, self.ROAD, "a2", "LEFT"), (0.8, self.ROAD, "a2", None)]
        replay = self.run_track(rows)
        self.assertEqual([1, 1], [r.display_lane for r in replay[3:]])
        self.assertEqual("confirmed_camera_crossing", replay[3].evidence)


try:
    import cv2
    import numpy as np
except ImportError:  # vision tests need OpenCV
    cv2 = None


@unittest.skipIf(cv2 is None, "OpenCV is not installed")
class CentreLineColourTests(unittest.TestCase):
    def setUp(self):
        from src.approach_vision import ApproachVision
        from src.bev import GroundProjection
        projection = GroundProjection(1280, 720, 1.59, 112, -36, 4.6, 25)
        self.vision = ApproachVision(projection, -0.4375)
        # Pixels of a straight ground line 2 m left of the lens, 3-14 m ahead.
        self.points = []
        for v in range(380, 720, 6):
            best = None
            for u in range(1280):
                ground = projection.project(u, v)
                if ground and 3 <= ground[1] <= 14 and (best is None or abs(ground[0] + 2) < abs(best[1][0] + 2)):
                    best = (u, ground)
            if best and abs(best[1][0] + 2) < .1:
                self.points.append((float(best[0]), float(v)))
        self.assertGreater(len(self.points), 8)

    def observation(self):
        from src.contracts import CameraObservation, PixelBoundary
        boundary = PixelBoundary("0", tuple(self.points), True)
        return CameraObservation("left", 1, 0, 1280, 720, (boundary,))

    def painted(self, bgr):
        image = np.full((720, 1280, 3), 90, np.uint8)
        for u, v in self.points:
            image[int(v), int(u) - 2:int(u) + 3] = bgr
        return image

    def test_yellow_line_is_the_centre_line(self):
        lines = self.vision.side_lines(self.painted((30, 200, 230)), self.observation(), "left")
        self.assertEqual(1, len(lines))
        self.assertTrue(lines[0].anchor)
        self.assertAlmostEqual(-2.44, lines[0].offset_m, delta=.15)
        # Results go straight into the output JSON: plain Python types only (not numpy.bool_).
        self.assertIs(type(lines[0].anchor), bool)
        json.dumps([[lines[0].offset_m, lines[0].anchor]])

    def test_white_line_is_not(self):
        lines = self.vision.side_lines(self.painted((235, 235, 235)), self.observation(), "left")
        self.assertFalse(lines[0].anchor)
        self.assertFalse(lines[0].unclear)

    def test_faded_yellow_is_still_not_white(self):
        lines = self.vision.side_lines(self.painted((120, 190, 210)), self.observation(), "left")
        self.assertTrue(lines[0].anchor)

    def test_line_without_visible_paint_is_unclear_not_centre(self):
        # The detector's points fall on bare road: that must not read as "not white".
        lines = self.vision.side_lines(np.full((720, 1280, 3), 90, np.uint8), self.observation(), "left")
        self.assertEqual((False, True), (lines[0].anchor, lines[0].unclear))



class DistanceScaleTests(unittest.TestCase):
    def test_nearest_lines_rescale_a_stretched_camera(self):
        # Real run: nearest lines at -2.2 / +2.25 m (4.45 m apart) on 3.4 m map lanes.
        left, right = [SideLine(-2.2), SideLine(-6.6, anchor=True)], [SideLine(2.25)]
        scale = own_lane_scale(left, right, 3.4)
        self.assertAlmostEqual(3.4 / 4.45, scale, places=3)
        # Unscaled, the centre line at -6.6 m reads as lane 2 of 3.4 m lanes -> floor(6.6/3.4)+1 = 2 ok,
        # but the count check must use the corrected distance (-5.04 m) to stay consistent.
        self.assertEqual(2, count_lane(scale_lines(left, scale), [], 4, 3.4).lane)

    def test_implausible_gap_gives_no_scale(self):
        self.assertIsNone(own_lane_scale([SideLine(-2.2)], [SideLine(0.1)], 3.4))   # 2.3 m: too narrow
        self.assertIsNone(own_lane_scale([SideLine(-2.2)], [], 3.4))


@unittest.skipIf(cv2 is None, "OpenCV is not installed")
class CountRangeTests(unittest.TestCase):
    def test_range_option_reaches_far_lines_without_changing_crossing_offsets(self):
        from src.approach_vision import ApproachVision
        from src.bev import GroundProjection
        from src.contracts import CameraObservation, PixelBoundary
        projection = GroundProjection(1280, 720, 1.59, 112, -36, 4.6, 25)
        points = []
        for v in range(300, 720, 4):
            best = None
            for u in range(1280):
                ground = projection.project(u, v)
                if ground and 3 <= ground[1] <= 14 and (best is None or abs(ground[0] + 12.5) < abs(best[1][0] + 12.5)):
                    best = (u, ground)
            if best and abs(best[1][0] + 12.5) < .15:
                points.append((float(best[0]), float(v)))
        observation = CameraObservation("left", 1, 0, 1280, 720, (PixelBoundary("0", tuple(points), True),))
        image = np.full((720, 1280, 3), 90, np.uint8)
        near = ApproachVision(projection, -0.4375)
        far = ApproachVision(projection, -0.4375, count_range_m=16)
        self.assertEqual([], near.side_lines(image, observation, "left"))
        self.assertEqual(1, len(far.side_lines(image, observation, "left")))
        self.assertEqual(near._offsets(observation), far._offsets(observation))  # crossing input unchanged



if __name__ == "__main__":
    unittest.main()
