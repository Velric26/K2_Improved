import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import chute_pa
from chute_pa import STROKES_PER_WIPE, Search, check_stroke, flow_groups, rank
from printer import Printer
from test_fakes import EXTRUDER, FIXTURES, FakeMoonraker, stroke_flow


def run_search(best, seed=500, flow=20.):
    """Drive a Search with a synthetic chute whose score grows with the distance from best (in k)."""
    search = Search(flow, seed)
    while not search.done:
        search.advance()
        for k in sorted(search.pending()):
            error = abs(k - best) / 1000 + .05
            for repeat in (1, 2):
                search.captures.append({"k": k, "repeat": repeat, "scores": [error, error]})
    return search.result()


class GroupTest(unittest.TestCase):
    def test_close_flows_share_one_search_and_peaks_are_capped(self):
        flows, group = flow_groups([20.16, 21.84, 25.19, 21.84, 10.08], 24.)
        self.assertEqual(len(flows), 3)
        self.assertAlmostEqual(flows[0], 10.08)
        self.assertAlmostEqual(flows[1], (20.16 + 21.84 + 21.84) / 3)
        self.assertEqual(flows[2], 24.)
        self.assertEqual(group, [1, 1, 2, 1, 0])

    def test_low_flows_are_raised_and_capped_groups_merge(self):
        self.assertEqual(flow_groups([3., 30., 40.], 24.), ([chute_pa.MIN_FLOW, 24.], [0, 1, 1]))


class SearchTest(unittest.TestCase):
    def test_widens_then_refines_to_the_best_pa(self):
        result = run_search(853)
        self.assertAlmostEqual(result["pa"], .0855, delta=.0006)
        self.assertIsInstance(result["captures"][0]["k"], int)
        self.assertEqual(result["captures"][0]["pa"], result["captures"][0]["k"] / 10000)

    def test_uses_the_limit_when_the_best_pa_is_beyond_it(self):
        result = run_search(2000, seed=1400)
        self.assertEqual(result["pa"], .15)
        self.assertTrue(result["capped"])

    def test_a_flat_search_without_a_bracketed_best_has_no_pa(self):
        search = Search(20., 500)
        search.advance()
        for k in sorted(search.pending()):
            search.captures += [{"k": k, "repeat": r, "scores": None} for r in (1, 2)]
        search.advance()
        self.assertTrue(search.done)
        self.assertIsNone(search.result()["pa"])


class RecordedRunTest(unittest.TestCase):
    """The Dec 3 PETG Auto PA run: 18 strokes at 20.155 mm³/s, chosen 0.0530 by the engine before this one."""

    def setUp(self):
        self.run = json.loads((FIXTURES / "petg_b_auto_pa_scores.json").read_text(encoding="utf-8"))

    def test_ranking_the_recorded_scores_gives_the_same_pa(self):
        _, choice = rank(self.run["captures"])
        self.assertEqual(choice["k"] / 10000, self.run["selected_pa"])

    def test_the_search_widens_below_a_best_first_candidate_at_the_edge(self):
        # The old engine could not leave its first ±0.010 window; its best first candidate, 0.0550, was the
        # lowest. Seeded at the same 0.0650, this engine asks for 0.0450 and 0.0500 next.
        search = Search(self.run["flow_mm3_s"], 650)
        search.advance()
        first = search.pending()
        search.captures = [c for c in self.run["captures"] if c["k"] in first]
        search.advance()
        self.assertEqual((search.stage, search.pending()), ("widen", {450, 500}))


class StrokeLimitTest(unittest.TestCase):
    def test_refuses_what_the_printer_would_refuse(self):
        check_stroke(EXTRUDER, 1.75, 40.)
        with self.assertRaisesRegex(RuntimeError, "filament diameter"):
            check_stroke(EXTRUDER, 2.85, 20.)
        with self.assertRaisesRegex(RuntimeError, "extrusion limits"):
            check_stroke({**EXTRUDER, "max_extrude_only_velocity": 10.}, 1.75, 30.)
        with self.assertRaisesRegex(RuntimeError, "extrusion limits"):
            check_stroke({**EXTRUDER, "max_extrude_cross_section": 10.}, 1.75, 20.)


class MeasureTest(unittest.TestCase):
    def test_each_flow_finds_its_own_pa_through_the_printer(self):
        best = {10.: 850, 24.: 600}
        fake = FakeMoonraker()
        with tempfile.TemporaryDirectory() as folder:
            printer = Printer(fake, "B", "PETG", 240, Path(folder))
            printer.send("M109 S240")
            printer.wipe = Mock(wraps=printer.wipe)

            def score(_data):
                k = round(fake.state["extruder"]["pressure_advance"] * 10000)
                error = abs(k - best[stroke_flow(fake.sent)]) / 100 + .05
                return {"rise": {"rms": error}, "fall": {"rms": error}, "quality": {}}

            report = {}
            with patch.object(chute_pa, "score_edges", side_effect=score):
                results = chute_pa.measure(printer, [10., 24.], 530, 1.75, "t", report, Mock(), "Test")
        self.assertEqual([entry["pa"] for entry in results], [.085, .06])
        strokes = fake.lines("STOCK_PA_DIRECT_STROKE")
        self.assertEqual(report["strokes"], len(strokes))
        self.assertEqual(printer.wipe.call_count, (len(strokes) - 1) // STROKES_PER_WIPE)
        self.assertEqual(len(fake.removed), len(strokes))
        self.assertTrue(all(" FLOW=" in line and "BAND" not in line for line in strokes))
        self.assertEqual(report["searches"], results)


if __name__ == "__main__":
    unittest.main()
