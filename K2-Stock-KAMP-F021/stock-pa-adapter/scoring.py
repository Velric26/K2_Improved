"""Score one chute stroke: how closely the nozzle pressure follows each flow step.

A stroke runs the extruder slow → peak → slow. The rise and fall edges are scored separately: the RMS
of the pressure's distance from its new plateau over the 0.4 s after the edge, as a fraction of the step.
A good PA brings both edges close to an instant step.
"""

import bisect
import math
import statistics

MAX_EDGE_GAP = .012  # s. A longer gap in the pressure samples around an edge leaves it unscored.
EDGE_WINDOW = .020
TIMING_HALF_WINDOW = .080


def clean_pressure(samples):
    """Drop spikes: samples more than 30,000 counts from the median of their 31 neighbours."""
    if len(samples) <= 31:
        return samples
    raw = [value for _, value in samples]
    padded = [raw[0]] * 15 + raw + [raw[-1]] * 15
    return [row for index, row in enumerate(samples)
            if abs(row[1] - statistics.median(padded[index:index + 31])) < 30000]


def cv_segments(moves):
    """Constant-velocity extruder moves as (start, end, velocity, previous velocity).

    Klipper stores acceleration, cruise and deceleration as separate pieces.
    """
    segments = []
    previous = None
    for start, duration, velocity, accel in moves:
        if accel == 0. and duration > .05:
            segments.append((start, start + duration, velocity, previous))
            previous = velocity
    return segments


def edge_gap(times, edge):
    first = bisect.bisect_right(times, edge - EDGE_WINDOW) - 1
    last = bisect.bisect_left(times, edge + EDGE_WINDOW)
    if first < 0 or last >= len(times):
        return None
    return max(times[i + 1] - times[i] for i in range(first, last))


def edge_area(times, pressure, edge):
    values = []
    for i in range(-16, 17):
        when = edge + i * (TIMING_HALF_WINDOW / 16)
        right = bisect.bisect_left(times, when)
        if right == 0 or right == len(times):
            return None
        left = right - 1
        fraction = (when - times[left]) / (times[right] - times[left])
        values.append(pressure[left] + fraction * (pressure[right] - pressure[left]))
    return (sum(values[1:-1]) + (values[0] + values[-1]) / 2) * TIMING_HALF_WINDOW / 16


def interval(times, pressure, start, end):
    return pressure[bisect.bisect_left(times, start):bisect.bisect_left(times, end)]


def read_cycle(capture):
    """The slow → peak → slow cycle in a capture: (times, pressure, rise, fall, low, high), or a reason."""
    samples = clean_pressure(capture["samples"])
    if not samples:
        return None, "no_pressure_samples"
    times, pressure = zip(*samples)
    moves = cv_segments(capture["moves"])
    expected = capture["filament_feed_mm_s"]
    reason = "no_matching_motion"
    for slow, fast, recovery in zip(moves, moves[1:], moves[2:]):
        speeds = tuple(move[2] for move in (slow, fast, recovery))
        if not all(math.isclose(speed, target, rel_tol=.002, abs_tol=.01)
                   for speed, target in zip(speeds, expected, strict=True)):
            continue
        if times[0] > fast[0] + .035 or times[-1] < recovery[1] - .05:
            reason = "incomplete_cycle"
            continue
        break
    else:
        return None, reason

    fast_baseline = interval(times, pressure, fast[1] - .16, fast[1] - .025)
    slow_baseline = interval(times, pressure, recovery[1] - .20, recovery[1] - .025)
    if min(len(fast_baseline), len(slow_baseline)) < 40:
        return None, "insufficient_plateau_samples"
    high = statistics.median(fast_baseline)
    low = statistics.median(slow_baseline)
    if abs(high - low) < 20000:
        return None, "weak_pressure_step"
    return (times, pressure, fast[0], recovery[0], low, high), None


def step_errors(times, pressure, edge, target, step):
    errors = []
    for index in range(16):
        begin = edge + .005 + index * .025
        values = interval(times, pressure, begin, begin + .025)
        if values:
            errors.append((statistics.mean(values) - target) / step)
    return errors


def score_edges(capture):
    """Score each edge with enough pressure and timing coverage; the other edge is None with a reason."""
    edges = {"rise": None, "fall": None}
    cycle, cycle_reason = read_cycle(capture)
    quality = {side: {"usable": False, "reason": cycle_reason} for side in edges}
    if cycle is not None:
        times, pressure, rise, fall, low, high = cycle
        step = high - low
        ideal_area = TIMING_HALF_WINDOW * (low + high)
        for side, edge, target in (("rise", rise, high), ("fall", fall, low)):
            gap = edge_gap(times, edge)
            if gap is None:
                quality[side]["reason"] = "transition_outside_capture"
                continue
            quality[side]["max_gap_ms"] = round(1000 * gap, 2)
            if gap > MAX_EDGE_GAP:
                quality[side]["reason"] = "sample_gap_at_transition"
                continue
            area = edge_area(times, pressure, edge)
            errors = step_errors(times, pressure, edge, target, step)
            if area is None or len(errors) < 10:
                quality[side]["reason"] = "insufficient_response_samples"
                continue
            edges[side] = {"signed_s": (area - ideal_area) / step,
                           "rms": math.sqrt(statistics.mean(x * x for x in errors))}
            quality[side].update(usable=True, reason=None)
    return {**edges, "quality": quality}
