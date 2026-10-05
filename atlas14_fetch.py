#!/usr/bin/env python3
"""
atlas14_fetch.py
=================
Builds/updates two flat, human-readable CSV files from a watershed polygon
GeoJSON-like file and NOAA Atlas 14 (PFDS) point precipitation-frequency data:

  1. watersheds_reference.csv
       One row per watershed polygon: id, name, centroid lat/lon.
       This is the "where" table -- rebuild it whenever your polygon file
       changes (new dam added, boundary redrawn, etc).

  2. atlas14_precip_frequency.csv
       One row per (watershed, duration, ARI): the Atlas 14 depth in inches.
       This is the "what" table -- long/tidy format so it's trivial to:
         - add a new duration (e.g. 48-hr, 72-hr, 6-hr) later
         - add a new ARI (recurrence interval)
         - add/replace a single watershed's numbers without touching the rest
       Re-running this script only overwrites rows for the watersheds /
       durations / ARIs you actually re-fetch -- everything else is left as-is.

Requires: requests (pip install requests --break-system-packages)
Optional: shapely (pip install shapely --break-system-packages) for a more
robust centroid on complex/multi-part polygons. A pure-Python fallback
(shoelace-formula area centroid) is used automatically if shapely isn't
installed, so this script runs with zero extra dependencies too.

Usage
-----
    python atlas14_fetch.py path/to/watersheds.json

Re-run any time. It's safe to run repeatedly; it upserts rather than
duplicating rows.
"""

import csv
import json
import re
import sys
import time
from datetime import date, datetime, timezone
from pathlib import Path

import requests

# ---------------------------------------------------------------------------
# Configuration -- edit these to change what gets pulled from NOAA
# ---------------------------------------------------------------------------

# Durations to keep from the Atlas 14 response, as they appear in the NOAA
# table ("5-min", "60-min", "24-hr", "48-hr", "72-hr", ...). NOAA returns ALL
# durations in a single response per point, so this just filters which rows
# we keep. Add "48-hr" / "72-hr" here later -- no code changes needed.
DURATIONS_TO_KEEP = ["24-hr"]

# Average recurrence intervals (years) to keep, from NOAA's fixed set:
# 1, 2, 5, 10, 25, 50, 100, 200, 500, 1000
ARIS_TO_KEEP = [1, 2, 5, 10, 25, 50, 100, 200, 500]

OUTPUT_DIR = Path(".")
WATERSHEDS_CSV = OUTPUT_DIR / "watersheds_reference.csv"
PRECIP_CSV = OUTPUT_DIR / "atlas14_precip_frequency.csv"

NOAA_MEAN_URL = "https://hdsc.nws.noaa.gov/cgi-bin/new/fe_text_mean.csv"
REQUEST_DELAY_SEC = 1.0  # be polite to NOAA's server between requests


# ---------------------------------------------------------------------------
# Geometry: pull every polygon (installation/shapefile/feature) out of the
# nested structure and compute an area-weighted centroid for each.
# ---------------------------------------------------------------------------

def iter_features(data):
    """Yield (dam_id, name, polygon_geometry) for every feature in the file,
    regardless of how many installations/shapefiles it contains."""
    for installation, shapefiles in data.items():
        for shapefile_name, features in shapefiles.items():
            for feat in features:
                props = feat.get("properties", {})
                dam_id = props.get("dam_id") or props.get("id") or feat.get("name")
                name = props.get("name") or feat.get("name")
                yield dam_id, name, feat["polygon"]


def _ring_centroid_area(ring):
    """Shoelace-formula signed area and centroid for a single linear ring
    of (lon, lat) pairs. Returns (area, cx, cy)."""
    area = 0.0
    cx = 0.0
    cy = 0.0
    n = len(ring)
    for i in range(n - 1):  # last point duplicates first in GeoJSON rings
        x0, y0 = ring[i]
        x1, y1 = ring[i + 1]
        cross = x0 * y1 - x1 * y0
        area += cross
        cx += (x0 + x1) * cross
        cy += (y0 + y1) * cross
    area *= 0.5
    if area == 0:
        # degenerate ring -- fall back to simple vertex average
        xs = [p[0] for p in ring]
        ys = [p[1] for p in ring]
        return 0.0, sum(xs) / len(xs), sum(ys) / len(ys)
    cx /= (6 * area)
    cy /= (6 * area)
    return area, cx, cy


def polygon_centroid(geometry):
    """Area-weighted centroid of a GeoJSON Polygon or MultiPolygon.
    Uses shapely if available (handles edge cases perfectly); otherwise
    falls back to a pure-Python shoelace-formula implementation using each
    polygon's exterior ring (holes are not subtracted in the fallback, which
    is fine for picking a representative point -- Atlas 14's grid is far
    coarser than that distinction matters for)."""
    try:
        from shapely.geometry import shape
        geom = shape(geometry)
        c = geom.centroid
        return c.y, c.x  # lat, lon
    except ImportError:
        pass

    gtype = geometry["type"]
    if gtype == "Polygon":
        polys = [geometry["coordinates"]]
    elif gtype == "MultiPolygon":
        polys = geometry["coordinates"]
    else:
        raise ValueError(f"Unsupported geometry type: {gtype}")

    total_area = 0.0
    weighted_x = 0.0
    weighted_y = 0.0
    for poly in polys:
        exterior = poly[0]
        area, cx, cy = _ring_centroid_area(exterior)
        total_area += area
        weighted_x += cx * area
        weighted_y += cy * area

    if total_area == 0:
        raise ValueError("Could not compute centroid (zero area)")

    lon = weighted_x / total_area
    lat = weighted_y / total_area
    return lat, lon


# ---------------------------------------------------------------------------
# NOAA Atlas 14 (PFDS) point query
# ---------------------------------------------------------------------------

def fetch_atlas14_point(lat, lon):
    """Query NOAA's Precipitation Frequency Data Server for one point and
    return {duration_label: {ari_years: depth_inches}}.
    Raises RuntimeError with NOAA's own message if the point falls outside
    all Atlas 14 project areas (rare edge cases, e.g. parts of the Pacific
    Northwest / interior West not yet covered)."""
    params = {
        "lat": f"{lat:.4f}",
        "lon": f"{lon:.4f}",
        "data": "depth",
        "units": "english",
        "series": "pds",
    }
    resp = requests.get(NOAA_MEAN_URL, params=params, timeout=30)
    resp.raise_for_status()
    text = resp.text

    if "ErrorMsg" in text:
        msg = re.search(r"ErrorMsg\s*=\s*'([^']+)'", text)
        raise RuntimeError(msg.group(1) if msg else "NOAA returned an error")

    lines = text.splitlines()
    # find the header row: "by duration for ARI (years):, 1,2,5,10,..."
    header_idx = next(
        i for i, l in enumerate(lines) if l.strip().startswith("by duration for ARI")
    )
    header_cols = [c.strip() for c in lines[header_idx].split(",")][1:]
    ari_columns = [int(float(c)) for c in header_cols if c]

    result = {}
    for line in lines[header_idx + 1:]:
        line = line.strip()
        if not line or ":" not in line:
            continue
        label, rest = line.split(":", 1)
        label = label.strip()
        values = [v.strip() for v in rest.split(",") if v.strip()]
        if len(values) != len(ari_columns):
            continue  # not a data row (e.g. trailing metadata)
        try:
            depths = [float(v) for v in values]
        except ValueError:
            continue
        result[label] = dict(zip(ari_columns, depths))

    return result


# ---------------------------------------------------------------------------
# CSV read/write helpers (upsert semantics)
# ---------------------------------------------------------------------------

def load_csv_rows(path, key_fields):
    """Load existing CSV into {key_tuple: row_dict}. Returns {} if missing."""
    if not path.exists():
        return {}
    with open(path, newline="") as f:
        reader = csv.DictReader(f)
        return {tuple(row[k] for k in key_fields): row for row in reader}


def write_csv_rows(path, fieldnames, rows_by_key):
    rows = sorted(rows_by_key.values(), key=lambda r: tuple(r[k] for k in fieldnames))
    with open(path, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main(geojson_path):
    with open(geojson_path) as f:
        data = json.load(f)

    today = date.today().isoformat()
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")

    # --- watersheds_reference.csv -----------------------------------------
    ws_key_fields = ["dam_id"]
    ws_rows = load_csv_rows(WATERSHEDS_CSV, ws_key_fields)

    watersheds = []
    for dam_id, name, geometry in iter_features(data):
        lat, lon = polygon_centroid(geometry)
        watersheds.append((dam_id, name, lat, lon))
        ws_rows[(dam_id,)] = {
            "dam_id": dam_id,
            "name": name,
            "centroid_lat": f"{lat:.6f}",
            "centroid_lon": f"{lon:.6f}",
            "last_updated": today,
        }

    write_csv_rows(
        WATERSHEDS_CSV,
        ["dam_id", "name", "centroid_lat", "centroid_lon", "last_updated"],
        ws_rows,
    )
    print(f"Wrote {len(watersheds)} watersheds to {WATERSHEDS_CSV}")

    # --- atlas14_precip_frequency.csv --------------------------------------
    pf_key_fields = ["dam_id", "duration_hr", "ari_years"]
    pf_rows = load_csv_rows(PRECIP_CSV, pf_key_fields)

    for dam_id, name, lat, lon in watersheds:
        print(f"Fetching Atlas 14 data for {name} ({dam_id}) @ {lat:.4f},{lon:.4f} ...")
        try:
            table = fetch_atlas14_point(lat, lon)
        except RuntimeError as e:
            print(f"  SKIPPED: {e}")
            time.sleep(REQUEST_DELAY_SEC)
            continue

        for duration_label in DURATIONS_TO_KEEP:
            if duration_label not in table:
                print(f"  duration '{duration_label}' not found in NOAA response, skipping")
                continue
            duration_hr = duration_label.replace("-hr", "")
            for ari in ARIS_TO_KEEP:
                if ari not in table[duration_label]:
                    continue
                depth_in = table[duration_label][ari]
                key = (dam_id, duration_hr, str(ari))
                pf_rows[key] = {
                    "dam_id": dam_id,
                    "name": name,
                    "duration_hr": duration_hr,
                    "ari_years": str(ari),
                    "precip_in": f"{depth_in:.2f}",
                    "series": "pds",
                    "source": "NOAA Atlas 14 PFDS (mean/expected estimate)",
                    "retrieved_utc": now,
                }

        time.sleep(REQUEST_DELAY_SEC)

    write_csv_rows(
        PRECIP_CSV,
        ["dam_id", "name", "duration_hr", "ari_years", "precip_in",
         "series", "source", "retrieved_utc"],
        pf_rows,
    )
    print(f"Wrote {len(pf_rows)} precip-frequency rows to {PRECIP_CSV}")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print("Usage: python atlas14_fetch.py path/to/watersheds.json")
        sys.exit(1)
    main(sys.argv[1])
