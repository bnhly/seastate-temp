#!/usr/bin/env python3
"""Sea State Explorer: currents + tidal stream dataset from Copernicus Marine.

Two independent grabs, one emitted tile set (web/data/cur/):

  TIDE phase (the fast one, ~150 GB streamed, hours):
    Hourly global barotropic tidal currents (utide/vtide) from the Copernicus
    Marine hourly merged surface currents (SMOC, the analysis-forecast product
    GLOBAL_ANALYSISFORECAST_PHY_001_024). 90 days of hourly fields are enough
    to separate the six main constituents (M2 S2 N2 K1 O1 M4; K2 folds into
    S2 and P1 into K1 at this record length, nodal modulation is ignored).
    Per cell we fit the constituents by least squares, reconstruct a full
    spring-neap cycle, and keep only summary statistics: peak stream at
    springs and neaps, the semidiurnal/diurnal character (how often it
    peaks), the bearing of the main axis, and slack-water durations below
    0.25 and 0.5 m/s. The tidal solution is DEPTH AVERAGED (barotropic).

  BACKGROUND phase (the long one, several hundred GB streamed, a day or two):
    Daily mean currents (uo/vo) from the GLORYS12 global ocean reanalysis
    (GLOBAL_MULTIYEAR_PHY_001_030) at six depths from the surface down to
    ~644 m. GLORYS excludes tides by construction, so this is the residual
    (wind driven / density driven / eddy) current that rides on top of the
    tidal stream. Per calendar month and cell we accumulate speed histograms
    for the surface and for the deepest of the requested levels that is wet
    (the near-seabed proxy), and emit P50 / P90 speeds.

    Deep sites: below ~644 m the near-seabed class reports the 644 m level.

  Both phases checkpoint to --workdir and resume where they stopped, so the
  build VM can be rebooted or the process rerun after any failure.

Usage:
  python3 build_currents_cmems.py --phase tide --workdir ./cur_work
  python3 build_currents_cmems.py --phase background --workdir ./cur_work
  python3 build_currents_cmems.py --emit --workdir ./cur_work --out ../web/data/cur
  python3 build_currents_cmems.py --synthetic --out /tmp/cur_selftest

Auth: a free Copernicus Marine account (marine.copernicus.eu). Either run
copernicusmarine login once, or set COPERNICUSMARINE_SERVICE_USERNAME and
COPERNICUSMARINE_SERVICE_PASSWORD in the environment.
"""

import argparse
import gc
import json
import math
import os
import sys
import time

import numpy as np

TIDE_DATASET = "cmems_mod_glo_phy_anfc_merged-uv_PT1H-i"
BG_DATASET = "cmems_mod_glo_phy_my_0.083deg_P1D-m"

# constituent speeds in degrees per hour
CONSTS = [
    ("M2", 28.9841042),
    ("S2", 30.0000000),
    ("N2", 28.4397295),
    ("K1", 15.0410686),
    ("O1", 13.9430356),
    ("M4", 57.9682084),
]
NCOEF = 1 + 2 * len(CONSTS)

DECIM_TIDE = 1                 # tide statistics stay on the native 1/12 deg grid
DECIM_BG = 3                   # background currents: 1/12 -> 1/4 deg (histogram RAM)
TIDE_TIME_SLICE = 24           # matmul time-slice: bounds peak RAM on the native grid
TIDE_READ_BLOCK = 12           # hours read from the file at once (see run_tide)
TIDE_CHUNK_DAYS = 5
BG_LEVELS = [0.494, 29.444, 77.853, 155.850, 318.127, 643.566]
BG_LEVEL_WIN = [(0.3, 0.7), (29.0, 30.0), (77.0, 79.0), (155.0, 157.0), (318.0, 319.0), (643.0, 644.5)]
SPD_BIN = 0.025                # m/s per histogram bin
SPD_NB = 80                    # cap 2 m/s
TILE_DEG = 5                   # native-grid tiles: 5 deg keeps a click fetch small

RECON_DAYS = 35                # covers a full spring-neap cycle
RECON_STEP_MIN = 10
SLACK_CAP_MIN = 999

ATTRIBUTION = (
    "Generated using E.U. Copernicus Marine Service Information: Global Ocean Physics "
    "Reanalysis GLORYS12 (background currents, tides excluded) and the Global Ocean "
    "hourly merged surface currents (barotropic tidal streams). Tidal statistics are "
    "harmonic estimates from six constituents (M2 S2 N2 K1 O1 M4) with nodal factors "
    "applied for the fit window; spring and neap rates are the largest and smallest "
    "daily peak of a mean-tide reconstruction (N2 excluded); slack windows average "
    "turn-bounded runs only; tidal stream statistics are the mean over the water column."
)


def omega(deg_per_hr):
    return deg_per_hr * math.pi / 180.0


def design_matrix(hours):
    """hours: 1-D array of absolute hours since the fit epoch."""
    cols = [np.ones_like(hours)]
    for item in CONSTS:
        w = omega(item[1])
        cols.append(np.cos(w * hours))
        cols.append(np.sin(w * hours))
    return np.stack(cols, axis=1)


def nodal_factors(epoch, nt_hours):
    """Schureman nodal amplitude factors f at the midpoint of the fit window.
    A time-stepping tide model carries the 18.61 year nodal modulation, so a
    90 day fit measures f x amplitude; dividing the coefficients by f gives
    mean-node amplitudes. The default 2025 window sits at the nodal extreme
    (N ~ 359 deg: M2 3.7 percent low, K1 11 and O1 18 percent high), which
    also biased the form factor high. Returns ({name: f}, N in degrees)."""
    ep_min = np.datetime64(epoch.replace("T00", "T00:00"), "m").astype(np.int64)
    j2000_min = np.datetime64("2000-01-01T12:00", "m").astype(np.int64)
    days = (ep_min + nt_hours * 30.0 - j2000_min) / 1440.0
    n_deg = (125.0445479 - 0.0529539222 * days) % 360.0
    n = math.radians(n_deg)
    f_m2 = 1.0004 - 0.0373 * math.cos(n) + 0.0002 * math.cos(2 * n)
    f_k1 = 1.0060 + 0.1150 * math.cos(n) - 0.0088 * math.cos(2 * n) + 0.0006 * math.cos(3 * n)
    f_o1 = 1.0089 + 0.1871 * math.cos(n) - 0.0147 * math.cos(2 * n) + 0.0014 * math.cos(3 * n)
    return ({"M2": f_m2, "S2": 1.0, "N2": f_m2, "K1": f_k1, "O1": f_o1, "M4": f_m2 * f_m2},
            n_deg)


# ---------------------------------------------------------------- checkpoints

def tide_ck_path(workdir):
    return os.path.join(workdir, "tide_accum.npz")


def bg_ck_path(workdir):
    return os.path.join(workdir, "bg_accum.npz")


def load_tide_ck(workdir):
    p = tide_ck_path(workdir)
    if not os.path.exists(p):
        return None
    z = np.load(p, allow_pickle=False)
    return {
        "ata": z["ata"], "atu": z["atu"], "atv": z["atv"], "nfin": z["nfin"],
        "nt": int(z["nt"]), "lats": z["lats"], "lons": z["lons"],
        "done": json.loads(bytes(z["done"]).decode("ascii")),
        "epoch": bytes(z["epoch"]).decode("ascii"),
    }


def save_tide_ck(workdir, ck):
    tmp = tide_ck_path(workdir) + ".tmp"
    np.savez_compressed(
        tmp, ata=ck["ata"], atu=ck["atu"], atv=ck["atv"], nfin=ck["nfin"],
        nt=np.int64(ck["nt"]), lats=ck["lats"], lons=ck["lons"],
        done=np.frombuffer(json.dumps(ck["done"]).encode("ascii"), dtype=np.uint8),
        epoch=np.frombuffer(ck["epoch"].encode("ascii"), dtype=np.uint8))
    os.replace(tmp + ".npz" if os.path.exists(tmp + ".npz") else tmp, tide_ck_path(workdir))


def load_bg_ck(workdir):
    p = bg_ck_path(workdir)
    if not os.path.exists(p):
        return None
    z = np.load(p, allow_pickle=False)
    return {
        "hist_s": z["hist_s"], "hist_b": z["hist_b"],
        "bot_idx": z["bot_idx"], "lats": z["lats"], "lons": z["lons"],
        "done": json.loads(bytes(z["done"]).decode("ascii")),
    }


def save_bg_ck(workdir, ck):
    tmp = bg_ck_path(workdir) + ".tmp"
    np.savez_compressed(
        tmp, hist_s=ck["hist_s"], hist_b=ck["hist_b"], bot_idx=ck["bot_idx"],
        lats=ck["lats"], lons=ck["lons"],
        done=np.frombuffer(json.dumps(ck["done"]).encode("ascii"), dtype=np.uint8))
    os.replace(tmp + ".npz" if os.path.exists(tmp + ".npz") else tmp, bg_ck_path(workdir))


# ---------------------------------------------------------------- accumulation

def accumulate_tide_chunk(ck, hours, u, v):
    """hours: (T,) absolute hours since epoch. u, v: (T, nlat, nlon) float32,
    NaN over land. Time-sliced so the native 1/12 deg grid (8.8M cells) fits
    a 16 GB machine: per slice the temporaries are (TIDE_TIME_SLICE, N)
    float32. The per-slice matmul runs in float32 (values are a few m/s over
    tens of steps, well inside float32) and lands in float64 accumulators."""
    A = design_matrix(hours.astype(np.float64))
    T = u.shape[0]
    N = u.shape[1] * u.shape[2]
    uu = u.reshape(T, N)
    vv = v.reshape(T, N)
    for t0 in range(0, T, TIDE_TIME_SLICE):
        t1 = min(T, t0 + TIDE_TIME_SLICE)
        us = uu[t0:t1]
        vs = vv[t0:t1]
        fin = np.isfinite(us) & np.isfinite(vs)
        ck["nfin"] += fin.sum(axis=0).astype(np.int64)
        u0 = np.where(fin, us, np.float32(0.0))
        v0 = np.where(fin, vs, np.float32(0.0))
        A32 = A[t0:t1].astype(np.float32)
        ck["ata"] += A[t0:t1].T @ A[t0:t1]
        ck["atu"] += (A32.T @ u0).astype(np.float64)
        ck["atv"] += (A32.T @ v0).astype(np.float64)
    ck["nt"] += T


BG_CELL_CHUNK = 200000         # cells per bincount pass (RAM, not accuracy)


def bg_hist_add(hist, month0, spd, cell_mask=None):
    """Add speed counts into hist[month0]. spd: (T, nlat, nlon) float32, NaN
    dry. cell_mask: optional (nlat, nlon) bool picking which cells count.

    Chunked over cells on purpose. The whole-grid version built int64
    index arrays and a bincount over every cell x bin at once, which peaked
    near 1 GB per call on the real 1/4 deg grid and contributed to the
    OOM kills Ben hit on 1 Sep 26. Chunked, the temporaries stay ~100 MB
    whatever the grid size."""
    T = spd.shape[0]
    s = spd.reshape(T, -1)
    ncell = s.shape[1]
    flat_hist = hist[month0].reshape(ncell, SPD_NB)
    mask_flat = None if cell_mask is None else cell_mask.reshape(-1)
    for c0 in range(0, ncell, BG_CELL_CHUNK):
        c1 = min(ncell, c0 + BG_CELL_CHUNK)
        sub = s[:, c0:c1]
        fin = np.isfinite(sub)
        if mask_flat is not None:
            fin = fin & mask_flat[None, c0:c1]
        if not fin.any():
            continue
        b = np.clip(np.floor(np.nan_to_num(sub) / SPD_BIN + 1e-6),
                    0, SPD_NB - 1).astype(np.int32)
        cell = np.broadcast_to(np.arange(c1 - c0, dtype=np.int32)[None, :], sub.shape)
        idx = (cell * SPD_NB + b)[fin]
        counts = np.bincount(idx, minlength=(c1 - c0) * SPD_NB)
        flat_hist[c0:c1] += counts.reshape(c1 - c0, SPD_NB).astype(flat_hist.dtype)
        del fin, b, cell, idx, counts


def bg_bottom_index(wet_masks):
    """wet_masks: list of (nlat, nlon) bool, shallow to deep. Deepest wet
    level per cell, -1 where dry at every level."""
    bot = np.full(wet_masks[0].shape, -1, dtype=np.int8)
    for li in range(len(wet_masks)):
        bot[wet_masks[li]] = li
    return bot


# ---------------------------------------------------------------- downloads

def cm_subset(dataset, variables, t0, t1, workdir, fname, depth=None):
    import copernicusmarine
    kwargs = dict(dataset_id=dataset, variables=variables,
                  start_datetime=t0, end_datetime=t1,
                  output_directory=workdir, output_filename=fname,
                  overwrite=True)
    if depth is not None:
        kwargs["minimum_depth"] = depth[0]
        kwargs["maximum_depth"] = depth[1]
    try:
        copernicusmarine.subset(**kwargs)
    except TypeError:
        # older toolbox: no overwrite kwarg, wants force_download
        kwargs.pop("overwrite", None)
        try:
            copernicusmarine.subset(force_download=True, **kwargs)
        except TypeError:
            copernicusmarine.subset(**kwargs)
    return os.path.join(workdir, fname)


def open_uv(path, names):
    import xarray as xr
    ds = xr.open_dataset(path)
    u = ds[names[0]]
    v = ds[names[1]]
    # squeeze a length-1 depth dimension if present
    for dim in list(u.dims):
        if dim not in ("time", "latitude", "longitude") and u.sizes[dim] == 1:
            u = u.squeeze(dim)
            v = v.squeeze(dim)
    hours = (ds["time"].values.astype("datetime64[m]").astype(np.int64)) / 60.0
    lats = ds["latitude"].values
    lons = ds["longitude"].values
    return ds, hours, lats, lons, u, v


def run_tide(args):
    os.makedirs(args.workdir, exist_ok=True)
    ck = load_tide_ck(args.workdir)
    start = np.datetime64(args.tide_start)
    ndays = args.tide_days
    chunks = []
    d = 0
    while d < ndays:
        span = min(TIDE_CHUNK_DAYS, ndays - d)
        chunks.append((str(start + np.timedelta64(d, "D")),
                       str(start + np.timedelta64(d + span, "D") - np.timedelta64(1, "h")),
                       "tide_%03d" % d))
        d += span
    for t0, t1, tag in chunks:
        if ck and tag in ck["done"]:
            continue
        print("[tide] %s .. %s" % (t0, t1))
        sys.stdout.flush()
        path = cm_subset(args.tide_dataset, ["utide", "vtide"], t0 + "T00:00:00", t1 + ":59:59",
                         args.workdir, tag + ".nc")
        ds, hours, lats, lons, u, v = open_uv(path, ["utide", "vtide"])
        lats_d = lats[::DECIM_TIDE]
        lons_d = lons[::DECIM_TIDE]
        if ck is None:
            epoch = str(start) + "T00"
            N = len(lats_d) * len(lons_d)
            ck = {"ata": np.zeros((NCOEF, NCOEF)), "atu": np.zeros((NCOEF, N)),
                  "atv": np.zeros((NCOEF, N)), "nfin": np.zeros(N, dtype=np.int64),
                  "nt": 0, "lats": lats_d, "lons": lons_d, "done": [], "epoch": epoch}
        ep_min = np.datetime64(ck["epoch"].replace("T00", "T00:00"), "m").astype(np.int64)
        # Read the chunk in TIME BLOCKS. accumulate_tide_chunk is purely
        # additive over time, so consecutive blocks are exactly equivalent
        # to one call - but materialising all 120 hourly steps of the native
        # 1/12 deg grid at once is ~4 GB PER VARIABLE, which is what
        # OOM-killed every tide attempt on Ben's 16 GB box (1 Sep 26).
        nT = u.shape[0]
        for b0 in range(0, nT, TIDE_READ_BLOCK):
            b1 = min(nT, b0 + TIDE_READ_BLOCK)
            sel = {"time": slice(b0, b1)}
            if DECIM_TIDE > 1:
                sel["latitude"] = slice(None, None, DECIM_TIDE)
                sel["longitude"] = slice(None, None, DECIM_TIDE)
            ud = np.asarray(u.isel(**sel).values, dtype=np.float32)
            vd = np.asarray(v.isel(**sel).values, dtype=np.float32)
            accumulate_tide_chunk(ck, hours[b0:b1] - ep_min / 60.0, ud, vd)
            del ud, vd
            gc.collect()
        ds.close()
        ck["done"].append(tag)
        save_tide_ck(args.workdir, ck)
        os.remove(path)
        print("[tide] %s done (%d/%d chunks)" % (tag, len(ck["done"]), len(chunks)))
        sys.stdout.flush()
    print("[tide] complete: %d timesteps accumulated" % (ck["nt"] if ck else 0))


def month_span(year, month):
    t0 = "%04d-%02d-01T00:00:00" % (year, month)
    if month == 12:
        t1 = "%04d-01-01T00:00:00" % (year + 1)
    else:
        t1 = "%04d-%02d-01T00:00:00" % (year, month + 1)
    t1 = str(np.datetime64(t1) - np.timedelta64(1, "h"))
    return t0, t1


def run_background(args):
    os.makedirs(args.workdir, exist_ok=True)
    ck = load_bg_ck(args.workdir)
    yy = args.bg_years.split("-")
    years = list(range(int(yy[0]), int(yy[1]) + 1))
    total = len(years) * 12
    for year in years:
        for month in range(1, 13):
            tag = "%04d-%02d" % (year, month)
            if ck and tag in ck["done"]:
                continue
            print("[bg] %s" % tag)
            sys.stdout.flush()
            t0, t1 = month_span(year, month)
            # Once bot_idx is known (any month after the first) each depth
            # level is accumulated and freed as it arrives, so only one
            # level is ever resident. On the very first month the levels are
            # held to derive bot_idx, which is the one expensive month.
            streaming = ck is not None and ck["bot_idx"].max() >= 0
            held, wet_masks = [], []
            for li in range(len(BG_LEVELS)):
                fname = "bg_%s_l%d.nc" % (tag, li)
                path = cm_subset(args.bg_dataset, ["uo", "vo"], t0, t1,
                                 args.workdir, fname, depth=BG_LEVEL_WIN[li])
                ds, hours, lats, lons, u, v = open_uv(path, ["uo", "vo"])
                # Decimate INSIDE the read: .values on the full field
                # materialised the whole 1/12 deg global month (>1 GB per
                # variable, sometimes float64) before throwing 8/9ths of it
                # away. isel pushes the stride down to the netCDF layer.
                sl = {"latitude": slice(None, None, DECIM_BG),
                      "longitude": slice(None, None, DECIM_BG)}
                uu = np.asarray(u.isel(**sl).values, dtype=np.float32)
                vv = np.asarray(v.isel(**sl).values, dtype=np.float32)
                lats_d = lats[::DECIM_BG]
                lons_d = lons[::DECIM_BG]
                ds.close()
                os.remove(path)
                s = np.hypot(uu, vv)
                del uu, vv
                if ck is None:
                    nlat, nlon = s.shape[1], s.shape[2]
                    ck = {"hist_s": np.zeros((12, nlat, nlon, SPD_NB), dtype=np.uint16),
                          "hist_b": np.zeros((12, nlat, nlon, SPD_NB), dtype=np.uint16),
                          "bot_idx": np.full((nlat, nlon), -1, dtype=np.int8),
                          "lats": lats_d, "lons": lons_d, "done": []}
                if streaming:
                    if li == 0:
                        bg_hist_add(ck["hist_s"], month - 1, s)
                    bg_hist_add(ck["hist_b"], month - 1, s,
                                cell_mask=(ck["bot_idx"] == li))
                    del s
                else:
                    wet_masks.append(np.isfinite(s[0]))
                    held.append(s)
                gc.collect()
            if not streaming:
                ck["bot_idx"] = bg_bottom_index(wet_masks)
                bg_hist_add(ck["hist_s"], month - 1, held[0])
                for li in range(len(held)):
                    bg_hist_add(ck["hist_b"], month - 1, held[li],
                                cell_mask=(ck["bot_idx"] == li))
                del held, wet_masks
                gc.collect()
            ck["done"].append(tag)
            save_bg_ck(args.workdir, ck)
            print("[bg] %s done (%d/%d months)" % (tag, len(ck["done"]), total))
            sys.stdout.flush()
    print("[bg] complete")


# ---------------------------------------------------------------- tide statistics

def const_amplitudes_chunk(xu, xv):
    """xu, xv: (NCOEF, C) solved coefficients for one cell chunk. Returns
    dict name -> (C,) semi-major amplitude, plus the M2 major axis compass
    bearing (C,). Amplitudes are found numerically on one cycle (60 samples)
    so ellipse algebra cannot be got wrong."""
    theta = np.linspace(0, 2 * math.pi, 60, endpoint=False)
    ct, st = np.cos(theta)[:, None], np.sin(theta)[:, None]
    amps = {}
    bearing = None
    for i, item in enumerate(CONSTS):
        Au, Bu = xu[1 + 2 * i], xu[2 + 2 * i]
        Av, Bv = xv[1 + 2 * i], xv[2 + 2 * i]
        uu = ct * Au[None, :] + st * Bu[None, :]
        vv = ct * Av[None, :] + st * Bv[None, :]
        spd = np.hypot(uu, vv)
        amps[item[0]] = spd.max(axis=0)
        if item[0] == "M2":
            k = spd.argmax(axis=0)
            un = np.take_along_axis(uu, k[None, :], axis=0)[0]
            vn = np.take_along_axis(vv, k[None, :], axis=0)[0]
            bearing = (np.degrees(np.arctan2(un, vn)) + 360.0) % 180.0
    return amps, bearing


def tide_stats(ck, min_frac=0.98, nodal=True):
    """Solve the harmonic fit and reconstruct a spring-neap cycle, cell
    chunked end to end so the native 1/12 deg grid fits in RAM. Returns a
    dict of (N,) arrays: valid, spring, neap, form, bearing, s25, s50, ns
    (slack runs per day at 0.25 m/s) plus node_deg (the lunar node used for
    the nodal correction, None when nodal=False)."""
    N = ck["atu"].shape[1]
    valid = ck["nfin"] >= min_frac * ck["nt"]
    xu = np.linalg.solve(ck["ata"], ck["atu"])
    xv = np.linalg.solve(ck["ata"], ck["atv"])
    node_deg = None
    if nodal:
        fac, node_deg = nodal_factors(ck["epoch"], ck["nt"])
        for i, item in enumerate(CONSTS):
            xu[1 + 2 * i:3 + 2 * i] /= fac[item[0]]
            xv[1 + 2 * i:3 + 2 * i] /= fac[item[0]]
    # spring / neap come from the MEAN-tide constituents: N2 (the perigean
    # term) is left out by the usual "mean springs" convention, the constant
    # term (residual mean flow) is not a tidal peak, and the diurnal pair
    # stays in so diurnal regimes (Gulf of Mexico, SE Asia) still read.
    keep_sn = np.ones(NCOEF, dtype=bool)
    keep_sn[0] = False
    for i, item in enumerate(CONSTS):
        if item[0] == "N2":
            keep_sn[1 + 2 * i] = False
            keep_sn[2 + 2 * i] = False

    steps = RECON_DAYS * 24 * 60 // RECON_STEP_MIN
    hours = np.arange(steps, dtype=np.float64) * (RECON_STEP_MIN / 60.0)
    A = design_matrix(hours).astype(np.float32)
    spring = np.zeros(N, dtype=np.float32)
    neap = np.zeros(N, dtype=np.float32)
    form = np.zeros(N, dtype=np.float32)
    bearing = np.zeros(N, dtype=np.float32)
    s25 = np.zeros(N, dtype=np.float32)
    s50 = np.zeros(N, dtype=np.float32)
    ns = np.zeros(N, dtype=np.float32)
    per_day = int(steps / float(RECON_DAYS))
    A_sn = np.ascontiguousarray(A[:, keep_sn])
    chunk = 20000
    for c0 in range(0, N, chunk):
        c1 = min(N, c0 + chunk)
        xuC = xu[:, c0:c1]
        xvC = xv[:, c0:c1]
        amps, brg = const_amplitudes_chunk(xuC, xvC)
        semi = amps["M2"] + amps["S2"]
        diur = amps["K1"] + amps["O1"]
        formC = np.where(semi > 1e-4, diur / np.maximum(semi, 1e-9), 99.0)
        form[c0:c1] = formC
        bearing[c0:c1] = brg

        # spring / neap: largest and smallest DAILY peak over the 35 day
        # mean-tide reconstruction. Max and min of a slowly varying envelope
        # do not depend on where the epoch falls in the spring-neap beat;
        # the P90 / P10 of daily maxima used before did (12 percent at
        # springs, 35 percent at neaps for identical constituents).
        usn = A_sn @ xuC[keep_sn].astype(np.float32)
        vsn = A_sn @ xvC[keep_sn].astype(np.float32)
        dmax = np.hypot(usn, vsn).reshape(RECON_DAYS, per_day, -1).max(axis=1)
        spring[c0:c1] = dmax.max(axis=0)
        neap[c0:c1] = dmax.min(axis=0)
        del usn, vsn, dmax

        # slack: mean length of the TURN-BOUNDED runs below the threshold.
        # A run longer than a half cycle is not a turn of the tide, it is a
        # neap lull (days long where the neap peak sits under the threshold);
        # averaging those in put the 999 cap on 43 percent of shelf cells.
        u = A @ xuC.astype(np.float32)
        v = A @ xvC.astype(np.float32)
        spd = np.hypot(u, v)
        del u, v
        cap_steps = np.where(formC > 1.5, 80, 40).astype(np.int32)   # 13.3 h / 6.7 h
        for thr, out in ((0.25, s25), (0.5, s50)):
            below = spd < thr
            tot = below.sum(axis=0)
            csum = np.cumsum(below, axis=0, dtype=np.int32)
            base = np.maximum.accumulate(np.where(below, 0, csum), axis=0)
            pos = csum - base                                   # steps into the current run
            ends = below.copy()
            ends[:-1] &= ~below[1:]
            ends[-1] = False                                     # a run cut by the window end is unknown
            L = np.where(ends, pos, 0)
            ok = (L > 0) & (L <= cap_steps[None, :])
            # a run already under way at the window start is unknown too
            first_cells = np.nonzero(below[0] & ends.any(axis=0))[0]
            if len(first_cells):
                ok[ends[:, first_cells].argmax(axis=0), first_cells] = False
            n_ok = ok.sum(axis=0)
            s_ok = (L * ok).sum(axis=0)
            mean_min = np.where(n_ok > 0, s_ok / np.maximum(n_ok, 1) * RECON_STEP_MIN,
                                np.where(tot > 0, float(SLACK_CAP_MIN), 0.0))
            out[c0:c1] = np.minimum(mean_min, SLACK_CAP_MIN)
            if thr == 0.25:
                day_ok = ok.reshape(RECON_DAYS, per_day, -1).any(axis=1).sum(axis=0)
                ns[c0:c1] = n_ok / np.maximum(day_ok, 1)
            del below, csum, base, pos, ends, L, ok
        del spd
    return {"valid": valid, "spring": spring, "neap": neap, "form": form,
            "bearing": bearing, "s25": s25, "s50": s50, "ns": ns, "node_deg": node_deg}


def bg_stats(ck):
    """P50 / P90 speeds (m/s) per month per cell for surface + bottom, plus a
    validity mask and the bottom level depth in metres."""
    # Per MONTH, in int32. Promoting the whole (12, nlat, nlon, 80) uint16
    # histogram to int64 and cumsum-ing it costs ~7.5 GB PER ARRAY at the
    # real grid size - twice over - which would have OOM-killed the emit
    # after a day of downloading. A month at a time in int32 is ~300 MB and
    # gives identical percentiles (counts per cell-month are in the
    # hundreds, nowhere near an int32).
    out = {}
    for key, hist in (("s", ck["hist_s"]), ("b", ck["hist_b"])):
        nm = hist.shape[0]
        shape_m = hist.shape[1:-1]
        p50 = np.empty((nm,) + shape_m, dtype=np.float64)
        p90 = np.empty((nm,) + shape_m, dtype=np.float64)
        ok = np.empty((nm,) + shape_m, dtype=bool)
        for m in range(nm):
            h = hist[m].astype(np.int32)
            tot = h.sum(axis=-1)
            cum = np.cumsum(h, axis=-1, dtype=np.int32)
            p50b = np.argmax(cum * 2 >= tot[..., None], axis=-1)
            need = np.ceil(0.9 * tot).astype(np.int32)
            p90b = np.argmax(cum >= np.maximum(need, 1)[..., None], axis=-1)
            # bin CENTRE: the upper edge over-read weak near-bed flow by up
            # to 40 percent (a 0.035 m/s median read 0.050)
            p50[m] = np.where(tot > 0, (p50b + 0.5) * SPD_BIN, np.nan)
            p90[m] = np.where(tot > 0, (p90b + 0.5) * SPD_BIN, np.nan)
            ok[m] = tot > 0
            del h, tot, cum, p50b, need, p90b
        out[key + "50"] = p50
        out[key + "90"] = p90
        out[key + "ok"] = ok
    depth = np.full(ck["bot_idx"].shape, -1.0)
    for li in range(len(BG_LEVELS)):
        depth[ck["bot_idx"] == li] = BG_LEVELS[li]
    out["bd"] = depth
    return out


# ---------------------------------------------------------------- emit

def run_emit(args, tide_ck=None, bg_ck=None):
    if tide_ck is None:
        tide_ck = load_tide_ck(args.workdir)
    if bg_ck is None:
        bg_ck = load_bg_ck(args.workdir)
    if tide_ck is None and bg_ck is None:
        raise SystemExit("No checkpoints in %s: run --phase tide / background first." % args.workdir)
    os.makedirs(args.out, exist_ok=True)

    ts = tide_stats(tide_ck) if tide_ck is not None else None
    bs = bg_stats(bg_ck) if bg_ck is not None else None
    # ts and bs hold everything the tiles need; the raw accumulators are
    # gigabytes each and only their coordinates are used from here on.
    for ckd, keys in ((tide_ck, ("ata", "atu", "atv", "nfin")),
                      (bg_ck, ("hist_s", "hist_b"))):
        if ckd is not None:
            for k in keys:
                ckd.pop(k, None)
    gc.collect()

    # master grid = the tide grid (native 1/12 deg) when present, else the
    # background grid. The background may be coarser (DECIM_BG vs DECIM_TIDE):
    # each master cell maps to its nearest background cell by coordinate.
    if tide_ck is not None:
        lats, lons = tide_ck["lats"], tide_ck["lons"]
    else:
        lats, lons = bg_ck["lats"], bg_ck["lons"]
    nlat, nlon = len(lats), len(lons)
    bi = bj = None
    if bg_ck is not None:
        blats, blons = bg_ck["lats"], bg_ck["lons"]

        def nearest_idx(coarse, fine):
            k = np.clip(np.searchsorted(coarse, fine), 0, len(coarse) - 1)
            km = np.maximum(k - 1, 0)
            return np.where(np.abs(coarse[km] - fine) < np.abs(coarse[k] - fine), km, k)

        bi = nearest_idx(np.asarray(blats), np.asarray(lats))
        bj = nearest_idx(np.asarray(blons), np.asarray(lons))

    tide_valid = ts["valid"].reshape(nlat, nlon) if ts else np.zeros((nlat, nlon), dtype=bool)
    if bs is not None:
        bg_valid = bs["sok"].any(axis=0)[np.ix_(bi, bj)]
    else:
        bg_valid = np.zeros((nlat, nlon), dtype=bool)
    anyv = tide_valid | bg_valid
    lat_idx, lon_idx = np.where(anyv)
    print("cells with data: %d (tide %d, background %d)"
          % (len(lat_idx), int(tide_valid.sum()), int(bg_valid.sum())))

    if ts:
        for key in ("spring", "neap", "form", "bearing", "s25", "s50", "ns"):
            ts[key] = ts[key].reshape(nlat, nlon)

    tiles = {}
    for k in range(len(lat_idx)):
        i, j = int(lat_idx[k]), int(lon_idx[k])
        lat = float(lats[i])
        lon = float(lons[j])
        # min(17, ...) and % 36 were fossils from the wave emitter's
        # 10 degree tiles (18 lat bands, 36 lon bands). At 5 degrees there
        # are 36 lat bands and 72 lon bands, so the lat cap filed every
        # cell north of -5 into the c_-5_* tiles and the lon modulo filed
        # every cell east of Greenwich into western tiles - present in the
        # emit but unfindable by the client. Found 1 Sep 26 when the North
        # Sea had "no data" (lat), then again when c_55_0 was missing (lon).
        ti = int(min(180 // TILE_DEG - 1, (lat + 90) // TILE_DEG))
        tj = int((lon + 180) // TILE_DEG) % (360 // TILE_DEG)
        tid = "c_%d_%d" % (-90 + ti * TILE_DEG, -180 + tj * TILE_DEG)
        t = tiles.setdefault(tid, {"format": 1, "lat": [], "lon": [],
                                   "s5": [], "s9": [], "b5": [], "b9": [], "bd": [],
                                   "ts": [], "tn": [], "tf": [], "tb": [],
                                   "s25": [], "s50": [], "ns": []})
        t["lat"].append(round(lat, 3))
        t["lon"].append(round(lon, 3))
        if bs is not None and bg_valid[i, j]:
            ii, jj = int(bi[i]), int(bj[j])
            for key, name in (("s50", "s5"), ("s90", "s9"), ("b50", "b5"), ("b90", "b9")):
                col = []
                for m in range(12):
                    v = bs[key][m, ii, jj]
                    col.append(-1 if not np.isfinite(v) else int(round(v * 100)))
                t[name].append(col)
            t["bd"].append(round(float(bs["bd"][ii, jj]), 1) if bs["bd"][ii, jj] > 0 else -1)
        else:
            for name in ("s5", "s9", "b5", "b9"):
                t[name].append([-1] * 12)
            t["bd"].append(-1)
        if ts and tide_valid[i, j]:
            t["ts"].append(int(round(ts["spring"][i, j] * 100)))
            t["tn"].append(int(round(ts["neap"][i, j] * 100)))
            t["tf"].append(int(round(min(ts["form"][i, j], 99.0) * 100)))
            t["tb"].append(int(round(ts["bearing"][i, j])) % 180)
            t["s25"].append(int(round(ts["s25"][i, j])))
            t["s50"].append(int(round(ts["s50"][i, j])))
            t["ns"].append(int(round(ts["ns"][i, j] * 10)))
        else:
            for name in ("ts", "tn", "tf", "tb", "s25", "s50", "ns"):
                t[name].append(-1)

    for tid, t in tiles.items():
        with open(os.path.join(args.out, tid + ".json"), "w") as fh:
            json.dump(t, fh, separators=(",", ":"))

    manifest = {
        "format": 1,
        "source": "CMEMS",
        "source_label": "Copernicus Marine Service (GLORYS12 + tidal barotropic solution)",
        "attribution": ATTRIBUTION,
        "tile_deg": TILE_DEG,
        "max_snap_km": 25 if tide_ck is not None else 60,
        "bg_period": (args.bg_years if bg_ck is not None else None),
        "nodal_node_deg": (round(float(ts["node_deg"]), 1) if ts and ts.get("node_deg") is not None else None),
        "tide_window": (args.tide_start + " + " + str(args.tide_days) + " days"
                        if tide_ck is not None else None),
        "tiles": sorted(tiles.keys()),
    }
    with open(os.path.join(args.out, "manifest.json"), "w") as fh:
        json.dump(manifest, fh, indent=1)
    sizes = sum(os.path.getsize(os.path.join(args.out, f)) for f in os.listdir(args.out))
    print("emitted %d cur tiles + manifest to %s (%.1f MB)" % (len(tiles), args.out, sizes / 1e6))


# ---------------------------------------------------------------- synthetic self test

def run_synthetic(args):
    """Round trip on a small grid with known harmonics, no network, no
    copernicusmarine import."""
    print("synthetic self test...")
    lats = 50.0 + 0.25 * np.arange(9)
    lons = 0.0 + 0.25 * np.arange(13)
    nlat, nlon = len(lats), len(lons)
    N = nlat * nlon

    # probe cells
    A_ij = (2, 4)    # rectilinear M2 east-west, 1.0 m/s
    B_ij = (2, 8)    # diurnal K1, 0.8 m/s
    C_ij = (6, 4)    # rotary M2, 0.6 m/s constant speed
    wM2 = omega(CONSTS[0][1])
    wK1 = omega(CONSTS[3][1])
    # the "observed" series carry the nodal modulation of the window, so the
    # nominal amplitudes below must come back out after the correction
    fac = nodal_factors("2025-01-01T00", 90 * 24)[0]
    fM2, fK1 = float(fac["M2"]), float(fac["K1"])

    ndays = 90
    ck = None
    for d0 in range(0, ndays, TIDE_CHUNK_DAYS):
        hrs = np.arange(d0 * 24, min(ndays, d0 + TIDE_CHUNK_DAYS) * 24, dtype=np.float64)
        T = len(hrs)
        u = np.zeros((T, nlat, nlon), dtype=np.float32)
        v = np.zeros((T, nlat, nlon), dtype=np.float32)
        u += (0.3 * fM2 * np.cos(wM2 * hrs))[:, None, None].astype(np.float32)
        u[:, A_ij[0], A_ij[1]] = 1.0 * fM2 * np.cos(wM2 * hrs)
        u[:, B_ij[0], B_ij[1]] = 0.8 * fK1 * np.cos(wK1 * hrs)
        u[:, C_ij[0], C_ij[1]] = 0.6 * fM2 * np.cos(wM2 * hrs)
        v[:, C_ij[0], C_ij[1]] = 0.6 * fM2 * np.sin(wM2 * hrs)
        u[:, 0, 0] = np.nan     # a dry cell
        v[:, 0, 0] = np.nan
        if ck is None:
            ck = {"ata": np.zeros((NCOEF, NCOEF)), "atu": np.zeros((NCOEF, N)),
                  "atv": np.zeros((NCOEF, N)), "nfin": np.zeros(N, dtype=np.int64),
                  "nt": 0, "lats": lats, "lons": lons, "done": [], "epoch": "2025-01-01T00"}
        accumulate_tide_chunk(ck, hrs, u, v)

    # background on a 3x coarser grid, like the real DECIM_BG vs DECIM_TIDE
    # split, so the emit-side nearest-cell mapping is exercised
    blats, blons = lats[::3], lons[::3]
    bnlat, bnlon = len(blats), len(blons)
    bg = {"hist_s": np.zeros((12, bnlat, bnlon, SPD_NB), dtype=np.uint16),
          "hist_b": np.zeros((12, bnlat, bnlon, SPD_NB), dtype=np.uint16),
          "bot_idx": np.full((bnlat, bnlon), -1, dtype=np.int8),
          "lats": blats, "lons": blons, "done": []}
    for m in range(12):
        spds = np.full((len(BG_LEVELS), 30, bnlat, bnlon), np.nan, dtype=np.float32)
        spds[0] = 0.30
        spds[1] = 0.10          # bottom = level 1 (29 m) everywhere
        spds[:, :, 0, 0] = np.nan
        if m == 0:
            # first-month path: levels held, bot_idx derived from wet masks
            wet = [np.isfinite(spds[li][0]) for li in range(len(BG_LEVELS))]
            bg["bot_idx"] = bg_bottom_index(wet)
            bg_hist_add(bg["hist_s"], m, spds[0])
            for li in range(len(BG_LEVELS)):
                bg_hist_add(bg["hist_b"], m, spds[li], cell_mask=(bg["bot_idx"] == li))
        else:
            # streaming path: one level in memory at a time
            for li in range(len(BG_LEVELS)):
                if li == 0:
                    bg_hist_add(bg["hist_s"], m, spds[li])
                bg_hist_add(bg["hist_b"], m, spds[li], cell_mask=(bg["bot_idx"] == li))
    # the two paths must agree exactly on identical input (month 0 held,
    # month 1 streamed): this is what lets a resumed build switch paths
    # mid-run without a seam in the histograms
    assert np.array_equal(bg["hist_s"][0], bg["hist_s"][1]), "held vs streamed surface mismatch"
    assert np.array_equal(bg["hist_b"][0], bg["hist_b"][1]), "held vs streamed bottom mismatch"
    assert bg["bot_idx"][1, 1] == 1 and bg["bot_idx"][0, 0] == -1, "bottom index wrong"

    class E(object):
        pass
    em = E()
    em.workdir = args.workdir
    em.out = args.out
    em.bg_years = "synthetic"
    em.tide_start = "2025-01-01"
    em.tide_days = 90
    run_emit(em, tide_ck=ck, bg_ck=bg)

    with open(os.path.join(args.out, "manifest.json")) as fh:
        mf = json.load(fh)
    assert mf["format"] == 1 and len(mf["tiles"]) == 1, mf["tiles"]
    with open(os.path.join(args.out, mf["tiles"][0] + ".json")) as fh:
        tile = json.load(fh)

    def cell(ij):
        for c in range(len(tile["lat"])):
            if abs(tile["lat"][c] - lats[ij[0]]) < 1e-6 and abs(tile["lon"][c] - lons[ij[1]]) < 1e-6:
                return c
        raise AssertionError("probe cell missing")

    # dry cell absent
    try:
        cell((0, 0))
        raise SystemExit("dry cell was emitted")
    except AssertionError:
        pass

    a = cell(A_ij)
    assert abs(tile["ts"][a] - 100) <= 3, tile["ts"][a]
    assert abs(tile["tn"][a] - 100) <= 3, tile["tn"][a]
    assert tile["tf"][a] <= 25, tile["tf"][a]
    assert abs(tile["tb"][a] - 90) <= 3, tile["tb"][a]
    # |cos| < 0.5 for 60 deg of each 180 deg half cycle: 124 min per slack
    assert abs(tile["s50"][a] - 124) <= 12, tile["s50"][a]
    assert abs(tile["s25"][a] - 60) <= 12, tile["s25"][a]
    assert abs(tile["ns"][a] - 39) <= 3, tile["ns"][a]

    b = cell(B_ij)
    assert tile["tf"][b] >= 150, tile["tf"][b]
    assert abs(tile["ts"][b] - 80) <= 3, tile["ts"][b]
    # |0.8 cos| < 0.5 for 77.4 deg of each half cycle of 11.97 h: ~308 min
    assert abs(tile["s50"][b] - 308) <= 25, tile["s50"][b]
    assert abs(tile["ns"][b] - 20) <= 3, tile["ns"][b]

    c = cell(C_ij)
    assert abs(tile["ts"][c] - 60) <= 3, tile["ts"][c]
    assert tile["s50"][c] == 0 and tile["s25"][c] == 0, (tile["s50"][c], tile["s25"][c])
    assert tile["ns"][c] == 0, tile["ns"][c]

    # background: constant 0.30 surface / 0.10 bottom -> bin centres (31, 11)
    assert 30 <= tile["s5"][a][0] <= 33, tile["s5"][a][0]
    assert 30 <= tile["s9"][a][5] <= 33, tile["s9"][a][5]
    assert 10 <= tile["b5"][a][0] <= 13, tile["b5"][a][0]
    assert abs(tile["bd"][a] - 29.4) < 0.06, tile["bd"][a]
    print("SELF TEST PASS")


# ---------------------------------------------------------------- main

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--workdir", default="./cur_work")
    ap.add_argument("--out", default=os.path.join(os.path.dirname(__file__), "..", "web", "data", "cur"))
    ap.add_argument("--phase", choices=["tide", "background"], help="download + accumulate one phase")
    ap.add_argument("--emit", action="store_true", help="write cur tiles from the checkpoints")
    ap.add_argument("--synthetic", action="store_true", help="self test without network")
    ap.add_argument("--tide-dataset", default=TIDE_DATASET)
    ap.add_argument("--bg-dataset", default=BG_DATASET)
    ap.add_argument("--tide-start", default="2025-01-01")
    ap.add_argument("--tide-days", type=int, default=90)
    ap.add_argument("--bg-years", default="2012-2021", help="inclusive span; GLORYS12 my runs to 2021")
    args = ap.parse_args()

    if args.synthetic:
        run_synthetic(args)
        return
    if args.phase == "tide":
        run_tide(args)
    if args.phase == "background":
        run_background(args)
    if args.emit:
        run_emit(args)
    if not (args.phase or args.emit):
        ap.print_help()
        sys.exit(1)


if __name__ == "__main__":
    main()
