import json
import unittest

from scoring import MAX_EDGE_GAP, read_cycle, score_edges
from test_fakes import FIXTURES

GOOD = "stock_pa_direct_b_ref_125810_530_P1.json"  # PETG 1B at PA 0.0530, the Dec 3 Auto PA result.
HIGH = "stock_pa_direct_b_ref_125810_750_P1.json"  # The same flow at PA 0.0750.


def capture(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


class RecordedStrokeTest(unittest.TestCase):
    def test_recorded_strokes_score_as_they_did_on_the_printer(self):
        scores = {c["file"]: c["scores"] for c in
                  json.loads((FIXTURES / "petg_b_auto_pa_scores.json").read_text(encoding="utf-8"))["captures"]}
        for name in (GOOD, HIGH):
            result = score_edges(capture(name))
            self.assertEqual([result["rise"]["rms"], result["fall"]["rms"]], scores[name])
            self.assertTrue(all(result["quality"][edge]["usable"] for edge in ("rise", "fall")))

    def test_too_much_pa_overshoots_the_rise(self):
        good, high = score_edges(capture(GOOD)), score_edges(capture(HIGH))
        self.assertGreater(high["rise"]["signed_s"], good["rise"]["signed_s"])

    def test_a_sample_gap_at_one_edge_leaves_only_the_other_edge(self):
        data = capture(GOOD)
        _, _, rise, _, _, _ = read_cycle(data)[0]
        data["samples"] = [s for s in data["samples"] if not rise - .002 < s[0] < rise + MAX_EDGE_GAP]
        result = score_edges(data)
        self.assertIsNone(result["rise"])
        self.assertEqual(result["quality"]["rise"]["reason"], "sample_gap_at_transition")
        self.assertIsNotNone(result["fall"])

    def test_a_stroke_at_another_feed_is_not_scored(self):
        data = capture(GOOD)
        data["filament_feed_mm_s"] = [2., 5., 2.]
        result = score_edges(data)
        self.assertEqual((result["rise"], result["fall"]), (None, None))
        self.assertEqual(result["quality"]["rise"]["reason"], "no_matching_motion")


if __name__ == "__main__":
    unittest.main()
