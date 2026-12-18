"""Validation and reporting shared by the RDMA experiment drivers."""

import math
import os
import re
import statistics


FIXED_MODES = tuple(f"ecn-{kind}-{pct}" for kind in ("fixed", "gated")
                    for pct in (25, 50, 75, 100))
ABLATION_MODES = ("random-rr", "eecn-joint-lb", "eecn-joint") + FIXED_MODES
TRIAL_MODES = ("ecn-hold", "ecn-arrival", "ecn-verify")
VERIFICATION_MODES = ("ecn-gated-25", "ecn-duration", "ecn-span") + TRIAL_MODES
TEMPORAL_MODES = ("ecn-duration", "ecn-persist", "ecn-hard", "ecn-span") + TRIAL_MODES
PERSISTENCE_MODES = ("ecn-duration", "ecn-persist", "ecn-hard", "ecn-gated-25", "ecn-fixed-25",
                     "eecn-joint-lb", "eecn-joint", "random-rr")
ABLATION_SCHEDULER = "PartitionSchedulingMethod=ByEventCount"
SIGNAL_MODES = ("ecn-gated-25", "ecn-persist", "ecn-span", "ecn-duration")


def configure_signal_ablation(stride, verification=False):
    os.environ["NS_GLOBAL_VALUE"] = ABLATION_SCHEDULER
    os.environ["SIMAI_ECN_ACK_STRIDE"] = str(stride)
    return VERIFICATION_MODES if verification else SIGNAL_MODES


def configure_fixed_ablation(modes, persistence=False):
    # Even a single worker can reorder simultaneous events if partitions are
    # scheduled according to the host time spent in the previous round.
    os.environ["NS_GLOBAL_VALUE"] = ABLATION_SCHEDULER
    base = PERSISTENCE_MODES if persistence else ABLATION_MODES
    return tuple(dict.fromkeys(base + tuple(m for m in modes if m != "ecmp")))


def foreground_metrics(log, mode, payload_bytes):
    record = re.search(
        r"\[rdma-foreground\] tx_bytes=(\d+) decrease_checks=(\d+) scaled_decreases=(\d+)",
        log,
    )
    if not record:
        if mode.startswith("eecn-joint") or mode in FIXED_MODES or mode in TEMPORAL_MODES:
            raise ValueError("Missing foreground counters for the joint policy")
        return {}  # Older simulator logs predate these counters.
    sent, checks, scaled = map(int, record.groups())
    can_scale = mode == "eecn-joint" or mode in TEMPORAL_MODES or (mode in FIXED_MODES and not mode.endswith("-100"))
    if sent < payload_bytes or scaled > checks or (scaled and not can_scale):
        raise ValueError(f"Inconsistent foreground counters for {mode}")
    return dict(run_cross_tx_bytes=sent, run_cross_extra_bytes=sent - payload_bytes,
                run_decrease_checks=checks, run_scaled_decreases=scaled)


def background_metrics(run, background, sample_us):
    """Check every scheduled QP, including batches starting after the collective."""
    expected = {65000 + i: (s, d, sport, units * 1000, max(1, start) * 1000)
                for i, (s, d, units, start, sport) in enumerate(background)}
    payload = sum(q[3] for q in expected.values())
    starts, ends, fcts = [], [], []
    background_before_last_foreground = None
    for line in (run / "fct.txt").read_text().splitlines():
        if not line.strip():
            continue
        sip, dip, sport, port, size, start, duration, _ = line.split()
        port = int(port)
        if port < 65000:
            background_before_last_foreground = len(ends)
            continue
        actual = ((int(sip, 16) >> 8) & 0xffff, (int(dip, 16) >> 8) & 0xffff,
                  int(sport), int(size), int(start))
        if expected.pop(port, None) != actual or int(duration) <= 0:
            raise ValueError(f"Unexpected or duplicate background QP {port} in {run}")
        starts.append(int(start))
        ends.append(int(start) + int(duration))
        fcts.append(int(duration))
    if expected or not fcts:
        raise ValueError(f"Missing background completions in {run}: {sorted(expected)}")

    events = {}
    for match in re.finditer(
            r"\[background-(foreground|sample|complete)\] time_ns=(\d+) planned=(\d+) "
            r"completed=(\d+) acked=(\d+) remaining=(\d+) tx=(\d+)", (run / "run.log").read_text()):
        event = match[1]
        now, planned, completed, acked, remaining, sent = map(int, match.groups()[1:])
        count_matches = sum(t < now for t in ends) <= completed <= sum(t <= now for t in ends)
        # A local foreground callback can precede another partition's callback
        # within one MTP lookahead. Cross-check the actual FCT write order and
        # bound the skew by the shortest link delay of this generated fabric.
        # Public samples and the final completion remain strictly time-ordered.
        if (not count_matches and event == "foreground" and
                completed == background_before_last_foreground and (run / "topology.txt").is_file()):
            links = (run / "topology.txt").read_text().splitlines()[2:]
            if links and all(line.split()[3].endswith("ms") for line in links):
                bound = min(round(float(line.split()[3][:-2]) * 1e6) for line in links)
                count_matches = (all(t <= now + bound for t in ends[:completed]) and
                                 all(t >= now - bound for t in ends[completed:]))
        if (event in events or planned != len(background) or completed > planned or
                acked + remaining != payload or sent < acked or
                not count_matches):
            raise ValueError(f"Inconsistent background snapshot {event} in {run}")
        events[event] = now, completed, acked, sent
    if not {"foreground", "complete"} <= events.keys():
        raise ValueError(f"Missing foreground or background stop record in {run}")
    fg_end, fg_count, fg_acked, _ = events["foreground"]
    stop, count, acked, sent = events["complete"]
    if stop != max(fg_end, max(ends)) or count != len(background) or acked != payload:
        raise ValueError(f"Incomplete background statistics in {run}")
    result = dict(bg_qps=count, bg_payload_bytes=payload, bg_extra_bytes=sent - payload,
                  bg_mean_fct_us=round(statistics.mean(fcts) / 1000, 3),
                  bg_p99_fct_us=sorted(fcts)[math.ceil(0.99 * count) - 1] / 1000,
                  bg_last_end_us=max(ends) / 1000, bg_span_us=(max(ends) - min(starts)) / 1000,
                  bg_at_fg_qps=fg_count, bg_at_fg_ack_bytes=fg_acked,
                  foreground_finish_us=fg_end / 1000, experiment_end_us=stop / 1000)
    if sample_us:
        # If both workloads completed before the horizon, all bytes are already ACKed.
        horizon = sample_us * 1000
        if stop > horizon and "sample" not in events:
            raise ValueError(f"Missing common-time sample in {run}")
        t, done, progress, _ = events.get("sample", (horizon, count, acked, sent))
        if t != horizon:
            raise ValueError(f"Wrong sample time in {run}")
        result.update(bg_sample_us=sample_us, bg_sample_qps=done, bg_sample_ack_bytes=progress,
                      bg_sample_goodput_gbps=round(8 * progress / horizon, 3))
    return result
