"""720254 per-channel voltage settings, based on DL350 official manuals."""

import math
import re


PROBES = (1, 2, 5, 10, 20, 50, 100, 200, 500, 1000, 2000, 5000, 10000, 20000, 50000)
BANDWIDTHS = (6.25, 12.5, 25, 50, 100, 200, 400, 800, 1600, 3200, 6400, 12800, 40000, "FULL")
HALF_RANGES = (0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 25, 50, 100, 250)


def channel_prefix(trace):
    if not re.fullmatch(r"[1-4],[12]", trace):
        raise ValueError("720254通道编号必须为1..4,1..2")
    c, s = trace.split(",")
    return f":CHANNEL{c}:VOLTAGE:SCHANNEL{s}"


def validate_channel(settings):
    probe = settings["probe"]
    half_range = settings["half_range"]
    bandwidth = settings["bandwidth"]
    if probe not in PROBES or bandwidth not in BANDWIDTHS:
        raise ValueError("探头倍率或带宽不在720254支持列表中")
    if not math.isfinite(half_range) or not any(math.isclose(half_range / probe, r, rel_tol=1e-6) for r in HALF_RANGES):
        raise ValueError("电压范围与探头倍率组合不支持，请重新选择范围")


def read_channel(recorder, trace):
    prefix = channel_prefix(trace)
    return {field.lower(): recorder.query_checked(prefix + f":{field}?") for field in ("LABEL", "PROBE", "VDIV", "BWID", "SCALE")}


def configure_channel(recorder, trace, settings):
    prefix = channel_prefix(trace)
    validate_channel(settings)
    recorder.require_idle()
    before = recorder.query(prefix + "?")
    probe, half_range, bandwidth = (settings[key] for key in ("probe", "half_range", "bandwidth"))
    # VDIV is expressed at the probe input; PROBE is already applied by DL350.
    # The requested +/- display limits span ten divisions (five per side).
    vdiv = half_range / 5
    for setting in (f":PROBE {probe}", ":COUPLING DC", ":LSCALE:MODE OFF", f":VDIV {vdiv:.12g}",
                    ":POSITION 0", ":VARIABLE ON", f":SCALE {half_range:.12g},-{half_range:.12g}", f":BWIDTH {bandwidth}", ":DISPLAY ON"):
        recorder.write(prefix + setting)
    for field, expected in (("PROBE", probe), ("VDIV", vdiv), ("DISPLAY", 1), ("VARIABLE", 1), ("POSITION", 0)):
        if not math.isclose(float(recorder.query(prefix + f":{field}?")), expected, rel_tol=1e-6, abs_tol=1e-9):
            raise RuntimeError(f"{trace} 的 {field} 回读不一致，未开始采集")
    actual_bandwidth = recorder.query(prefix + ":BWIDTH?").upper()
    if (bandwidth == "FULL" and actual_bandwidth != "FULL") or (bandwidth != "FULL" and not math.isclose(float(actual_bandwidth), bandwidth, rel_tol=1e-6)):
        raise RuntimeError(f"{trace} 带宽回读不一致，未开始采集")
    limits = [float(v) for v in recorder.query(prefix + ":SCALE?").split(",")]
    if len(limits) != 2 or not all(math.isclose(a, b, rel_tol=1e-6) for a, b in zip(limits, (half_range, -half_range))):
        raise RuntimeError(f"{trace} 上下限回读不一致")
    if recorder.query(prefix + ":COUPLING?").upper() != "DC" or recorder.query(prefix + ":LSCALE:MODE?").upper() != "OFF":
        raise RuntimeError(f"{trace} 耦合或缩放回读不一致")
    recorder.check_error()
    return {"before": before, "requested": dict(settings), "after": recorder.query(prefix + "?")}
