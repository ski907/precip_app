from flask import Flask, jsonify, render_template, request
import requests
from shapely.geometry import shape, mapping, Polygon, MultiPolygon
import zipfile
import os
import sys
import logging
import json
import csv
import gzip
import time
import socket
import threading
import webbrowser
import xml.etree.ElementTree as ET
from collections import defaultdict
from datetime import datetime, timezone

# When PyInstaller-frozen (--onefile), bundled read-only assets (templates/, static/)
# live under sys._MEIPASS, a temp dir extracted fresh each run. Writable/data files
# (downloaded forecast KML, caches, the Atlas14 CSV) must NOT go there - they belong
# next to the exe so they persist across runs and stay local to the machine.
FROZEN = getattr(sys, 'frozen', False)
RESOURCE_DIR = sys._MEIPASS if FROZEN else os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.dirname(sys.executable) if FROZEN else os.path.dirname(os.path.abspath(__file__))

app = Flask(__name__,
            template_folder=os.path.join(RESOURCE_DIR, 'templates'),
            static_folder=os.path.join(RESOURCE_DIR, 'static'))
app.config['MAX_CONTENT_LENGTH'] = 50 * 1024 * 1024  # 50MB upload limit

LOG_LEVEL = getattr(logging, os.environ.get('LOG_LEVEL', 'INFO').upper(), logging.INFO)
logging.basicConfig(level=LOG_LEVEL)

# How long to reuse a downloaded/parsed forecast before re-fetching from NOAA.
FORECAST_CACHE_SECONDS = int(os.environ.get('FORECAST_CACHE_SECONDS', 1800))

def data_path(name):
    """Resolve a writable/data filename against DATA_DIR (next to the exe when frozen)
    rather than trusting the process's current working directory."""
    return os.path.join(DATA_DIR, name)

GAGES_FILE = data_path('gages.txt')
GAGE_INFO_CACHE_FILE = data_path('gage_info_cache.json')
USGS_SITE_URL = 'https://waterservices.usgs.gov/nwis/site/'
USGS_IV_URL = 'https://waterservices.usgs.gov/nwis/iv/'

# NOAA Atlas 14 precipitation-frequency thresholds, per watershed (by dam_id).
ATLAS14_FILE = data_path('atlas14_precip_frequency.csv')
ATLAS14_DURATION_HR = 24  # matches the 24-hr QPF forecast periods
WARNING_ARI_YEARS = int(os.environ.get('WARNING_ARI_YEARS', 50))

# An event is "notable" for the daily summary once it meets/exceeds this ARI.
NOTABLE_ARI_YEARS = int(os.environ.get('NOTABLE_ARI_YEARS', 1))

def load_atlas14_data():
    """Loads the full depth-duration-frequency table, plus a 24-hr-only view used for
    severity classification against the (24-hr) QPF forecast.

    Returns (thresholds_24hr, full):
      thresholds_24hr: dam_id -> ascending [(ari_years, precip_in)] for the 24-hr duration.
      full: dam_id -> {'name': str, 'durations': {duration_hr: [(ari_years, precip_in), ...]}}
            covering every duration present in the CSV (currently just 24-hr; 48/72-hr will
            show up automatically here once added to the data).
    """
    if not os.path.exists(ATLAS14_FILE):
        logging.warning(f"{ATLAS14_FILE} not found; severity comparison disabled")
        return {}, {}

    by_dam = defaultdict(lambda: {'name': None, 'durations': defaultdict(list)})
    with open(ATLAS14_FILE, newline='') as f:
        for row in csv.DictReader(f):
            entry = by_dam[row['dam_id']]
            entry['name'] = row['name']
            entry['durations'][int(row['duration_hr'])].append((int(row['ari_years']), float(row['precip_in'])))

    thresholds_24hr = {}
    full = {}
    for dam_id, data in by_dam.items():
        durations = {duration_hr: sorted(rows) for duration_hr, rows in data['durations'].items()}
        full[dam_id] = {'name': data['name'], 'durations': durations}
        if ATLAS14_DURATION_HR in durations:
            thresholds_24hr[dam_id] = durations[ATLAS14_DURATION_HR]

    return thresholds_24hr, full

_atlas14_thresholds, _atlas14_full = load_atlas14_data()

def classify_severity(qpf, dam_id):
    """Compare a 24-hr QPF value (in) against a watershed's Atlas 14 recurrence-interval
    thresholds. Always returns a comparison result (even well below the 1-yr event, as a
    percentage of the 1-yr threshold) so callers can distinguish "checked, negligible" from
    "no threshold data for this dam_id" (the latter returns None)."""
    thresholds = _atlas14_thresholds.get(dam_id)
    if not thresholds or qpf is None:
        return None

    one_yr_threshold = thresholds[0][1]  # thresholds sorted ascending by ari_years; first is 1-yr

    matched_ari, matched_precip = None, None
    for ari_years, precip_in in thresholds:
        if qpf >= precip_in:
            matched_ari, matched_precip = ari_years, precip_in
        else:
            break

    return {
        'ari_years': matched_ari,
        'threshold_in': matched_precip,
        'exceeds_max': matched_ari is not None and matched_ari == thresholds[-1][0],
        'warning': matched_ari is not None and matched_ari >= WARNING_ARI_YEARS,
        'one_yr_threshold_in': one_yr_threshold,
        'pct_of_1yr': round((qpf / one_yr_threshold) * 100, 1) if one_yr_threshold else None,
    }

def _load_gage_info_cache():
    if os.path.exists(GAGE_INFO_CACHE_FILE):
        try:
            with open(GAGE_INFO_CACHE_FILE, 'r') as f:
                return json.load(f)
        except (json.JSONDecodeError, OSError) as e:
            logging.error(f"Error reading {GAGE_INFO_CACHE_FILE}: {e}")
    return {}

_gage_info_cache = _load_gage_info_cache()  # site_no -> {site_no, name, lat, lon}

def _save_gage_info_cache():
    with open(GAGE_INFO_CACHE_FILE, 'w') as f:
        json.dump(_gage_info_cache, f, indent=2)

GAGE_PARAMETERS = {
    '00060': 'Discharge (ft3/s)',
    '00065': 'Gage height (ft)',
}

forecast_urls = {
    "Day1": "https://www.wpc.ncep.noaa.gov/kml/qpf/QPF24hr_Day1_latest.kmz",
    "Day2": "https://www.wpc.ncep.noaa.gov/kml/qpf/QPF24hr_Day2_latest.kmz",
    "Day3": "https://www.wpc.ncep.noaa.gov/kml/qpf/QPF24hr_Day3_latest.kmz"
}

_forecast_downloaded_at = {}  # day -> timestamp of last successful download
_geojson_cache = {'data': None, 'fetched_at': 0}

def _forecast_kml_path(day):
    return data_path(f"forecast_{day}/doc.kml")

def ensure_forecast_kml(day):
    """Download/extract a day's KMZ only if it's missing or past the cache TTL. Network
    failures are logged and swallowed rather than raised - callers already fall back to
    an existing (stale) file, or treat the day as unavailable if there's no file at all,
    so one bad request to NOAA shouldn't hang or fail the whole page."""
    stale = (time.time() - _forecast_downloaded_at.get(day, 0)) > FORECAST_CACHE_SECONDS
    if not os.path.exists(_forecast_kml_path(day)) or stale:
        try:
            download_and_extract_kmz(forecast_urls[day], day)
            _forecast_downloaded_at[day] = time.time()
        except Exception as e:
            logging.error(f"Failed to download forecast for {day}: {e}")

def download_and_extract_kmz(url, day):
    logging.debug(f"Downloading KMZ file for {day}...")
    response = requests.get(url, timeout=30)
    response.raise_for_status()
    kmz_path = data_path(f"forecast_{day}.kmz")
    with open(kmz_path, "wb") as file:
        file.write(response.content)
    logging.debug(f"KMZ file for {day} downloaded. Extracting...")
    with zipfile.ZipFile(kmz_path, "r") as zip_ref:
        zip_ref.extractall(data_path(f"forecast_{day}"))
    os.remove(kmz_path)
    logging.debug(f"KMZ file for {day} extracted.")

def extract_qpf_value(description):
    """Extract QPF value from HTML table in description"""
    try:
        # Find the QPF row in the HTML table
        qpf_start = description.find('<td>QPF</td>')
        if qpf_start == -1:
            return 0.0

        # Find the next <td> with the value
        value_start = description.find('<td>', qpf_start + 12)  # 12 = len('<td>QPF</td>')
        value_end = description.find('</td>', value_start)

        # Extract and clean the value
        qpf_value = description[value_start + 4:value_end].strip()
        return float(qpf_value)
    except (ValueError, TypeError, AttributeError):
        return 0.0

def _local_tag(element):
    """Strip the XML namespace off an element's tag, e.g. '{...}Placemark' -> 'Placemark'."""
    return element.tag.rsplit('}', 1)[-1]

def _find_child(element, name):
    for child in element:
        if _local_tag(child) == name:
            return child
    return None

def _parse_kml_coordinates(text):
    points = []
    for tup in text.split():
        parts = tup.split(',')
        if len(parts) >= 2:
            points.append((float(parts[0]), float(parts[1])))
    return points

def _parse_kml_ring(boundary_element):
    ring = _find_child(boundary_element, 'LinearRing')
    coords_el = _find_child(ring, 'coordinates') if ring is not None else None
    if coords_el is None or not coords_el.text:
        return None
    return _parse_kml_coordinates(coords_el.text)

def _parse_kml_polygon(polygon_element):
    """One KML <Polygon> (outer ring + optional holes) -> a shapely Polygon, or None."""
    shell = None
    holes = []
    for child in polygon_element:
        name = _local_tag(child)
        if name == 'outerBoundaryIs':
            shell = _parse_kml_ring(child)
        elif name == 'innerBoundaryIs':
            hole = _parse_kml_ring(child)
            if hole:
                holes.append(hole)
    if not shell or len(shell) < 4:
        return None
    try:
        polygon = Polygon(shell, holes)
    except Exception:
        return None
    if polygon.is_empty:
        return None
    if not polygon.is_valid:
        polygon = polygon.buffer(0)
    return polygon if not polygon.is_empty else None

def _parse_kml_placemark_geometry(placemark_element):
    """A NOAA WPC QPF Placemark holds one contour band as a <MultiGeometry> of many
    <Polygon>s (sometimes a bare <Polygon>). Flattened into one Polygon/MultiPolygon,
    fixing up any Polygons that buffer(0) turned into a MultiPolygon along the way."""
    polygons = []
    for child in placemark_element:
        name = _local_tag(child)
        if name == 'Polygon':
            p = _parse_kml_polygon(child)
            if p is not None:
                polygons.append(p)
        elif name == 'MultiGeometry':
            for sub in child:
                if _local_tag(sub) == 'Polygon':
                    p = _parse_kml_polygon(sub)
                    if p is not None:
                        polygons.append(p)

    flat = []
    for p in polygons:
        if p.geom_type == 'Polygon':
            flat.append(p)
        elif p.geom_type == 'MultiPolygon':
            flat.extend(p.geoms)
    if not flat:
        return None
    return flat[0] if len(flat) == 1 else MultiPolygon(flat)

def parse_forecast_kml(kml_path):
    """Parse a NOAA WPC QPF KML file into [{'geometry': shapely geom, 'qpf': float}, ...],
    one entry per Placemark (contour band) - matches the one-QPF-value-per-band structure
    NOAA publishes, confirmed against a live download."""
    root = ET.parse(kml_path).getroot()
    features = []
    for element in root.iter():
        if _local_tag(element) != 'Placemark':
            continue
        description_el = _find_child(element, 'description')
        qpf = extract_qpf_value(description_el.text if description_el is not None and description_el.text else '')
        geometry = _parse_kml_placemark_geometry(element)
        if geometry is None or geometry.is_empty:
            continue
        features.append({'geometry': geometry, 'qpf': qpf})
    return features

def get_forecast_geojson(day):
    kml_file = _forecast_kml_path(day)
    if not os.path.exists(kml_file):
        logging.error(f"KML file not found at {kml_file}.")
        return None

    features = parse_forecast_kml(kml_file)

    def get_color(value):
        if value > 20:
            return '#FFC0CB'  # Pink
        elif value > 15:
            return '#FFFF00'  # Yellow
        elif value > 10:
            return '#DAA520'  # Goldenrod
        elif value > 7:
            return '#D2B48C'  # Light Brown
        elif value > 5:
            return '#FFA500'  # Orange
        elif value > 4:
            return '#FF0000'  # Red
        elif value > 3:
            return '#8B0000'  # Dark Red
        elif value > 2.5:
            return '#800000'  # Mahogany
        elif value > 2:
            return '#4B0082'  # Dark Purple
        elif value > 1.75:
            return '#800080'  # Purple
        elif value > 1.5:
            return '#E6E6FA'  # Lavender
        elif value > 1.25:
            return '#00FFFF'  # Cyan
        elif value > 1:
            return '#008080'  # Teal
        elif value > 0.75:
            return '#0000FF'  # Blue
        elif value > 0.5:
            return '#006400'  # Dark Green
        elif value > 0.25:
            return '#228B22'  # Forest Green
        elif value > 0.1:
            return '#00FF00'  # Green
        else:
            return '#00FF7F'  # Lime (or no color)

    geojson_features = []
    for feature in features:
        color = get_color(feature['qpf'])
        geojson_features.append({
            'type': 'Feature',
            'geometry': mapping(feature['geometry']),
            'properties': {
                'qpf': feature['qpf'],
                'style': {'color': color, 'weight': 0, 'opacity': 1},
            },
        })

    return {'type': 'FeatureCollection', 'features': geojson_features}

def calculate_max_qpf(features, polygon):
    """Max QPF among pre-parsed forecast features (see parse_forecast_kml) that intersect
    polygon. The old geopandas.clip()-based version only ever used the clipped result to
    read off a max value afterward - the clipped geometry itself was discarded - so an
    intersects() test is behaviorally equivalent and needs no spatial index at these
    feature counts (dozens of contour bands per day)."""
    try:
        if not polygon.is_valid:
            logging.debug("Fixing invalid polygon geometry")
            polygon = polygon.buffer(0)

        matches = [f['qpf'] for f in features if f['geometry'].intersects(polygon)]
        if not matches:
            logging.debug("No geometries intersect polygon - polygon may not intersect with data")
            return 0.0
        return max(matches)

    except Exception as e:
        logging.error(f"Error in calculate_max_qpf: {e}")
        return 0.0

def load_forecast_data():
    """Load already-extracted KML files; download from NWS if missing."""
    forecast_data = {}
    for day in ["Day1", "Day2", "Day3"]:
        kml_file = _forecast_kml_path(day)
        ensure_forecast_kml(day)
        if os.path.exists(kml_file):
            try:
                features = parse_forecast_kml(kml_file)
                forecast_data[day] = features
                logging.debug(f"Loaded {len(features)} valid geometries for {day}")
            except Exception as e:
                logging.error(f"Error loading KML file {kml_file}: {e}")
                forecast_data[day] = None
        else:
            logging.error(f"KML file still not found after download attempt: {kml_file}")
            forecast_data[day] = None
    return forecast_data

def process_watersheds(shapefiles_cache, forecast_data):
    """Process all watershed polygons against pre-loaded forecast data."""
    results = {}
    total_processed = 0
    errors = 0

    for installation_name, shapefiles in shapefiles_cache.items():
        installation_results = {}
        for shapefile_name, polygons in shapefiles.items():
            location_results = []
            for item in polygons:
                try:
                    polygon = shape(item['polygon'])

                    dam_id = item['properties'].get('dam_id')

                    qpf_values = {}
                    severity_values = {}
                    for day, features in forecast_data.items():
                        if features:
                            qpf = calculate_max_qpf(features, polygon)
                        else:
                            qpf = 0.0
                        qpf_values[f'avg_qpf_{day.lower()}'] = qpf
                        severity_values[f'severity_{day.lower()}'] = classify_severity(qpf, dam_id)

                    location_data = {
                        'polygon': mapping(polygon),
                        'name': item['properties'].get('name', 'Unknown'),
                        'dam_id': dam_id,
                        'installation': installation_name,
                        'shapefile': shapefile_name,
                        **qpf_values,
                        **severity_values,
                    }
                    location_results.append(location_data)
                    total_processed += 1

                except Exception as e:
                    logging.error(f"Error processing polygon in {installation_name}/{shapefile_name}: {e}")
                    errors += 1
                    continue

            installation_results[shapefile_name] = location_results
        results[installation_name] = installation_results

    logging.info(f"Processed {total_processed} polygons with {errors} errors")
    return results

def build_daily_summary(results):
    """Summarize an /analyze run: notable events (>= NOTABLE_ARI_YEARS) across all
    watersheds checked, or an explicit "checked, nothing notable" statement so a quiet
    day is visibly a successful check rather than an absence of output. Structured to
    double as the body of an emailed daily digest later (see summary['text'])."""
    total = 0
    no_data = 0
    notable = []
    closest_call = None  # highest pct_of_1yr among non-notable days, for context when nothing is notable

    for installation_name, shapefiles in results.items():
        for shapefile_name, locations in shapefiles.items():
            for location in locations:
                total += 1
                severities = [location.get('severity_day1'), location.get('severity_day2'), location.get('severity_day3')]
                checked = [s for s in severities if s is not None]
                if not checked:
                    no_data += 1
                    continue

                worst = None
                for day_num, s in enumerate(severities, start=1):
                    if s and s.get('ari_years') is not None:
                        if worst is None or s['ari_years'] > worst['ari_years']:
                            worst = s
                            worst_day = day_num

                if worst and worst['ari_years'] >= NOTABLE_ARI_YEARS:
                    notable.append({
                        'installation': installation_name.replace('_Watersheds', ''),
                        'name': location.get('name', 'Unknown'),
                        'day': worst_day,
                        'ari_years': worst['ari_years'],
                        'exceeds_max': worst['exceeds_max'],
                        'qpf_in': location.get(f'avg_qpf_day{worst_day}'),
                        'threshold_in': worst['threshold_in'],
                    })
                else:
                    for s in checked:
                        pct = s.get('pct_of_1yr')
                        if pct is not None and (closest_call is None or pct > closest_call['pct_of_1yr']):
                            closest_call = {
                                'installation': installation_name.replace('_Watersheds', ''),
                                'name': location.get('name', 'Unknown'),
                                'pct_of_1yr': pct,
                            }

    notable.sort(key=lambda e: e['ari_years'], reverse=True)
    checked_count = total - no_data

    if notable:
        headline = f"{len(notable)} notable event(s) found across {checked_count} watersheds checked."
    elif checked_count > 0:
        headline = f"Checked {checked_count} watersheds — no forecast precipitation met the {NOTABLE_ARI_YEARS}-yr recurrence interval."
    else:
        headline = "No watersheds with Atlas 14 threshold data were found in this run."

    summary = {
        'generated_at': datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC'),
        'total_watersheds': total,
        'checked_watersheds': checked_count,
        'no_data_watersheds': no_data,
        'notable_events': notable,
        'closest_call': closest_call,
        'headline': headline,
    }
    summary['text'] = format_summary_text(summary)
    return summary

def format_summary_text(summary):
    """Plain-text rendering of a summary dict, suitable as an email body."""
    lines = [f"Precipitation Forecast Daily Summary — {summary['generated_at']}", summary['headline']]

    if summary['notable_events']:
        lines.append('')
        lines.append('Notable events:')
        for e in summary['notable_events']:
            ari_label = ('≥' if e['exceeds_max'] else '') + f"{e['ari_years']}-yr"
            lines.append(
                f"  - {e['name']} ({e['installation']}): Day {e['day']} forecast "
                f"{e['qpf_in']:.2f} in vs {e['threshold_in']:.2f} in ({ari_label} threshold)"
            )
    elif summary['closest_call']:
        cc = summary['closest_call']
        lines.append(f"Closest to notable: {cc['name']} ({cc['installation']}) at {cc['pct_of_1yr']:.0f}% of the 1-yr threshold.")

    if summary['no_data_watersheds']:
        lines.append('')
        lines.append(f"Note: {summary['no_data_watersheds']} watershed(s) had no Atlas 14 threshold data and were not evaluated.")

    return '\n'.join(lines)

def read_gage_site_numbers():
    """Read site numbers from gages.txt, ignoring blank lines and comments."""
    site_numbers = []
    if not os.path.exists(GAGES_FILE):
        return site_numbers
    with open(GAGES_FILE, 'r') as f:
        for line in f:
            line = line.split('#', 1)[0].strip()
            if line:
                site_numbers.append(line)
    return site_numbers

def get_gage_info(site_no, force_refresh=False):
    """Look up a gage's name/lat/lon from USGS, cached to disk in GAGE_INFO_CACHE_FILE."""
    if not force_refresh and site_no in _gage_info_cache:
        return _gage_info_cache[site_no]

    params = {'sites': site_no, 'format': 'rdb', 'siteOutput': 'expanded'}
    response = requests.get(USGS_SITE_URL, params=params, timeout=10)
    response.raise_for_status()

    lines = [l for l in response.text.splitlines() if l and not l.startswith('#')]
    if len(lines) < 3:
        raise ValueError(f'No site data returned for {site_no}')

    header = lines[0].split('\t')
    values = lines[2].split('\t')
    row = dict(zip(header, values))

    info = {
        'site_no': site_no,
        'name': row.get('station_nm', site_no),
        'lat': float(row['dec_lat_va']),
        'lon': float(row['dec_long_va']),
    }
    _gage_info_cache[site_no] = info
    _save_gage_info_cache()
    return info

def get_gage_week_data(site_no):
    """Fetch the past 7 days of instantaneous values for a gage."""
    params = {
        'sites': site_no,
        'period': 'P7D',
        'format': 'json',
        'parameterCd': ','.join(GAGE_PARAMETERS.keys()),
    }
    response = requests.get(USGS_IV_URL, params=params, timeout=10)
    response.raise_for_status()
    data = response.json()

    series = []
    for ts in data.get('value', {}).get('timeSeries', []):
        variable = ts.get('variable', {})
        var_code = variable.get('variableCode', [{}])[0].get('value')
        values = ts.get('values', [{}])[0].get('value', [])
        if not values:
            continue
        series.append({
            'parameter_cd': var_code,
            'label': GAGE_PARAMETERS.get(var_code, variable.get('variableName', var_code)),
            'unit': variable.get('unit', {}).get('unitCode', ''),
            'values': [{'dateTime': v['dateTime'], 'value': v['value']} for v in values],
        })

    return series

@app.route('/')
def index():
    return render_template('index.html')

@app.route('/gages')
def gages():
    force_refresh = request.args.get('refresh', '').lower() in ('1', 'true', 'yes')
    site_numbers = read_gage_site_numbers()
    results = []
    for site_no in site_numbers:
        try:
            results.append(get_gage_info(site_no, force_refresh=force_refresh))
        except Exception as e:
            logging.error(f"Error looking up gage {site_no}: {e}")
    return jsonify(results)

@app.route('/gage_data/<site_no>')
def gage_data(site_no):
    try:
        info = get_gage_info(site_no)
        series = get_gage_week_data(site_no)
        return jsonify({**info, 'series': series})
    except Exception as e:
        logging.error(f"Error fetching gage data for {site_no}: {e}")
        return jsonify({'error': str(e)}), 502

@app.route('/atlas14/<dam_id>')
def atlas14_lookup(dam_id):
    data = _atlas14_full.get(dam_id)
    if not data:
        return jsonify({'error': f'No Atlas 14 data for {dam_id}'}), 404
    return jsonify({
        'dam_id': dam_id,
        'name': data['name'],
        'durations': {
            str(duration_hr): [{'ari_years': int(ari), 'precip_in': precip} for ari, precip in rows]
            for duration_hr, rows in data['durations'].items()
        },
    })

@app.route('/analyze', methods=['POST'])
def analyze():
    if 'aoi_file' not in request.files:
        return jsonify({'error': 'No aoi_file in request'}), 400

    uploaded_file = request.files['aoi_file']
    raw = uploaded_file.read()

    # Auto-detect gzip by magic bytes
    if raw[:2] == b'\x1f\x8b':
        try:
            raw = gzip.decompress(raw)
        except Exception as e:
            return jsonify({'error': f'Failed to decompress gzip file: {e}'}), 400

    try:
        shapefiles_cache = json.loads(raw.decode('utf-8'))
    except Exception as e:
        return jsonify({'error': f'Failed to parse JSON: {e}'}), 400

    forecast_data = load_forecast_data()
    results = process_watersheds(shapefiles_cache, forecast_data)
    summary = build_daily_summary(results)
    return jsonify({'results': results, 'summary': summary})

@app.route('/geojsonQPF')
def geojsonQPF():
    now = time.time()
    if _geojson_cache['data'] is not None and (now - _geojson_cache['fetched_at']) < FORECAST_CACHE_SECONDS:
        return jsonify(_geojson_cache['data'])

    all_forecast_data = {}
    for day in forecast_urls:
        ensure_forecast_kml(day)
        geojson = get_forecast_geojson(day)
        if geojson:
            all_forecast_data[day] = geojson

    _geojson_cache['data'] = all_forecast_data
    _geojson_cache['fetched_at'] = now
    return jsonify(all_forecast_data)

def _pick_local_port(preferred=5000):
    """preferred if it's free, otherwise let the OS hand out an ephemeral port."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(0.2)
        if probe.connect_ex(('127.0.0.1', preferred)) != 0:
            return preferred
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]

if __name__ == '__main__':
    host = '127.0.0.1'  # local-only: this app never serves data beyond the machine it runs on
    port = _pick_local_port()

    if FROZEN:
        # No console, no "open your browser to ..." message to read - just open it.
        threading.Timer(1.0, lambda: webbrowser.open(f'http://{host}:{port}/')).start()

    app.run(host=host, port=port, debug=os.environ.get('FLASK_DEBUG', '0') == '1')
