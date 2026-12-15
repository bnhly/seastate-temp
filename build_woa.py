#!/usr/bin/env python3
"""Sea State Explorer: the water column from the World Ocean Atlas (15 Dec 26).

Ben: thermoclines, sound speed and density at depth "for submarine
purposes". Source: NOAA World Ocean Atlas 2023 (WOA23), 1991-2020 climate
normal, 1/4 degree, monthly objectively analysed temperature (t_an) and
salinity (s_an) at 57 standard depths from the surface to 1500 m. Public
domain (NOAA NCEI).

Output (--out, normally webdata/data/woa):
  manifest.json  {format 1, depths [57], res 0.25, tile_deg 2, scale 0.002,
                  fill -32768, tiles [ids], mld [12 file names], attribution}
  w_<lat>_<lon>.bin
                 gzip of int16 little endian. The 2 x 2 degree tile's 8 x 8 cells,
                 row major from the SW corner (rows south to north); for each
                 cell, for each month (Jan..Dec), temperature at the 57
                 depths then salinity at the 57 depths, value / 500 (deg C,
                 practical salinity). -32768 = no data (below the seabed or
                 none analysed). Each 57 value column is stored as its first
                 value then level to level differences.
  mld_01.bin .. mld_12.bin
                 uint8, 720 rows (south to north) x 1440: mixed layer depth
                 in 5 m steps (value x 5 m), 255 = no data. Density threshold
                 0.03 kg/m3 against 10 m (de Boyer Montegut et al. 2004),
                 density from EOS-80 at surface pressure (sigma-t).

Usage:
  python3 build_woa.py --src DIR_WITH_THE_24_FILES --out webdata/data/woa
  python3 build_woa.py --stage T.nc S.nc MONTH --work DIR   (one month at a time)
  python3 build_woa.py --work DIR --out webdata/data/woa    (after all 12 are staged)
  python3 build_woa.py --selftest
"""

import argparse
import glob
import json
import os
import shutil
import sys

import numpy as np

TILE = 2
RES = 0.25
NC = int(TILE / RES)          # cells per tile side
SCALE = 500.0                 # stored = value x 500
FILL = -32768
ATTRIBUTION = ("Water column: NOAA World Ocean Atlas 2023 (Locarnini et al. 2024; Reagan et al. 2024), "
               "1991-2020 monthly temperature and salinity, 1/4 degree.")


def sigma_t(t, s):
    """EOS-80 density at surface pressure minus 1000 (kg/m3), UNESCO 1981"""
    rw = (999.842594 + 6.793952e-2 * t - 9.095290e-3 * t ** 2 + 1.001685e-4 * t ** 3
          - 1.120083e-6 * t ** 4 + 6.536332e-9 * t ** 5)
    a = 8.24493e-1 - 4.0899e-3 * t + 7.6438e-5 * t ** 2 - 8.2467e-7 * t ** 3 + 5.3875e-9 * t ** 4
    b = -5.72466e-3 + 1.0227e-4 * t - 1.6546e-6 * t ** 2
    c = 4.8314e-4
    s = np.maximum(s, 0)
    return rw + a * s + b * s ** 1.5 + c * s ** 2 - 1000.0


def mld(t, s, depths, ref_idx=2, dthr=0.03):
    """t, s (L, ...) with NaN below the bottom. Returns mixed layer depth (m),
    NaN where the 10 m reference is missing. A column never exceeding the
    threshold returns its deepest valid depth."""
    sg = sigma_t(t, s)
    ref = sg[ref_idx]
    target = ref + dthr
    L = len(depths)
    out = np.full(ref.shape, np.nan, np.float32)
    done = np.isnan(ref)
    last = np.full(ref.shape, np.nan, np.float32)
    for k in range(ref_idx + 1, L):
        ok = ~np.isnan(sg[k]) & ~done
        last = np.where(ok, depths[k], last)
        hit = ok & (sg[k] >= target)
        if hit.any():
            d0, d1 = depths[k - 1], depths[k]
            s0 = sg[k - 1]
            with np.errstate(divide="ignore", invalid="ignore"):
                frac = np.where(np.abs(sg[k] - s0) > 1e-9, (target - s0) / (sg[k] - s0), 0.0)
            out = np.where(hit, d0 + np.clip(frac, 0, 1) * (d1 - d0), out)
            done = done | hit
    out = np.where(np.isnan(out) & ~np.isnan(ref), last, out)
    return out


def find_files(src):
    t = sorted(glob.glob(os.path.join(src, "woa23_*_t[0-1][0-9]_04.nc")))
    s = sorted(glob.glob(os.path.join(src, "woa23_*_s[0-1][0-9]_04.nc")))
    tm = dict((int(os.path.basename(p).split("_t")[1][:2]), p) for p in t)
    sm = dict((int(os.path.basename(p).split("_s")[1][:2]), p) for p in s)
    miss = [m for m in range(1, 13) if m not in tm or m not in sm]
    if miss:
        raise SystemExit("missing months %s in %s" % (miss, src))
    return tm, sm


def pack_tile(arr):
    """(rows, cols, 12, 2, L) int values with FILL -> gzip of int16 where each
    column is its first value then level to level differences (FILL stays
    FILL). Smooth columns become small numbers that gzip well: about a
    twentieth of the plain size."""
    import gzip
    d = arr.copy()
    prev_ok = arr[..., :-1] != FILL
    d[..., 1:] = np.where(prev_ok, arr[..., 1:] - arr[..., :-1], arr[..., 1:])   # after a gap: the value itself
    d = np.where(arr == FILL, FILL, d)
    if np.abs(d[d != FILL]).max(initial=0) > 32767:
        raise ValueError("difference too large for int16")
    return gzip.compress(d.astype("<i2").tobytes(), 9, mtime=0)


def unpack_tile(data, L):
    import gzip
    d = np.frombuffer(gzip.decompress(data), "<i2").astype(np.int32).reshape(-1, L)
    out = d.copy()
    for k in range(1, L):
        out[:, k] = np.where(d[:, k] == FILL, FILL,
                             np.where(out[:, k - 1] == FILL, d[:, k], out[:, k - 1] + d[:, k]))
    return out


def build(read_month, depths, out, nlat=720, nlon=1440):
    """read_month(m) -> (t, s) arrays (L, nlat, nlon) float with NaN for no
    data, rows south to north, lon from -180."""
    L = len(depths)
    tmp = out.rstrip("/") + ".new"
    shutil.rmtree(tmp, ignore_errors=True)
    os.makedirs(tmp)
    store = np.full((12, 2, L, nlat, nlon), FILL, np.int16)
    mlds = []
    for m in range(12):
        t, s = read_month(m)
        for v, arr in ((0, t), (1, s)):
            q = np.where(np.isnan(arr), FILL, np.clip(np.rint(arr * SCALE), -32767, 32767))
            store[m, v] = q.astype(np.int16)
        md = mld(t, s, np.asarray(depths, np.float32))
        enc = np.where(np.isnan(md), 255, np.clip(np.rint(md / 5.0), 0, 254)).astype(np.uint8)
        name = "mld_%02d.bin" % (m + 1)
        enc.tofile(os.path.join(tmp, name))
        mlds.append(name)
        print("month %d read, mixed layer median %.0f m" % (m + 1, np.nanmedian(md)), flush=True)
        del t, s
    tiles = []
    for ti in range(nlat // NC):
        for tj in range(nlon // NC):
            blk = store[:, :, :, ti * NC:(ti + 1) * NC, tj * NC:(tj + 1) * NC]
            if not (blk[:, 0, 0] != FILL).any():
                continue
            # (12, 2, L, NC, NC) -> (NC rows, NC cols, 12, 2, L)
            arr = np.ascontiguousarray(blk.transpose(3, 4, 0, 1, 2)).astype(np.int32)
            tid = "w_%d_%d" % (-90 + ti * TILE, -180 + tj * TILE)
            with open(os.path.join(tmp, tid + ".bin"), "wb") as fh:
                fh.write(pack_tile(arr))
            tiles.append(tid)
    mf = {"format": 1, "depths": [float(d) for d in depths], "res": RES, "tile_deg": TILE, "scale": 1.0 / SCALE,
          "fill": FILL, "enc": "gzip-diff", "tiles": tiles, "mld": mlds, "mld_step_m": 5, "attribution": ATTRIBUTION,
          "layout": "gzip of int16; cell rows S to N, cols W to E; per cell: 12 months x (T[L], S[L]); "
                    "each column holds its first value then level differences, -32768 = none"}
    with open(os.path.join(tmp, "manifest.json"), "w") as fh:
        json.dump(mf, fh, separators=(",", ":"))
    shutil.rmtree(out, ignore_errors=True)
    os.replace(tmp, out)
    size = sum(os.path.getsize(os.path.join(out, f)) for f in os.listdir(out))
    print("wrote %d tiles + 12 mixed layer maps, %.0f MB to %s" % (len(tiles), size / 1e6, out))


def selftest():
    print("woa self test...")
    depths = [0, 5, 10, 15, 20, 25, 30, 40, 50, 75, 100, 150, 200, 300, 500, 1000, 1500]

    def read_month(m):
        z = np.asarray(depths, np.float32)[:, None, None]
        layer = 40.0 + 10 * m          # mixed layer deepens through the year
        t = np.where(z <= layer, 20.0, 20.0 - (z - layer) * 0.05)
        t = np.broadcast_to(t, (len(depths), 8, 16)).astype(np.float32).copy()
        s = np.full_like(t, 35.0)
        t[z[:, 0, 0] > 300, 0, 0] = np.nan           # a shallow cell
        s[z[:, 0, 0] > 300, 0, 0] = np.nan
        return t, s
    out = "/tmp/woa_selftest"
    build(read_month, depths, out, nlat=8, nlon=16)
    mf = json.load(open(os.path.join(out, "manifest.json")))
    assert mf["tiles"] == ["w_-90_-180", "w_-90_-178"], mf["tiles"]
    a = unpack_tile(open(os.path.join(out, "w_-90_-180.bin"), "rb").read(), len(depths)).reshape(8, 8, 12, 2, len(depths))
    assert abs(a[3, 3, 0, 0, 5] / SCALE - 20) < 1e-6 and abs(a[3, 3, 0, 0, -1] / SCALE - (20 - (1500 - 40) * 0.05)) < 1e-3
    assert a[0, 0, 0, 0, -1] == FILL and abs(a[0, 0, 0, 0, 0] / SCALE - 20) < 1e-6
    md = np.fromfile(os.path.join(out, "mld_01.bin"), np.uint8).reshape(8, 16)
    md7 = np.fromfile(os.path.join(out, "mld_07.bin"), np.uint8).reshape(8, 16)
    # Jan layer 40 m: density +0.03 needs about 0.12 deg C of cooling = 2.4 m below
    assert 40 <= md[3, 3] * 5 <= 55, md[3, 3] * 5
    assert md7[3, 3] > md[3, 3], (md7[3, 3], md[3, 3])
    st = sigma_t(np.array(15.0), np.array(35.0))
    assert abs(st - 25.97) < 0.02, st          # UNESCO check value: 1025.97 at 15 C, 35
    shutil.rmtree(out, ignore_errors=True)
    print("woa self test PASSED")


def read_nc(path, name):
    import netCDF4
    ds = netCDF4.Dataset(path)
    v = ds.variables[name]
    v.set_auto_mask(True)
    arr = np.ma.filled(v[0].astype(np.float32), np.nan)
    depths = [float(x) for x in ds.variables["depth"][:]]
    lat = ds.variables["lat"][:]
    lon = ds.variables["lon"][:]
    ds.close()
    if lat[0] > lat[-1] or abs(lon[0] + 179.875) > 1e-3 or len(lat) != 720 or len(lon) != 1440:
        raise SystemExit("unexpected WOA grid in %s" % path)
    return arr, depths


def stage_month(tpath, spath, work, m):
    """one month's two files -> work/mMM.npz (int16, value x 500), so the
    data host never holds all 24 source files (14 GB) at once"""
    t, depths = read_nc(tpath, "t_an")
    s, _ = read_nc(spath, "s_an")
    q = lambda a: np.where(np.isnan(a), FILL, np.clip(np.rint(a * SCALE), -32767, 32767)).astype(np.int16)
    os.makedirs(work, exist_ok=True)
    np.savez(os.path.join(work, "m%02d.npz" % m), t=q(t), s=q(s), depths=np.asarray(depths, np.float32))
    print("staged month %d" % m)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--src")
    ap.add_argument("--out")
    ap.add_argument("--stage", nargs=3, metavar=("T_NC", "S_NC", "MONTH"),
                    help="stage one month into --work, then delete nothing (the caller does)")
    ap.add_argument("--work")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()
    if a.selftest:
        selftest()
        return
    if a.stage:
        stage_month(a.stage[0], a.stage[1], a.work, int(a.stage[2]))
        return
    if a.work and a.out:
        files = [os.path.join(a.work, "m%02d.npz" % (m + 1)) for m in range(12)]
        miss = [f for f in files if not os.path.exists(f)]
        if miss:
            raise SystemExit("not staged: %s" % miss)
        depths = [float(x) for x in np.load(files[0])["depths"]]

        def read_staged(m):
            z = np.load(files[m])
            f = lambda a: np.where(a == FILL, np.nan, a.astype(np.float32) / SCALE)
            return f(z["t"]), f(z["s"])
        build(read_staged, depths, a.out)
        return
    if not (a.src and a.out):
        ap.print_help()
        sys.exit(1)
    import netCDF4
    tm, sm = find_files(a.src)
    d0 = netCDF4.Dataset(tm[1])
    depths = [float(x) for x in d0.variables["depth"][:]]
    lat = d0.variables["lat"][:]
    lon = d0.variables["lon"][:]
    if lat[0] > lat[-1] or abs(lon[0] + 179.875) > 1e-3 or len(lat) != 720 or len(lon) != 1440:
        raise SystemExit("unexpected WOA grid")
    d0.close()

    def read_month(m):
        out = []
        for path, name in ((tm[m + 1], "t_an"), (sm[m + 1], "s_an")):
            ds = netCDF4.Dataset(path)
            v = ds.variables[name]
            v.set_auto_mask(True)
            arr = np.ma.filled(v[0].astype(np.float32), np.nan)
            ds.close()
            out.append(arr)
        return out[0], out[1]
    build(read_month, depths, a.out)


if __name__ == "__main__":
    main()
