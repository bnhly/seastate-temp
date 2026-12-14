#!/bin/bash
# tide-harmonics.sh - tidal stream predictions for the site (14 Dec 26).
# Makes the spring tidal stream map layer from the currents tiles, then
# reads the tide fit kept from the currents build (cur_checkpoint.zip, or
# the tide_accum.npz inside it) and writes webdata/data/curh, which the
# page uses to predict the tidal stream for any date. Nothing else changes;
# a later rebuild.sh carries the folder across.
#
#   rm -f tide-harmonics.sh
#   wget -q raw.githubusercontent.com/bnhly/seastate-temp/kit/tide-harmonics.sh
#   bash tide-harmonics.sh
#
# It looks for cur_checkpoint.zip or tide_accum.npz anywhere under /root.

set -u
BASE=${TM_TH_BASE:-/root/seastate}
WEB=$BASE/webdata
CK=$BASE/cur_ck
RAW=https://raw.githubusercontent.com/bnhly/seastate-temp/kit
if [ "$(id -u)" != 0 ]; then echo "run this as root"; exit 1; fi
if [ ! -d "$WEB/data" ]; then echo "WRONG SERVER: no $WEB/data here."; exit 1; fi
PY=$BASE/venv/bin/python
[ -x "$PY" ] || PY=python3
mkdir -p "$CK"

free_gb=$(df -BG --output=avail "$BASE" | tail -1 | tr -dc 0-9)
[ "${free_gb:-0}" -ge 2 ] || { echo "Only ${free_gb} GB free; this needs about 1. Tell Claude."; exit 1; }

cd "$CK" || exit 1
for f in build_currents_cmems.py build_tide_harmonics.py; do
  curl -fsS -o "$f" "$RAW/$f" || { echo "FAILED to fetch $f"; exit 1; }
done
"$PY" build_tide_harmonics.py --selftest > selftest.log 2>&1 || { tail -5 selftest.log; echo "SELF TEST FAILED, nothing changed. Tell Claude."; exit 1; }
echo "self test passed"

# 1. the map layer: spring tidal stream, from the currents tiles already here
if [ -f "$WEB/data/cur/manifest.json" ]; then
  "$PY" build_tide_harmonics.py --tmax-from "$WEB/data/cur" --out "$WEB/data/curh" || { echo "FAILED making the map layer. Tell Claude."; exit 1; }
else
  echo "no currents tiles in webdata/data/cur: map layer skipped"
fi

# 2. the predictions: the tide fit kept from the currents build
NPZ=$(find /root -maxdepth 4 -name tide_accum.npz -size +10M 2>/dev/null | head -1)
if [ -z "$NPZ" ]; then
  ZIP=$(find /root -maxdepth 4 -name 'cur_checkpoint*.zip' 2>/dev/null | head -1)
  if [ -z "$ZIP" ]; then
    echo "downloading cur_checkpoint.zip from the GitHub release (about 1.1 GB)..."
    ZIP=$CK/cur_checkpoint.zip
    curl -fsSL -o "$ZIP.part" "https://github.com/bnhly/seastate-temp/releases/download/tidefit/cur_checkpoint.zip" \
      && mv "$ZIP.part" "$ZIP" \
      || { rm -f "$ZIP.part"; echo "MAP LAYER DONE. PREDICTIONS NOT DONE: could not download the tide fit. Tell Claude."; exit 1; }
    echo "$(sha256sum "$ZIP" | cut -c1-20) checksum start (expect 9d12493c5fa59d4daf6d)"
  fi
  echo "unpacking tide_accum.npz from $ZIP ..."
  "$PY" -c "import zipfile,sys; z=zipfile.ZipFile(sys.argv[1]); n=[x for x in z.namelist() if x.endswith('tide_accum.npz')]; assert n, 'no tide_accum.npz in the zip'; open(sys.argv[2],'wb').write(z.read(n[0]))" \
    "$ZIP" "$CK/tide_accum.npz" || { echo "FAILED to unpack"; exit 1; }
  NPZ=$CK/tide_accum.npz
  rm -f "$CK/cur_checkpoint.zip"
fi
echo "fit: $NPZ ($(du -h "$NPZ" | cut -f1))"
avail_mb=$(awk '/MemAvailable/ {print int($2/1024)}' /proc/meminfo)
echo "memory available: ${avail_mb} MB (needs about 3000)"
"$PY" build_tide_harmonics.py --ck "$NPZ" --out "$WEB/data/curh" || { echo "FAILED, the site is unchanged. Tell Claude."; exit 1; }
n=$(ls "$WEB/data/curh" | grep -c '\.bin$')
echo "DONE: map layer and $((n - 1)) prediction tiles in webdata/data/curh, $(du -sh "$WEB/data/curh" | cut -f1). Reload the site."
