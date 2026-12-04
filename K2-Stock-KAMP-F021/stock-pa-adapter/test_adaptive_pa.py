import json
import math
import unittest
from unittest.mock import Mock, patch

from adaptive_pa_motion import COUPON_CENTER, coupon_span, wall_ring
from run_adaptive_pa import FOUNDATION_RAMP, RESET_OBJECTS, START_PRINT_TIMEOUT, TOWER_OBJECT
from run_adaptive_pa import FEATURES, fan_commands, first_layer_paths, grid, layout, prepare_bed, print_first_layer
from run_adaptive_pa import print_foundation, print_settings, rank
from run_adaptive_pa import measure, score_printed_wall, start_print_line
import run_adaptive_pa


class AdaptivePATest(unittest.TestCase):
    def setUp(self):
        self.request = {
            "max_flow_mm3_s": 26., "filament_diameter_mm": 1.75, "pa_seed": .045,
            "loops": {"outer_wall": {"flow": 16.67, "speed": 100, "acceleration": 5000, "corner_velocity": 8},
                      "inner_wall": {"flow": 23., "speed": 138, "acceleration": 5000, "corner_velocity": 8},
                      "slowed_outer_wall": {"flow": 8.33, "speed": 50, "acceleration": 5000, "corner_velocity": 8},
                      "sparse_infill": {"flow": 20., "speed": 120, "acceleration": 12000, "corner_velocity": 12},
                      "solid_infill": {"flow": 23., "speed": 138, "acceleration": 12000, "corner_velocity": 12}},
        }

    def test_grid_keeps_each_feature_at_its_real_settings_outside_in(self):
        result = grid(self.request, 40)
        self.assertEqual([p["feature"] for p in result], [f for f in FEATURES if f in self.request["loops"]])
        self.assertEqual([(p["flow"], p["acceleration"]) for p in result],
                         [(16.67, 5000), (23., 5000), (23., 12000), (20., 12000), (8.33, 5000)])

    def test_layout_insets_outside_in_and_prints_walls_in_slicer_order(self):
        loops = layout([dict(loop) for loop in grid(self.request, 40)], .3, False)
        self.assertEqual([loop["feature"] for loop in loops],
                         ["inner_wall", "outer_wall", "solid_infill", "sparse_infill", "slowed_outer_wall"])
        insets = {loop["feature"]: loop["inset"] for loop in loops}
        self.assertEqual(insets["outer_wall"], 0.)
        self.assertTrue(0 < insets["inner_wall"] < insets["solid_infill"] < insets["sparse_infill"]
                        < insets["slowed_outer_wall"] < 3)
        self.assertEqual(layout([dict(loop) for loop in grid(self.request, 40)], .3, True)[0]["feature"], "outer_wall")

    def test_actual_tower_outline_and_perimeter_spacing(self):
        start, outer = wall_ring(70, 0, 15.08, 200, 1.75)
        _, inner = wall_ring(70, .42, 15.08, 200, 1.75)
        self.assertEqual(start, (COUPON_CENTER, COUPON_CENTER + 35))
        self.assertEqual([tuple(move[:2]) for move in outer],
                         [(95, 164.75), (95, 130), (130, 95), (165, 130), (165, 164.75), start])
        self.assertAlmostEqual(inner[0][0], outer[0][0] + .42)
        self.assertEqual(len(inner), len(outer))
        first, second = outer[:2]
        self.assertAlmostEqual(first[2] / math.dist(start, first[:2]), second[2] / math.dist(first[:2], second[:2]))

    def test_an_acceleration_needs_two_flows_for_orca(self):
        del self.request["loops"]["solid_infill"]
        with self.assertRaisesRegex(ValueError, "single flow"):
            grid(self.request, 40)

    def test_rejects_setting_past_geometry_or_filament_limit(self):
        with self.assertRaisesRegex(ValueError, "exceeds"):
            grid(self.request, 20)
        with self.assertRaisesRegex(ValueError, "longer straight"):
            coupon_span([{"speed": 400., "acceleration": 500.}])

    def test_print_settings_default_and_reject_out_of_range(self):
        settings = print_settings({"bed_temperature_c": 70, "print_settings": {"z_hop_mm": .4}})
        self.assertEqual((settings["z_hop_mm"], settings["deretraction_speed_mm_s"]), (.4, 30.))
        self.assertEqual(settings["bed_temperature_other_c"], 70)
        with self.assertRaisesRegex(ValueError, "z hop"):
            print_settings({"print_settings": {"z_hop_mm": 5}})

    def test_fan_follows_orca_cooling_for_the_layer_time(self):
        settings = print_settings({"print_settings": {"fan_min_percent": 10, "fan_max_percent": 30,
                                                      "fan_cooling_layer_time_s": 30, "slow_down_layer_time_s": 1,
                                                      "aux_fan_percent": 50}})
        self.assertEqual(fan_commands(settings, 1, 10), ("M106 S0", "M106 P2 S0"))
        self.assertEqual(fan_commands(settings, 5, 40), ("M106 S26", "M106 P2 S128"))
        self.assertEqual(fan_commands(settings, 5, .5), ("M106 S76", "M106 P2 S128"))
        self.assertEqual(fan_commands(settings, 5, 15.5)[0], "M106 S51")

    def test_first_layer_primes_with_a_separate_skirt_and_uses_brim_settings(self):
        flow, skirt, borders = first_layer_paths(.62, .3, [0., .53, 1.1])
        self.assertEqual(len(borders) - 3, 18)
        self.assertAlmostEqual(-borders[0], 10., places=0)
        self.assertAlmostEqual(borders[0] - skirt - .62, 2.)
        self.assertEqual(borders[-3:], (1.1, .53, 0.))
        expected = (skirt, *borders)
        sweep = Mock()
        sweep.status.return_value = {"toolhead": {"max_accel": 20000, "max_accel_to_decel": 20000}}
        with patch("run_adaptive_pa.print_ring") as ring:
            print_first_layer(sweep, 70, expected, flow, 1.75, .3)
        self.assertEqual([call.args[2] for call in ring.call_args_list], list(expected))
        self.assertEqual(sweep.send.call_args_list[0].args[:3],
                         ("M106 S0", "M106 P2 S0", "SET_VELOCITY_LIMIT ACCEL=500 ACCEL_TO_DECEL=250"))
        self.assertIn("ADVANCE=0", sweep.send.call_args_list[0].args[3])
        self.assertEqual(sweep.send.call_args.args, ("SET_VELOCITY_LIMIT ACCEL=20000 ACCEL_TO_DECEL=20000",))

    def test_foundation_ramps_every_loop_before_measuring(self):
        sweep = Mock()
        sweep.status.return_value = {"toolhead": {"max_accel": 20000, "max_accel_to_decel": 20000}}
        loops = layout([dict(loop) for loop in grid(self.request, 40)], .2, False)
        with patch("run_adaptive_pa.print_ring") as ring, patch("run_adaptive_pa.print_prime_tower") as prime:
            used = print_foundation(sweep, 170, loops, 1.75, .3, .2, .045, .97)
        self.assertEqual(used, len(FOUNDATION_RAMP))
        self.assertEqual(prime.call_count, used)
        rings = [call.args for call in ring.call_args_list]
        self.assertEqual(len(rings), len(loops) * used)
        for z in {r[6] for r in rings}:
            self.assertIn(round(z, 6), (.5, .7, .9))
        # Each ring keeps its loop's line width, with the flow ratio, at the slower speed.
        self.assertAlmostEqual(rings[0][3] / rings[0][4], loops[0]["flow"] * .97 / loops[0]["speed"])
        accels = [c.args[0] for c in sweep.send.call_args_list[:-1]]
        self.assertEqual(accels, ["SET_VELOCITY_LIMIT ACCEL=1000 ACCEL_TO_DECEL=500",
                                  "SET_VELOCITY_LIMIT ACCEL=1500 ACCEL_TO_DECEL=750",
                                  "SET_VELOCITY_LIMIT ACCEL=2000 ACCEL_TO_DECEL=1000"])
        self.assertEqual(sweep.send.call_args.args, ("SET_VELOCITY_LIMIT ACCEL=20000 ACCEL_TO_DECEL=20000",))

    def probe(self, mesh_min, mesh_max, line="START_PRINT EXTRUDER_TEMP=250 BED_TEMP=100 MATERIAL=ABS"):
        skirt = [(72.4, 63.0, 0), (187.6, 187.6, 0)]
        sweep = Mock()
        sweep.idle.return_value = True
        defined = []

        def read(path):
            if "exclude_object" in path:
                polygon = json.loads(sweep.send.call_args.args[-1].split("POLYGON=")[1])
                defined.append(polygon)
                status = {"exclude_object": {"objects": [{"name": TOWER_OBJECT, "polygon": polygon}]}}
            else:
                status = {"bed_mesh": {"profile_name": "default", "mesh_min": mesh_min, "mesh_max": mesh_max,
                                       "probed_matrix": [[0.] * 9] * 9},
                          "configfile": {"settings": {"bed_mesh": {"mesh_min": [5, 5], "mesh_max": [255, 255]}}}}
            return {"result": {"status": status}}

        sweep.read.side_effect = read
        report = {}
        result = prepare_bed(sweep, skirt, line, report, Mock())
        self.sends = [call for call in sweep.send.call_args_list]
        self.sweep, self.report, self.defined = sweep, report, defined
        return result

    def test_startup_runs_the_printers_start_print_with_the_tower_as_mesh_object(self):
        line = "START_PRINT EXTRUDER_TEMP=250 BED_TEMP=100 MATERIAL=ABS CHAMBER_TEMP=55 CHAMBER_MIN=50"
        self.probe([71, 62], [189, 189], line)
        define, start, reset = self.sends
        self.assertEqual(define.args[0], RESET_OBJECTS)
        self.assertIn(f"NAME={TOWER_OBJECT}", define.args[1])
        self.assertEqual(self.defined[0], [[71.4, 62.0], [188.6, 62.0], [188.6, 188.6], [71.4, 188.6]])
        self.assertEqual(start.args, ("G90", line, "M400"))
        self.assertEqual(start.kwargs["timeout"], START_PRINT_TIMEOUT)
        self.assertEqual(reset.args, (RESET_OBJECTS,))
        self.assertEqual(self.report["start_print"], line)
        self.sweep.park_after_purge.assert_called_once()

    def test_start_print_line_matches_orca_machine_start_gcode(self):
        self.assertEqual(start_print_line(250, "ABS", 100, 55, 50),
                         "START_PRINT EXTRUDER_TEMP=250 BED_TEMP=100 MATERIAL=ABS CHAMBER_TEMP=55 CHAMBER_MIN=50")
        self.assertEqual(start_print_line(240, "PETG", 80),
                         "START_PRINT EXTRUDER_TEMP=240 BED_TEMP=80 MATERIAL=PETG")

    def test_mesh_rounded_inside_the_margin_still_covers_the_skirt(self):
        # KAMP stopped 0.05 mm short of the 1 mm margin on a real 20 mm brim run.
        self.assertEqual(self.probe([71.38, 62.01], [188.58, 188.57])["probe_count"], [9, 9])
        with self.assertRaisesRegex(RuntimeError, "did not cover"):
            self.probe([72.5, 62.01], [188.58, 188.57])
        with self.assertRaisesRegex(RuntimeError, "did not cover"):
            self.probe([71.38, 62.01], [188.58, 187.5])

    def test_scores_both_directions_and_records_cruise_and_corner_flow(self):
        area = math.pi * (.875 ** 2)
        moves = [[.35, .1, 0, 100]]
        for start in (.45, .93, 1.41):
            moves.append([start, .30, 10, 0])
            if start < 1.41:
                moves.extend([[start + .30, .09, 10, -100], [start + .39, .09, 1, 100]])
        moves.append([1.71, .1, 10, -100])
        plan = {"filament_diameter_mm": 1.75, "wall_flow_mm3_s": 10 * area,
                "xy_speed": 250, "xy_acceleration": 2500}
        data = {"moves": moves, "planned_segments": plan, "samples": []}
        for n in range(1900):
            t = n / 1000
            v = next((v + a * (t - start) for start, elapsed, v, a in moves if start <= t < start + elapsed), 0)
            data["samples"].append((t, 100000 + 6000 * v))
        scores, flow, error = score_printed_wall(data)
        self.assertIsNone(error)
        self.assertEqual(len(scores), 2)
        self.assertLess(max(scores), .1)
        self.assertAlmostEqual(flow["cruise_mm3_s"], 10 * area)
        self.assertEqual(flow["corner_flow_mm3_s"], [area, area])
        self.assertEqual(len(flow["usable_corners"]), 2)
        plan["xy_acceleration"] = 1700
        self.assertEqual(score_printed_wall(data)[2], "insufficient_usable_corners")
        plan["wall_flow_mm3_s"] = 12 * area
        self.assertEqual(score_printed_wall(data)[2], "target_flow_not_reached")

    def test_ranking_favors_a_balanced_repeated_candidate(self):
        captures = [{"pa": pa, "scores": scores} for pa, scores, count in (
            (.040, [.05, .20], 2), (.045, [.09, .09], 2), (.050, [.01, .01], 1)) for _ in range(count)]
        rows, winner = rank(captures)
        self.assertEqual(len(rows), 2)
        self.assertEqual(winner["pa"], .045)


class PrimeTowerTest(unittest.TestCase):
    def test_u_wall_hangs_from_the_innermost_loop_and_starts_at_the_park_point(self):
        import run_adaptive_pa as r
        span, wall = 85., (.75, .5)
        lines = r.prime_tower_gcode(span, wall, .15, 40, 1.75, 3.0, .3, unretract=(1., 30.))
        self.assertIn("G1 E1.000 F1800", lines)
        park = r.prime_start(span)
        self.assertIn(f"G1 X{park[0]:.5f} Y{park[1]:.5f} F6000", lines)
        moves = [(float(l.split("X")[1].split()[0]), float(l.split("Y")[1].split()[0]))
                 for l in lines if " E" in l and "X" in l]
        self.assertEqual(len(moves), 8)
        self.assertEqual(moves[-1], (round(park[0], 5), round(park[1], 5)))
        xs = [x for x, _ in moves]
        self.assertAlmostEqual(min(xs), r.COUPON_CENTER + r.PRIME_OFFSET)
        self.assertAlmostEqual(max(xs), r.COUPON_CENTER + r.PRIME_OFFSET + r.PRIME_WIDTH)
        # Leg tops sit one line spacing inside the innermost loop's rear edge.
        u = .15 / .3
        for x, y in moves:
            if y > park[1] + 1:
                self.assertAlmostEqual(r.rear_edge_y(span, wall[0], x) - y, (wall[1] + u) / 2, places=4)
        self.assertFalse(any(l.startswith("G1 E") for l in r.prime_tower_gcode(span, wall, .15, 40, 1.75, 3.0, .3)))
        with self.assertRaisesRegex(ValueError, "fit"):
            r.prime_tower_gcode(span, wall, 1., 40, 1.75, 3.0, .3)

    def test_retraction_follows_the_filament_override(self):
        import run_adaptive_pa as r
        self.assertEqual(r.retraction({}), (1., 30.))
        self.assertEqual(r.retraction({"retraction_mm": .6, "retraction_speed_mm_s": 40.}), (.6, 40.))

    def test_scoring_keeps_only_the_measured_wall_window(self):
        import run_adaptive_pa as r
        data = {"planned_segments": {"filament_diameter_mm": 1.75},
                "moves": [[5., .5, 2., 0.], [12., .5, 2., 0.]]}
        loop = {"flow": 10., "speed": 100., "accel": 2500., "start": 10., "end": 11.}
        self.assertEqual(r.score_printed_wall(data, loop)[2], "no_extrusion_motion")


class SearchTest(unittest.TestCase):
    """Drive measure() with synthetic score curves: each loop's best PA is in `best`, keyed by feature."""

    FLOWS = {"outer_wall": 10., "inner_wall": 12., "slowed_outer_wall": 6.}

    def run_search(self, best):
        pas, layers, insets = [], [], []
        sweep = self.sweep = Mock(slot="C", material="PETG", temperature=240,
                                  folder=__import__("pathlib").Path(__import__("tempfile").mkdtemp()))
        sweep.idle.return_value = True
        by_flow = {round(self.FLOWS[feature], 3): feature for feature in best}

        def send(*lines, **kwargs):
            for line in lines:
                if line.startswith("SET_PRESSURE_ADVANCE"):
                    pas.append(float(line.split("ADVANCE=")[1].split()[0]))
                if line.startswith(run_adaptive_pa.PRINT_COMMAND):
                    rows = [row.split(",") for row in line.split("LOOPS=")[1].split()[0].split("/")]
                    layers.append([(by_flow[round(float(row[1]), 3)], row[5] == "1") for row in rows])
                    insets.append({by_flow[round(float(row[1]), 3)]: float(row[0]) for row in rows})

        def read(route, *args, **kwargs):
            if "square_corner" in route:
                return {"result": {"status": {"toolhead": {"square_corner_velocity": 5}}}}
            return {"planned_segments": {"loops": [{"feature": feature} for feature, _ in layers[-1]]}}

        def score(data, plan):
            target = best[plan["feature"]]
            error = target(pas[-1]) if callable(target) else abs(pas[-1] - target) * 10 + .05
            return [error, error], {"cruise_mm3_s": 10.}, None

        sweep.send.side_effect = send
        sweep.read.side_effect = read
        request = {"filament_diameter_mm": 1.75, "pa_seed": .052, "bed_temperature_c": 60, "layer_height_mm": .3,
                   "first_layer_height_mm": .3}
        loops = [{"feature": feature, "flow": self.FLOWS[feature], "speed": 100. * self.FLOWS[feature] / 10,
                  "acceleration": 2500, "corner_velocity": 0.} for feature in best]
        report = {"conditions": []}
        with patch.object(run_adaptive_pa, "prepare_bed", return_value={}), \
                patch.object(run_adaptive_pa, "print_first_layer"), \
                patch.object(run_adaptive_pa, "print_foundation", return_value=3), \
                patch.object(run_adaptive_pa, "score_printed_wall", side_effect=score), \
                patch.object(run_adaptive_pa, "MAX_LAYER_Z", 1000):
            points = measure(sweep, loops, "t", report, request, Mock())
        self.layers, self.insets, self.report = layers, insets, report
        return {point["feature"]: point for point in points}, pas

    def test_each_loop_converges_on_its_own_best_pa(self):
        points, pas = self.run_search({"outer_wall": .075, "inner_wall": .06})
        self.assertAlmostEqual(points["outer_wall"]["pa"], .075, delta=.0006)
        self.assertAlmostEqual(points["inner_wall"]["pa"], .06, delta=.0006)
        self.assertNotIn("capped", points["outer_wall"])
        self.assertTrue(all(len(layer) >= 2 for layer in self.layers))
        sends = [line for call in self.sweep.send.call_args_list for line in call.args if isinstance(line, str)]
        self.assertEqual(sum(line.startswith("G1 E1.000 F1800") for line in sends), len(self.layers) - 1)

    def test_finished_loops_stop_and_a_support_loop_keeps_two(self):
        points, _ = self.run_search({"outer_wall": .05, "inner_wall": .05, "slowed_outer_wall": .2})
        self.assertEqual(points["slowed_outer_wall"]["pa"], .15)
        self.assertTrue(points["slowed_outer_wall"]["capped"])
        late = self.layers[-1]
        self.assertEqual(len(late), 2)
        self.assertIn(("slowed_outer_wall", True), late)
        self.assertIn(("outer_wall", False), late)
        self.assertTrue(any(len(layer) == 3 for layer in self.layers))

    def test_a_searching_loop_moves_out_to_the_outermost_free_place(self):
        points, _ = self.run_search({"outer_wall": .05, "inner_wall": .05, "slowed_outer_wall": .2})
        # Every loop is 1/3 mm wide here, so the places are 0, 1/3 and 2/3 mm in from the outer face.
        self.assertTrue(all(min(layer.values()) == 0 for layer in self.insets))
        self.assertEqual(self.insets[-1], {"slowed_outer_wall": 0., "outer_wall": .33333})
        for layer, insets in zip(self.layers, self.insets):
            measured = sorted(insets[f] for f, flag in layer if flag)
            self.assertEqual(measured, [round(n / 3, 5) for n in range(len(measured))])
        captures = next(c for c in self.report["conditions"] if c["feature"] == "slowed_outer_wall")["captures"]
        self.assertAlmostEqual(captures[0]["inset_mm"], 2 / 3)
        self.assertEqual(captures[-1]["inset_mm"], 0.)

    def test_keeps_widening_while_the_top_tested_pa_ties_the_best(self):
        # A flat-bottomed curve from 0.080 to 0.100: the search must look past the plateau before it stops.
        def flat(pa):
            return max(0., abs(pa - .09) - .01) * 10 + .05
        points, pas = self.run_search({"outer_wall": flat, "inner_wall": .06})
        self.assertGreaterEqual(max(pas), .102)
        self.assertTrue(.0775 <= points["outer_wall"]["pa"] <= .1)
        self.assertNotIn("capped", points["outer_wall"])

    def test_uses_the_limit_when_the_best_pa_is_beyond_it(self):
        points, pas = self.run_search({"outer_wall": .3, "inner_wall": .06})
        self.assertEqual(max(pas), .15)
        self.assertEqual(points["outer_wall"]["pa"], .15)
        self.assertTrue(points["outer_wall"]["capped"])

    def test_flags_a_plateau_that_ties_the_limit(self):
        points, _ = self.run_search({"outer_wall": .1496, "inner_wall": .06})
        self.assertEqual(points["outer_wall"]["pa"], .15)
        self.assertTrue(points["outer_wall"]["capped"])

    def test_uses_the_lower_limit(self):
        points, pas = self.run_search({"outer_wall": 0., "inner_wall": .06})
        self.assertEqual(min(pas), .01)
        self.assertEqual(points["outer_wall"]["pa"], .01)
        self.assertTrue(points["outer_wall"]["capped"])


class ChuteTest(unittest.TestCase):
    def test_wipes_between_pulls_and_shuts_the_heater_off(self):
        import run_chute_test
        sweep = Mock(slot="A", material="PETG", temperature=240, check_cancel=None)
        state = {"toolhead": {"homed_axes": "xyz"}, "heater_bed": {"target": 0},
                 "extruder": {"target": 0, "pressure_advance": .04, "smooth_time": .04}}
        sweep.status.return_value = state
        sweep.idle.return_value = True
        sweep.read.return_value = {"result": {"status": {"configfile": {"settings": {"extruder": {
            "filament_diameter": 1.75, "max_extrude_only_velocity": 100, "max_extrude_only_distance": 500}}}}}}
        with patch.object(run_chute_test, "prepare_slot"):
            run_chute_test.run(sweep, 25, 16, 3, log=lambda text: None)
        sent = [line for call in sweep.send.call_args_list for line in call.args]
        self.assertEqual(sum(line.startswith("G1 E") for line in sent), 3)
        self.assertEqual(sent.count("BOX_NOZZLE_CLEAN"), 2)
        self.assertIn("M104 S0", sent)
