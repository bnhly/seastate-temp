#!/usr/bin/env python3
"""Sea State Explorer: tidal stream harmonics for predictions (14 Dec 26).

Ben: "make current and tidal streams much better". The currents build
(build_currents_cmems.py) fits six tidal constituents (M2 S2 N2 K1 O1 M4) to
90 days of hourly depth-mean tidal currents at every 1/12 degree cell, then
keeps only summary statistics. This tool goes back to that fit (the
tide_accum.npz checkpoint, kept in cur_checkpoint.zip) and writes the fitted
constituents themselves, so the browser can predict the tidal stream (speed
and direction) for any date and time.

Output (--out, normally webdata/data/curh):
  manifest.json   format 1, epoch (UTC, hour 0 of the fit), consts [[name,
                  deg per hour]], node_mid_deg (lunar node at the middle of
                  the fit window: the browser applies nodal f and u relative
                  to it), scale (m/s per stored unit), lats / lons of the grid,
                  tiles {id: [i0, j0, ni, nj]}
  h_<lat>_<lon>.bin
                  int16 little endian, cell major over the ni x nj block
                  (row = latitude index): 24 values per cell, for each
                  constituent in order u-cos, u-sin, then for each constituent
                  v-cos, v-sin, in mm/s at MEAN NODE (the window's nodal
                  amplitude factor divided out, as the summary statistics do).
                  A land or sparse cell holds -32768 in its first value.

  u(t) = sum_k f_k(t) [ Uc_k cos(w_k t + du_k) + Us_k sin(w_k t + du_k) ]
  with t in hours since the epoch and du_k = u_k(t) - u_k(fit middle).

Usage:
  python3 build_tide_harmonics.py --ck /root/seastate/cur_ck/tide_accum.npz --out webdata/data/curh
  python3 build_tide_harmonics.py --selftest
"""

import argparse
import json
import math
import os
import shutil
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import build_currents_cmems as bc  # noqa: E402

TILE_DEG = 5
SCALE = 0.001          # m/s per stored unit (mm/s)
LAND = -32768
MIN_FRAC = 0.98        # the same coverage rule as the summary statistics


def node_mid_deg(epoch, nt):
    return bc.nodal_factors(epoch, nt)[1]


def emit(ck, out):
    lats = np.asarray(ck["lats"], dtype=np.float64)
    lons = np.asarray(ck["lons"], dtype=np.float64)
    nlat, nlon = len(lats), len(lons)
    if nlat > 1 and lats[1] < lats[0]:
        raise SystemExit("latitudes run north to south; this tool expects south to north")
    fac, node_deg = bc.nodal_factors(ck["epoch"], ck["nt"])
    fvec = np.ones(bc.NCOEF)
    for i, item in enumerate(bc.CONSTS):
        fvec[1 + 2 * i] = fvec[2 + 2 * i] = fac[item[0]]
    ainv = np.linalg.inv(ck["ata"])
    valid = ck["nfin"] >= MIN_FRAC * ck["nt"]

    tmp = out.rstrip("/") + ".new"
    shutil.rmtree(tmp, ignore_errors=True)
    os.makedirs(tmp)
    tiles = {}
    ncell = 0
    for tlat in range(-90, 90, TILE_DEG):
        rows = np.nonzero((lats >= tlat) & (lats < tlat + TILE_DEG))[0]
        if not len(rows):
            continue
        i0, i1 = int(rows[0]), int(rows[-1]) + 1
        for tlon in range(-180, 180, TILE_DEG):
            cols = np.nonzero((lons >= tlon) & (lons < tlon + TILE_DEG))[0]
            if not len(cols):
                continue
            j0, j1 = int(cols[0]), int(cols[-1]) + 1
            idx = (np.arange(i0, i1)[:, None] * nlon + np.arange(j0, j1)[None, :]).ravel()
            ok = valid[idx]
            if not ok.any():
                continue
            xu = (ainv @ ck["atu"][:, idx]) / fvec[:, None]
            xv = (ainv @ ck["atv"][:, idx]) / fvec[:, None]
            # drop the constant (mean flow) term: a tide-only field, ~0 anyway
            vals = np.concatenate([xu[1:], xv[1:]], axis=0).T / SCALE      # (cells, 24)
            vals = np.clip(np.rint(vals), -32767, 32767).astype("<i2")
            vals[~ok, 0] = LAND
            tid = "h_%d_%d" % (tlat, tlon)
            vals.tofile(os.path.join(tmp, tid + ".bin"))
            tiles[tid] = [i0, j0, i1 - i0, j1 - j0]
            ncell += int(ok.sum())
    manifest = {
        "format": 1,
        "epoch": ck["epoch"].replace("T00", "T00:00:00Z"),
        "consts": [[c[0], c[1]] for c in bc.CONSTS],
        "node_mid_deg": round(float(node_deg), 3),
        "scale": SCALE,
        "tile_deg": TILE_DEG,
        "max_snap_km": 25,
        "lats": [round(float(x), 4) for x in lats],
        "lons": [round(float(x), 4) for x in lons],
        "tiles": tiles,
        "attribution": bc.ATTRIBUTION,
        "note": "Depth-mean tidal stream from six constituents fitted to 90 days of the "
                "Copernicus Marine hourly tidal currents. Planning use only, not for navigation.",
    }
    with open(os.path.join(tmp, "manifest.json"), "w") as fh:
        json.dump(manifest, fh, separators=(",", ":"))
    for keep in ("tmax.bin", "tmax.json"):
        if os.path.exists(os.path.join(out, keep)):
            shutil.copy2(os.path.join(out, keep), os.path.join(tmp, keep))
    shutil.rmtree(out, ignore_errors=True)
    os.replace(tmp, out)
    size = sum(os.path.getsize(os.path.join(out, f)) for f in os.listdir(out))
    print("wrote %d tiles, %d ocean cells, %.0f MB to %s" % (len(tiles), ncell, size / 1e6, out))


# ---------------------------------------------------------------- map overlay

TMAX_RES = 1.0 / 6.0   # degrees per texel; the 1/12 degree cells are max-pooled into it
TMAX_STEP = 0.02       # m/s per stored unit (uint8, 255 = no data, so up to 5.08 m/s)


def build_tmax(cur_dir, out_dir):
    """Spring tidal stream at the surface on a global grid, for the map's
    colour shading. Read from the currents tiles the site already serves
    (cur/c_*.json, field ts = spring peak of the depth mean, cm/s) and taken
    to the surface the way the page does (8/7). Each texel keeps the
    STRONGEST cell inside it, so a narrow strait still shows."""
    nlat, nlon = int(round(180 / TMAX_RES)), int(round(360 / TMAX_RES))
    grid = np.full((nlat, nlon), -1.0, dtype=np.float32)
    n = 0
    for f in sorted(os.listdir(cur_dir)):
        if not (f.startswith("c_") and f.endswith(".json")):
            continue
        t = json.load(open(os.path.join(cur_dir, f)))
        if "ts" not in t:
            continue
        la = np.asarray(t["lat"], dtype=np.float64)
        lo = np.asarray(t["lon"], dtype=np.float64)
        ts = np.asarray(t["ts"], dtype=np.float64)
        ok = ts >= 0
        if not ok.any():
            continue
        r = np.clip(((la[ok] + 90) / TMAX_RES).astype(int), 0, nlat - 1)
        c = np.clip(((lo[ok] + 180) / TMAX_RES).astype(int), 0, nlon - 1)
        np.maximum.at(grid, (r, c), (ts[ok] / 100.0 * 8.0 / 7.0).astype(np.float32))
        n += int(ok.sum())
    if not n:
        raise SystemExit("no tidal stream cells in %s" % cur_dir)
    out = np.where(grid < 0, 255, np.clip(np.rint(grid / TMAX_STEP), 0, 254)).astype(np.uint8)
    os.makedirs(out_dir, exist_ok=True)
    out.tofile(os.path.join(out_dir, "tmax.bin"))
    with open(os.path.join(out_dir, "tmax.json"), "w") as fh:
        json.dump({"format": 1, "res": TMAX_RES, "nlat": nlat, "nlon": nlon, "lat0": -90.0, "lon0": -180.0,
                   "rows": "south to north", "step": TMAX_STEP, "nodata": 255,
                   "what": "spring tidal stream at the surface (8/7 of the depth-mean spring peak), m/s, "
                           "strongest 1/12 degree cell in each texel"}, fh)
    print("tidal stream map: %d cells into %d x %d texels (%.1f MB)" % (n, nlat, nlon, out.nbytes / 1e6))


# ---------------------------------------------------------------- reference predictor

def nodal_fu(t_days_j2000):
    """Schureman f and u (degrees) per constituent at a time (days from J2000)."""
    n = math.radians((125.0445479 - 0.0529539222 * t_days_j2000) % 360.0)
    fm2 = 1.0004 - 0.0373 * math.cos(n) + 0.0002 * math.cos(2 * n)
    um2 = -2.14 * math.sin(n)
    fk1 = 1.0060 + 0.1150 * math.cos(n) - 0.0088 * math.cos(2 * n) + 0.0006 * math.cos(3 * n)
    uk1 = -8.86 * math.sin(n) + 0.68 * math.sin(2 * n) - 0.07 * math.sin(3 * n)
    fo1 = 1.0089 + 0.1871 * math.cos(n) - 0.0147 * math.cos(2 * n) + 0.0014 * math.cos(3 * n)
    uo1 = 10.80 * math.sin(n) - 1.34 * math.sin(2 * n) + 0.19 * math.sin(3 * n)
    return {"M2": (fm2, um2), "S2": (1.0, 0.0), "N2": (fm2, um2),
            "K1": (fk1, uk1), "O1": (fo1, uo1), "M4": (fm2 * fm2, 2 * um2)}


def selftest():
    """Synthetic stream with known constituents and true nodal modulation,
    fitted over a 2025 window, emitted, then predicted one and three years
    later by the same arithmetic the browser uses."""
    print("tide harmonics self test...")
    lats = np.array([-40.0, -39.9167, -39.8333])
    lons = np.array([145.0, 145.0833, 145.1667, 145.25])
    N = len(lats) * len(lons)
    truth = {"M2": (0.9, 0.3, 20.0, 110.0), "S2": (0.3, 0.1, 50.0, 140.0), "N2": (0.18, 0.05, 5.0, 95.0),
             "K1": (0.2, 0.15, 200.0, 290.0), "O1": (0.14, 0.1, 180.0, 270.0), "M4": (0.05, 0.02, 30.0, 60.0)}
    # amplitude (u, v) and phase lag (u, v) in degrees, mean node
    j2000 = np.datetime64("2000-01-01T12:00", "m").astype(np.int64)
    ep = np.datetime64("2025-01-01T00:00", "m").astype(np.int64)

    def series(hours_abs_epoch):
        days = (ep + hours_abs_epoch * 60.0 - j2000) / 1440.0
        u = np.zeros_like(hours_abs_epoch)
        v = np.zeros_like(hours_abs_epoch)
        for item in bc.CONSTS:
            name, spd = item
            au, av, gu, gv = truth[name]
            w = bc.omega(spd)
            fu = np.array([nodal_fu(d)[name] for d in days[::24]])
            f = np.repeat(fu[:, 0], 24)[:len(days)]
            uu = np.repeat(fu[:, 1], 24)[:len(days)]
            arg = w * hours_abs_epoch + np.radians(uu)
            u += f * au * np.cos(arg - math.radians(gu))
            v += f * av * np.cos(arg - math.radians(gv))
        return u, v

    hrs = np.arange(0, 90 * 24, dtype=np.float64)
    u, v = series(hrs)
    ck = {"ata": np.zeros((bc.NCOEF, bc.NCOEF)), "atu": np.zeros((bc.NCOEF, N)),
          "atv": np.zeros((bc.NCOEF, N)), "nfin": np.zeros(N, dtype=np.int64),
          "nt": 0, "lats": lats, "lons": lons, "done": [], "epoch": "2025-01-01T00"}
    U = np.repeat(u[:, None], N, axis=1).reshape(len(hrs), len(lats), len(lons)).astype(np.float32)
    V = np.repeat(v[:, None], N, axis=1).reshape(len(hrs), len(lats), len(lons)).astype(np.float32)
    U[:, 0, 0] = np.nan
    V[:, 0, 0] = np.nan
    bc.accumulate_tide_chunk(ck, hrs, U, V)
    out = "/tmp/tide_h_selftest"
    emit(ck, out)
    mf = json.load(open(os.path.join(out, "manifest.json")))
    tid = list(mf["tiles"].keys())[0]
    raw = np.fromfile(os.path.join(out, tid + ".bin"), dtype="<i2").reshape(-1, 24)
    assert raw[0, 0] == LAND, "dry cell not marked"
    coef = raw[1].astype(np.float64) * mf["scale"]

    def predict(h):
        days = (ep + h * 60.0 - j2000) / 1440.0
        mid = (ep + ck["nt"] * 30.0 - j2000) / 1440.0
        fmid = nodal_fu(mid)
        fnow = nodal_fu(days)
        pu = pv = 0.0
        for k, item in enumerate(bc.CONSTS):
            name, spd = item
            f = fnow[name][0]
            arg = bc.omega(spd) * h + math.radians(fnow[name][1] - fmid[name][1])
            pu += f * (coef[2 * k] * math.cos(arg) + coef[2 * k + 1] * math.sin(arg))
            pv += f * (coef[12 + 2 * k] * math.cos(arg) + coef[13 + 2 * k] * math.sin(arg))
        return pu, pv

    worst = 0.0
    for years in (0.1, 1.0, 3.0, 9.0):
        h0 = years * 8766.0
        th = np.arange(h0, h0 + 15 * 24, 0.5)
        tu, tv = series(th)
        for k in range(0, len(th), 7):
            pu, pv = predict(th[k])
            err = math.hypot(pu - tu[k], pv - tv[k])
            worst = max(worst, err)
        print("  %4.1f years after the fit window: worst error so far %.3f m/s" % (years, worst))
    assert worst < 0.03, "prediction error %.3f m/s" % worst
    cd = "/tmp/tide_tmax_selftest"
    shutil.rmtree(cd, ignore_errors=True)
    os.makedirs(cd)
    json.dump({"lat": [-39.5, -39.45, 10.0], "lon": [146.0, 146.02, 0.0], "ts": [70, 100, -1]},
              open(os.path.join(cd, "c_-40_145.json"), "w"))
    build_tmax(cd, cd)
    g = np.fromfile(os.path.join(cd, "tmax.bin"), dtype=np.uint8).reshape(int(180 * 6), int(360 * 6))
    r, c = int((-39.5 + 90) * 6), int((146.0 + 180) * 6)
    assert abs(g[r, c] * TMAX_STEP - 1.0 * 8 / 7) < 0.02, g[r, c]
    assert g[int(100 * 6), int(180 * 6)] == 255
    print("tide harmonics self test PASSED (worst %.3f m/s against a 1.2 m/s stream)" % worst)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--ck", help="tide_accum.npz from the currents build")
    ap.add_argument("--out", help="output folder, e.g. webdata/data/curh")
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--tmax-from", help="cur tile folder: write the map overlay (tmax.bin) into --out")
    a = ap.parse_args()
    if a.selftest:
        selftest()
        return
    if a.tmax_from and a.out and not a.ck:
        build_tmax(a.tmax_from, a.out)
        return
    if not (a.ck and a.out):
        ap.print_help()
        sys.exit(1)
    z = np.load(a.ck, allow_pickle=False)
    ck = {"ata": z["ata"], "atu": z["atu"], "atv": z["atv"], "nfin": z["nfin"], "nt": int(z["nt"]),
          "lats": z["lats"], "lons": z["lons"], "epoch": bytes(z["epoch"]).decode("ascii")}
    print("checkpoint: %d x %d cells, %d hours from %s" % (len(ck["lats"]), len(ck["lons"]), ck["nt"], ck["epoch"]))
    emit(ck, a.out)


if __name__ == "__main__":
    main()
