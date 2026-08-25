from flask import Flask, jsonify, render_template, request
import requests
import geopandas as gpd
from shapely.geometry import shape, mapping
import zipfile
import os
import logging
import json
import pandas as pd
import gzip
import time
from datetime import datetime, timezone

import warnings
# Suppress the GeoPandas warning
warnings.filterwarnings('ignore', 'GeoSeries.notna', UserWarning)

app = Flask(__name__)
app.config['MAX_CONTENT_LENGTH'] = 50 * 1024 * 1024  # 50MB upload limit

LOG_LEVEL = getattr(logging, os.environ.get('LOG_LEVEL', 'INFO').upper(), logging.INFO)
logging.basicConfig(level=LOG_LEVEL)

# How long to reuse a downloaded/parsed forecast before re-fetching from NOAA.
FORECAST_CACHE_SECONDS = int(os.environ.get('FORECAST_CACHE_SECONDS', 1800))

GAGES_FILE = 'gages.txt'
GAGE_INFO_CACHE_FILE = 'gage_info_cache.json'
USGS_SITE_URL = 'https://waterservices.usgs.gov/nwis/site/'
USGS_IV_URL = 'https://waterservices.usgs.gov/nwis/iv/'

# NOAA Atlas 14 precipitation-frequency thresholds, per watershed (by dam_id).
ATLAS14_FILE = 'atlas14_precip_frequency.csv'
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

    df = pd.read_csv(ATLAS14_FILE)

    thresholds_24hr = {}
    full = {}
    for dam_id, dam_group in df.groupby('dam_id'):
        durations = {}
        for duration_hr, dur_group in dam_group.groupby('duration_hr'):
            durations[int(duration_hr)] = sorted(zip(dur_group['ari_years'], dur_group['precip_in']))
        full[dam_id] = {'name': dam_group['name'].iloc[0], 'durations': durations}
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

def ensure_forecast_kml(day):
    """Download/extract a day's KMZ only if it's missing or past the cache TTL."""
    kml_file = f"forecast_{day}/doc.kml"
    stale = (time.time() - _forecast_downloaded_at.get(day, 0)) > FORECAST_CACHE_SECONDS
    if not os.path.exists(kml_file) or stale:
        download_and_extract_kmz(forecast_urls[day], day)
        _forecast_downloaded_at[day] = time.time()

def download_and_extract_kmz(url, day):
    logging.debug(f"Downloading KMZ file for {day}...")
    response = requests.get(url)
    kmz_path = f"forecast_{day}.kmz"
    with open(kmz_path, "wb") as file:
        file.write(response.content)
    logging.debug(f"KMZ file for {day} downloaded. Extracting...")
    with zipfile.ZipFile(kmz_path, "r") as zip_ref:
        zip_ref.extractall(f"forecast_{day}")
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

def get_forecast_geojson(day):
    kml_file = f"forecast_{day}/doc.kml"
    if not os.path.exists(kml_file):
        logging.error(f"KML file not found at {kml_file}.")
        return None

    gdf = gpd.read_file(kml_file, driver='KML')
    gdf = gdf.to_crs(epsg=4326)  # Ensure the CRS is WGS84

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

    gdf['qpf'] = gdf['Description'].apply(extract_qpf_value)
    gdf['color'] = gdf['qpf'].apply(get_color)

    geojson = json.loads(gdf.to_json())
    for feature, color in zip(geojson['features'], gdf['color']):
        feature['properties']['style'] = {'color': color, 'weight': 0, 'opacity': 1}

    return geojson

def calculate_average_qpf_from_gdf(gdf, polygon, cell_size=0.02):
    """Calculate maximum QPF using pre-loaded GeoDataFrame - assumes geometries are already valid"""
    try:
        # Fix polygon if invalid (this is the only geometry we need to check each time)
        if not polygon.is_valid:
            logging.debug("Fixing invalid polygon geometry")
            polygon = polygon.buffer(0)

        # Perform the clip operation
        clipped = gpd.clip(gdf, polygon)

        if clipped.empty:
            logging.debug("No geometries after clipping - polygon may not intersect with data")
            return 0.0

        # Return the maximum QPF value (handles overlapping layers)
        max_qpf = clipped['QPF'].max()
        return max_qpf if not pd.isna(max_qpf) else 0.0

    except Exception as e:
        logging.error(f"Error in calculate_average_qpf_from_gdf: {e}")
        return 0.0

def load_forecast_data():
    """Load already-extracted KML files; download from NWS if missing."""
    forecast_data = {}
    for day in ["Day1", "Day2", "Day3"]:
        kml_file = f"forecast_{day}/doc.kml"
        ensure_forecast_kml(day)
        if os.path.exists(kml_file):
            try:
                gdf = gpd.read_file(kml_file, driver='KML')
                gdf = gdf.to_crs(epsg=4326)
                gdf['QPF'] = gdf['Description'].apply(extract_qpf_value)

                # Fix invalid geometries once when loading
                invalid_mask = ~gdf.geometry.is_valid
                if invalid_mask.any():
                    logging.debug(f"Fixing {invalid_mask.sum()} invalid geometries in {day} forecast data")
                    gdf.loc[invalid_mask, 'geometry'] = gdf.loc[invalid_mask, 'geometry'].buffer(0)

                # Remove null and empty geometries
                gdf = gdf[gdf.geometry.notnull() & ~gdf.geometry.is_empty]

                forecast_data[day] = gdf
                logging.debug(f"Loaded {len(gdf)} valid geometries for {day}")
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
                    for day, gdf in forecast_data.items():
                        if gdf is not None and not gdf.empty:
                            qpf = calculate_average_qpf_from_gdf(gdf, polygon)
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

if __name__ == '__main__':
    app.run(debug=os.environ.get('FLASK_DEBUG', '0') == '1')
