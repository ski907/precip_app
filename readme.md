# Watershed Evaluation and Instrumentation Reporting System (WEIRS)

WEIRS is a Flask app that maps the NOAA WPC 3-day precipitation forecast, compares it against NOAA
Atlas 14 thresholds for your watersheds, and shows nearby USGS stream gages.

## Run it

Requires Python 3.9+.

```bash
pip install -r requirements.txt
python app.py
```

Then open `http://127.0.0.1:5000`.

## Data files

Watershed data is site-specific and is not included in this repo. Put these files next to
`app.py`:

- `gages.txt` (included): USGS site numbers to show, one per line
- `atlas14_precip_frequency.csv`: Atlas 14 thresholds per watershed, built with
  `python atlas14_fetch.py path/to/watersheds.json`. If it's missing, severity comparison
  is turned off.
- AOI file: upload your watershed polygons in the app with "Load AOI File". See
  `preprocess_shapefiles.py` for how to build one.

## API Endpoints

- **`/`**: main web interface
- **`/geojsonQPF`**: latest 3-day QPF forecast as GeoJSON (color-coded)
- **`/analyze`** (POST, `aoi_file`): runs the uploaded AOI's watersheds against the current
  forecast and Atlas 14 thresholds
- **`/atlas14/<dam_id>`**: Atlas 14 depth-duration-frequency table for one watershed
- **`/gages`**: USGS gage metadata for the sites in `gages.txt`
- **`/gage_data/<site_no>`**: past 7 days of readings for one gage

## How it works

See [HOW_IT_WORKS.md](HOW_IT_WORKS.md) for the architecture, data formats and notes on
reusing parts of the code.
