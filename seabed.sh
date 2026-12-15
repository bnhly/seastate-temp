#!/bin/bash
# seabed.sh - seabed depth and water column for the site (15 Dec 26).
# Downloads the GEBCO 2024 grid (7.5 GB) and the World Ocean Atlas 2023
# monthly temperature and salinity (24 files, 0.6 GB each, one month at a
# time), builds webdata/data/bathy and webdata/data/woa, then deletes the
# downloads. Nothing else on the site changes. No logins needed. Safe to run
# again: finished steps are skipped, an interrupted download carries on.
#
#   rm -f seabed.sh
#   wget -q raw.githubusercontent.com/bnhly/seastate-temp/kit/seabed.sh
#   bash seabed.sh
#
# Takes an hour or two, mostly downloading. Run it inside screen or tmux if
# your connection might drop (screen -S seabed, then bash seabed.sh).

set -u
BASE=${TM_SB_BASE:-/root/seastate}
WEB=$BASE/webdata
WK=$BASE/seabed_work
RAW=https://raw.githubusercontent.com/bnhly/seastate-temp/kit
GEBCO_URL=https://dap.ceda.ac.uk/bodc/gebco/global/gebco_2024/ice_surface_elevation/netcdf/GEBCO_2024_CF.nc
GEBCO_BYTES=7466018396
WOA=https://www.ncei.noaa.gov/data/oceans/woa/WOA23/DATA
if [ "$(id -u)" != 0 ]; then echo "run this as root"; exit 1; fi
if [ ! -d "$WEB/data" ]; then echo "WRONG SERVER: no $WEB/data here."; exit 1; fi
PY=$BASE/venv/bin/python
[ -x "$PY" ] || PY=python3
mkdir -p "$WK"
cd "$WK" || exit 1

"$PY" -c "import numpy, netCDF4" 2>/dev/null || {
  echo "installing netCDF4 for python..."
  "$PY" -m pip install -q netCDF4 numpy || { echo "FAILED to install netCDF4. Tell Claude."; exit 1; }
}

for f in build_gebco.py build_woa.py; do
  curl -fsS -o "$f" "$RAW/$f" || { echo "FAILED to fetch $f"; exit 1; }
done
"$PY" build_woa.py --selftest > selftest_woa.log 2>&1 || { tail -5 selftest_woa.log; echo "WOA SELF TEST FAILED, nothing changed. Tell Claude."; exit 1; }
"$PY" build_gebco.py --selftest > selftest_gebco.log 2>&1 || { tail -5 selftest_gebco.log; echo "GEBCO SELF TEST FAILED, nothing changed. Tell Claude."; exit 1; }
echo "self tests passed"

free_gb() { df -BG --output=avail "$BASE" | tail -1 | tr -dc 0-9; }
avail_mb=$(awk '/MemAvailable/ {print int($2/1024)}' /proc/meminfo)
echo "memory available: ${avail_mb} MB (the water column step needs about 2500)"

# ---------------------------------------------------------------- 1. water column
if [ -f "$WEB/data/woa/manifest.json" ] && [ ! -f "$WK/redo_woa" ]; then
  echo "water column already built: skipped (touch $WK/redo_woa to rebuild)"
else
  [ "$(free_gb)" -ge 4 ] || { echo "Only $(free_gb) GB free; the water column step needs about 3. Tell Claude."; exit 1; }
  for m in 01 02 03 04 05 06 07 08 09 10 11 12; do
    [ -f "$WK/woa/m$m.npz" ] && continue
    for v in t s; do
      f="woa23_decav91C0_${v}${m}_04.nc"
      [ "$v" = t ] && dir=temperature || dir=salinity
      for try in 1 2 3 4 5; do
        curl -fsSL -C - -o "$f" "$WOA/$dir/netcdf/decav91C0/0.25/$f" && break
        echo "  download of $f stopped, trying again ($try)..."; sleep 10
      done
      [ -s "$f" ] || { echo "FAILED to download $f. Run the script again later; it carries on."; exit 1; }
    done
    "$PY" build_woa.py --stage "woa23_decav91C0_t${m}_04.nc" "woa23_decav91C0_s${m}_04.nc" "$m" --work "$WK/woa" \
      || { echo "FAILED reading month $m. Tell Claude."; exit 1; }
    rm -f woa23_decav91C0_t${m}_04.nc woa23_decav91C0_s${m}_04.nc
    echo "month $m done"
  done
  "$PY" build_woa.py --work "$WK/woa" --out "$WEB/data/woa" || { echo "FAILED building the water column, the site is unchanged. Tell Claude."; exit 1; }
  rm -rf "$WK/woa" "$WK/redo_woa"
  echo "water column built: $(du -sh "$WEB/data/woa" | cut -f1)"
fi

# ---------------------------------------------------------------- 2. seabed depth
if [ -f "$WEB/data/bathy/manifest.json" ] && [ ! -f "$WK/redo_bathy" ]; then
  echo "seabed tiles already built: skipped (touch $WK/redo_bathy to rebuild)"
else
  have=$(stat -c %s GEBCO_2024_CF.nc 2>/dev/null || echo 0)
  need_gb=$(( (GEBCO_BYTES - have) / 1000000000 + 7 ))
  [ "$(free_gb)" -ge "$need_gb" ] || { echo "Only $(free_gb) GB free; the seabed step needs about $need_gb. Tell Claude."; exit 1; }
  if [ "$have" != "$GEBCO_BYTES" ]; then
    echo "downloading GEBCO 2024 (7.5 GB, it carries on if stopped)..."
    for try in 1 2 3 4 5 6 7 8 9 10; do
      curl -fsSL -C - -o GEBCO_2024_CF.nc "$GEBCO_URL" && break
      echo "  download stopped at $(( $(stat -c %s GEBCO_2024_CF.nc 2>/dev/null || echo 0) / 1000000 )) MB, trying again ($try)..."
      sleep 15
    done
  fi
  [ "$(stat -c %s GEBCO_2024_CF.nc 2>/dev/null || echo 0)" = "$GEBCO_BYTES" ] \
    || { echo "GEBCO download incomplete. Run the script again; it carries on where it stopped."; exit 1; }
  echo "building the seabed tiles (about 30 minutes)..."
  "$PY" build_gebco.py --src GEBCO_2024_CF.nc --out "$WEB/data/bathy" > gebco_build.log 2>&1 \
    || { tail -5 gebco_build.log; echo "FAILED building the seabed tiles, the site is unchanged. Tell Claude."; exit 1; }
  tail -1 gebco_build.log
  rm -f GEBCO_2024_CF.nc "$WK/redo_bathy"
  echo "seabed tiles built: $(du -sh "$WEB/data/bathy" | cut -f1)"
fi

echo "DONE: seabed in webdata/data/bathy, water column in webdata/data/woa. $(free_gb) GB free. Reload the site."
