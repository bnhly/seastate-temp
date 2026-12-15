#!/usr/bin/env python3
"""Sea State Explorer: seabed depth tiles from GEBCO (15 Dec 26).

Ben: improve the bathymetry "for submarine purposes" (shaded relief, depth
bands, slope, exact depth at a click, depth profiles). One pyramid of depth
tiles serves all of them; the browser draws each view from the numbers.

Source: the GEBCO_2024 Grid (GEBCO Compilation Group 2024), 15 arc-second
global elevation, netCDF (variable "elevation", int16 metres, negative below
sea level, rows south to north). Free to use with attribution.

Output (--out, normally webdata/data/bathy):
  manifest.json   {format 1, offset, px 240, lat0, lon0, levels [{z, span_deg,
                   rows, cols, count, bits}], attribution}; bits = base64
                   bitmap of the tiles written, bit (row * cols + col)
  z<z>/b_<lat>_<lon>.png
                  240 x 240 RGB PNG covering span_deg x span_deg from the SW
                  corner (lat, lon), rows NORTH to south (image order).
                  value = elevation + OFFSET as R * 256 + G, B = 1 for data,
                  0 for no data. Elevation is the block MEAN at the coarser
                  levels, the source value at the finest (z5, 1 degree tiles,
                  15 arc-seconds a pixel). Tiles that are land throughout are
                  not written.

Usage:
  python3 build_gebco.py --src GEBCO_2024_CF.nc --out webdata/data/bathy
  python3 build_gebco.py --selftest
"""

import argparse
import json
import os
import shutil
import struct
import sys
import zlib

import numpy as np

PX = 240                      # pixels per tile side
SPANS = [32, 16, 8, 4, 2, 1]  # degrees per tile, z0 .. z5
OFFSET = 12000                # stored value = elevation + OFFSET (0 .. 21000 m covers the globe)
SRC_PER_DEG = 240             # GEBCO 15 arc-second cells per degree
ATTRIBUTION = ("Seabed depth: GEBCO Compilation Group (2024) GEBCO 2024 Grid "
               "(doi:10.5285/1c44ce99-0a0d-5f4f-e063-7086abc0ea0f).")


def png_rgb(arr):
    """arr (h, w, 3) uint8 -> PNG bytes. Each row takes whichever of the Sub,
    Up and Paeth filters leaves the smallest residuals (the usual heuristic):
    depth grids are smooth both ways, and Up alone or Sub alone wastes a lot."""
    h, w, _ = arr.shape
    x = arr.astype(np.int16).reshape(h, w * 3)
    a = np.zeros_like(x); a[:, 3:] = x[:, :-3]                 # left
    b = np.zeros_like(x); b[1:, :] = x[:-1, :]                 # up
    c = np.zeros_like(x); c[1:, 3:] = x[:-1, :-3]              # up left
    p = a + b - c
    pa, pb, pc = np.abs(p - a), np.abs(p - b), np.abs(p - c)
    pred = np.where((pa <= pb) & (pa <= pc), a, np.where(pb <= pc, b, c))
    cands = [(1, (x - a) & 255), (2, (x - b) & 255), (4, (x - pred) & 255)]
    rows = []
    best_cost = None
    for ftype, res in cands:
        r = res.astype(np.int16)
        cost = np.minimum(r, 256 - r).sum(axis=1)
        if best_cost is None:
            best_cost, best_type, best = cost, np.full(h, ftype), res.copy()
        else:
            take = cost < best_cost
            best_cost = np.where(take, cost, best_cost)
            best_type = np.where(take, ftype, best_type)
            best[take] = res[take]
    raw = np.concatenate([best_type[:, None].astype(np.uint8), best.astype(np.uint8)], axis=1).tobytes()

    def chunk(tag, data):
        c = struct.pack(">I", len(data)) + tag + data
        return c + struct.pack(">I", zlib.crc32(tag + data) & 0xffffffff)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) +
            chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b""))


def encode(elev, valid):
    """elevation (h, w) float -> RGB uint8 with the value packed in R, G."""
    v = np.clip(np.rint(elev) + OFFSET, 0, 65535).astype(np.int64)
    out = np.zeros(elev.shape + (3,), np.uint8)
    out[..., 0] = (v >> 8) & 255
    out[..., 1] = v & 255
    out[..., 2] = valid.astype(np.uint8)
    out[~valid] = 0
    return out


def block_mean(a, k):
    """mean over k x k blocks of a 2-D float array whose shape divides by k"""
    if k == 1:
        return a
    h, w = a.shape
    return a.reshape(h // k, k, w // k, k).mean(axis=(1, 3))


def tile_png(blk_sum, blk_cnt):
    """sum and count arrays (240, 240), rows south to north -> PNG bytes,
    or None when there is no water in the tile"""
    valid = blk_cnt > 0
    if not valid.any():
        return None
    elev = np.where(valid, blk_sum / np.maximum(blk_cnt, 1e-9), 0.0)
    if elev[valid].min() >= 0:                       # land throughout
        return None
    return png_rgb(encode(elev[::-1], valid[::-1]))  # image rows north to south


def bitmap_b64(ids, nrow, ncol):
    """set of (row, col) -> base64 bitmap, bit (row * ncol + col), LSB first"""
    import base64
    bits = np.zeros(nrow * ncol, np.uint8)
    for r, c in ids:
        bits[r * ncol + c] = 1
    return base64.b64encode(np.packbits(bits, bitorder="little").tobytes()).decode("ascii")


BAND = 8                      # degrees of source read at a time (z2 .. z5 are built from it)
GLOBAL_PER_DEG = 15           # the coarse grid z0 and z1 are built from (z1 is 15 px a degree)


def build(read_band, nlat_src, out, lat0=-90.0, lon0=-180.0):
    """read_band(r0, r1) -> int16 array (r1 - r0, 360 * SRC_PER_DEG) of source
    rows r0..r1 (south to north). Memory: one 8 degree band of int16 (about
    330 MB at full GEBCO size) plus a 15 cells a degree global grid."""
    tmp = out.rstrip("/") + ".new"
    shutil.rmtree(tmp, ignore_errors=True)
    for z in range(len(SPANS)):
        os.makedirs(os.path.join(tmp, "z%d" % z))
    have = dict((z, set()) for z in range(len(SPANS)))
    wsrc = 360 * SRC_PER_DEG
    gk = SRC_PER_DEG // GLOBAL_PER_DEG
    gsum = np.zeros((180 * GLOBAL_PER_DEG, 360 * GLOBAL_PER_DEG), np.float64)
    gcnt = np.zeros_like(gsum)
    nband = int(np.ceil(180.0 / BAND))
    nwritten = 0

    def put(z, la, lo, png):
        span = SPANS[z]
        r = int(round((la - lat0) / span))
        c = int(round((lo - lon0) / span))
        with open(os.path.join(tmp, "z%d" % z, "b_%d_%d.png" % (la, lo)), "wb") as fh:
            fh.write(png)
        have[z].add((r, c))

    for b in range(nband):
        r0 = b * BAND * SRC_PER_DEG
        if r0 >= nlat_src:
            break
        r1 = min(nlat_src, r0 + BAND * SRC_PER_DEG)
        raw = read_band(r0, r1)
        if raw.shape[0] < BAND * SRC_PER_DEG:
            pad = np.full((BAND * SRC_PER_DEG - raw.shape[0], wsrc), 32767, np.int16)
            raw = np.concatenate([raw, pad], axis=0)
        blat = lat0 + b * BAND
        for cb in range(360 // BAND):
            c0 = cb * BAND * SRC_PER_DEG
            blk = raw[:, c0:c0 + BAND * SRC_PER_DEG].astype(np.float32)
            valid = np.abs(blk) < 30000                       # 32767 / -32767 = no data
            filled = np.where(valid, blk, 0.0)
            vf = valid.astype(np.float32)
            # coarse global grid for z0 and z1
            gs = filled.reshape(-1, gk, filled.shape[1] // gk, gk).sum(axis=(1, 3))
            gc = vf.reshape(-1, gk, vf.shape[1] // gk, gk).sum(axis=(1, 3))
            gr0 = b * BAND * GLOBAL_PER_DEG
            gc0 = cb * BAND * GLOBAL_PER_DEG
            nr = min(gs.shape[0], gsum.shape[0] - gr0)        # the last band runs past the pole: padding only
            gsum[gr0:gr0 + nr, gc0:gc0 + gs.shape[1]] = gs[:nr]
            gcnt[gr0:gr0 + nr, gc0:gc0 + gs.shape[1]] = gc[:nr]
            if not valid.any() or filled[valid].min() >= 0:
                continue
            blon = lon0 + cb * BAND
            for z in range(len(SPANS)):
                span = SPANS[z]
                if span > BAND:
                    continue
                k = span * SRC_PER_DEG // PX
                n = BAND // span
                S = span * SRC_PER_DEG
                for tr in range(n):
                    for tc in range(n):
                        f = filled[tr * S:(tr + 1) * S, tc * S:(tc + 1) * S]
                        v = vf[tr * S:(tr + 1) * S, tc * S:(tc + 1) * S]
                        if k > 1:
                            f = f.reshape(PX, k, PX, k).sum(axis=(1, 3))
                            v = v.reshape(PX, k, PX, k).sum(axis=(1, 3))
                        png = tile_png(f, v)
                        if png is None:
                            continue
                        put(z, int(round(blat + tr * span)), int(round(blon + tc * span)), png)
                        nwritten += 1
        print("band %d/%d (%g to %g deg) done, %d tiles so far" % (
            b + 1, nband, blat, blat + BAND, nwritten), flush=True)
    # z0 and z1 from the coarse grid
    for z, span in enumerate(SPANS):
        if span <= BAND:
            continue
        k = span * GLOBAL_PER_DEG // PX
        S = span * GLOBAL_PER_DEG
        for tr in range(int(np.ceil(180.0 / span))):
            for tc in range(int(np.ceil(360.0 / span))):
                f = gsum[tr * S:(tr + 1) * S, tc * S:(tc + 1) * S]
                v = gcnt[tr * S:(tr + 1) * S, tc * S:(tc + 1) * S]
                if f.shape != (S, S):                          # past the pole or the antimeridian: no data
                    pf = np.zeros((S, S)); pv = np.zeros((S, S))
                    pf[:f.shape[0], :f.shape[1]] = f; pv[:v.shape[0], :v.shape[1]] = v
                    f, v = pf, pv
                if k > 1:
                    f = f.reshape(PX, k, PX, k).sum(axis=(1, 3))
                    v = v.reshape(PX, k, PX, k).sum(axis=(1, 3))
                png = tile_png(f, v)
                if png is not None:
                    put(z, int(round(lat0 + tr * span)), int(round(lon0 + tc * span)), png)
                    nwritten += 1
    levels = []
    for z, span in enumerate(SPANS):
        nrow = int(np.ceil(180.0 / span))
        ncol = int(np.ceil(360.0 / span))
        levels.append({"z": z, "span_deg": span, "rows": nrow, "cols": ncol, "count": len(have[z]),
                       "bits": bitmap_b64(have[z], nrow, ncol)})
    mf = {"format": 1, "offset": OFFSET, "px": PX, "lat0": lat0, "lon0": lon0, "levels": levels,
          "attribution": ATTRIBUTION,
          "layout": "z<z>/b_<lat>_<lon>.png, SW corner; bits: row (from lat0) * cols + col, LSB first"}
    with open(os.path.join(tmp, "manifest.json"), "w") as fh:
        json.dump(mf, fh, separators=(",", ":"))
    shutil.rmtree(out, ignore_errors=True)
    os.replace(tmp, out)
    size = sum(os.path.getsize(os.path.join(dp, f)) for dp, _, fs in os.walk(out) for f in fs)
    print("wrote %d tiles, %.0f MB to %s" % (nwritten, size / 1e6, out))


def has_tile(mf, z, la, lo):
    import base64
    lv = mf["levels"][z]
    r = int(round((la - mf["lat0"]) / lv["span_deg"]))
    c = int(round((lo - mf["lon0"]) / lv["span_deg"]))
    bits = np.unpackbits(np.frombuffer(base64.b64decode(lv["bits"]), np.uint8), bitorder="little")
    return bool(bits[r * lv["cols"] + c])


def decode_png_value(path):
    """read back one tile (selftest): zlib inflate, undo each row's filter"""
    data = open(path, "rb").read()
    pos, idat, w, h = 8, b"", 0, 0
    while pos < len(data):
        n = struct.unpack(">I", data[pos:pos + 4])[0]
        tag = data[pos + 4:pos + 8]
        body = data[pos + 8:pos + 8 + n]
        if tag == b"IHDR":
            w, h = struct.unpack(">II", body[:8])
        elif tag == b"IDAT":
            idat += body
        pos += 12 + n
    raw = np.frombuffer(zlib.decompress(idat), np.uint8).reshape(h, 1 + w * 3)
    out = np.zeros((h, w * 3), np.int32)
    for r in range(h):
        ft, row = raw[r, 0], raw[r, 1:].astype(np.int32)
        up = out[r - 1] if r else np.zeros(w * 3, np.int32)
        cur = np.zeros(w * 3, np.int32)
        for i in range(w * 3):
            a = cur[i - 3] if i >= 3 else 0
            b = up[i]
            c = up[i - 3] if i >= 3 else 0
            if ft == 0:
                pr = 0
            elif ft == 1:
                pr = a
            elif ft == 2:
                pr = b
            elif ft == 3:
                pr = (a + b) // 2
            else:
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                pr = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
            cur[i] = (row[i] + pr) & 255
        out[r] = cur
    rgb = out.reshape(h, w, 3)
    return rgb[..., 0] * 256 + rgb[..., 1] - OFFSET, rgb[..., 2]


def selftest():
    print("gebco tiles self test...")
    rng = np.random.default_rng(1)
    rough = np.cumsum(rng.integers(-40, 41, (PX, PX)), axis=1) - 3000.0
    ok = rng.random((PX, PX)) > 0.05
    open("/tmp/gebco_rt.png", "wb").write(png_rgb(encode(rough, ok)))
    v, b = decode_png_value("/tmp/gebco_rt.png")
    assert (b.astype(bool) == ok).all() and (v[ok] == np.rint(rough)[ok]).all(), "png round trip"
    os.remove("/tmp/gebco_rt.png")
    # a fake 64 x 360 degree band source at 1/8 resolution scaled up: sloping seabed
    global SRC_PER_DEG
    keep = SRC_PER_DEG
    SRC_PER_DEG = 240

    def read_band(r0, r1):
        rows = np.arange(r0, r1)
        lat = -90 + (rows + 0.5) / SRC_PER_DEG
        lon = -180 + (np.arange(360 * SRC_PER_DEG) + 0.5) / SRC_PER_DEG
        e = (-4000 + 50 * lat[:, None] + 0 * lon[None, :])
        e[:, (lon > 10) & (lon < 20)] = 300               # a land strip
        return e.astype(np.int16)
    out = "/tmp/gebco_selftest"
    # only a few bands to keep it quick: pretend the globe is 40 degrees tall
    build(read_band, 40 * SRC_PER_DEG, out)
    mf = json.load(open(os.path.join(out, "manifest.json")))
    assert not has_tile(mf, 5, -90, 10) and not has_tile(mf, 5, -90, 11), "land tile written"
    assert has_tile(mf, 5, -60, -30) and has_tile(mf, 0, -90, -180)
    v, ok = decode_png_value(os.path.join(out, "z5", "b_-60_-30.png"))
    # top row is the north edge: lat just under -59
    want = -4000 + 50 * (-59 - 0.5 / 240)
    assert abs(v[0, 0] - round(want)) <= 1 and ok.all(), (v[0, 0], want)
    v0, _ = decode_png_value(os.path.join(out, "z0", "b_-90_-180.png"))
    assert abs(v0[-1, 0] - (-4000 + 50 * (-90 + 32.0 / 240 / 2 * 1))) < 60, v0[-1, 0]
    SRC_PER_DEG = keep
    shutil.rmtree(out, ignore_errors=True)
    print("gebco tiles self test PASSED")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--src")
    ap.add_argument("--out")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()
    if a.selftest:
        selftest()
        return
    if not (a.src and a.out):
        ap.print_help()
        sys.exit(1)
    import netCDF4
    ds = netCDF4.Dataset(a.src)
    var = ds.variables["elevation"]
    var.set_auto_mask(False)
    var.set_auto_scale(False)
    lat = ds.variables["lat"][:]
    if lat[0] > lat[-1]:
        raise SystemExit("latitudes run north to south; expected south to north")
    if var.shape != (180 * SRC_PER_DEG, 360 * SRC_PER_DEG):
        raise SystemExit("unexpected grid %s" % (var.shape,))
    print("GEBCO grid %d x %d" % var.shape)
    build(lambda r0, r1: var[r0:r1, :], var.shape[0], a.out)


if __name__ == "__main__":
    main()
