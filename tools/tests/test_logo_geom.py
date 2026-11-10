"""tools/logo_geom.py: the path flattening and polygon helpers behind build-bars.py (and LogoRays.swift)."""
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
import logo_geom  # noqa: E402


class ParsePathTests(unittest.TestCase):
    def test_absolute_and_relative_lines(self):
        square = [(0, 0), (10, 0), (10, 10), (0, 10)]
        self.assertEqual(logo_geom.parse_path("M0 0 L10 0 L10 10 L0 10 Z"), square)
        self.assertEqual(logo_geom.parse_path("m0 0 l10 0 v10 h-10 z"), square)
        # Pairs after a move are lines.
        self.assertEqual(logo_geom.parse_path("M0 0 10 0 10 10"), square[:3])
        self.assertEqual(logo_geom.parse_path("m1 1 2 0"), [(1, 1), (3, 1)])

    def test_cubic_is_flattened_to_its_end_point(self):
        pts = logo_geom.parse_path("M0 0 c0 5 10 5 10 0")
        self.assertEqual(len(pts), 1 + logo_geom.FLATTEN_STEPS)
        self.assertEqual(pts[-1], (10, 0))
        self.assertTrue(all(0 <= x <= 10 and 0 <= y <= 5 for x, y in pts))

    def test_unsupported_command(self):
        with self.assertRaises(ValueError):
            logo_geom.parse_path("M0 0 Q1 1 2 2")


class PolygonTests(unittest.TestCase):
    square = [(-1, -1), (1, -1), (1, 1), (-1, 1)]

    def test_area(self):
        self.assertAlmostEqual(logo_geom.area(self.square), 4)
        self.assertAlmostEqual(logo_geom.area(self.square[::-1]), -4)

    def test_clip_wedge_quarter(self):
        # Angles run clockwise from up (SVG y is down): 0°–90° is the top-right quarter.
        piece = logo_geom.clip_wedge(self.square, (0, 0), 0, 90)
        self.assertAlmostEqual(abs(logo_geom.area(piece)), 1)
        self.assertTrue(all(x >= -1e-9 and y <= 1e-9 for x, y in piece))

    def test_simplify_drops_collinear_points(self):
        ring = [(0, 0), (5, 0), (10, 0), (10, 5), (10, 10), (5, 10), (0, 10), (0, 5)]
        self.assertEqual(logo_geom.simplify(ring, 0.01), [(0, 0), (10, 0), (10, 10), (0, 10)])


if __name__ == "__main__":
    unittest.main()
