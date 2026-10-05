# How WEIRS Works

This is a short guide for developers who want to reuse parts of WEIRS in another app.


## What it does

WEIRS checks whether forecast rainfall over a set of watersheds is unusually heavy for
those locations.

It also shows recent readings from nearby stream gages.


## Terms

- QPF (Quantitative Precipitation Forecast): the forecast rainfall total, in inches, for a
  24-hour period. WEIRS uses the forecast for the next 3 days.

- WPC: the NOAA Weather Prediction Center, which publishes the QPF as map files.

- Atlas 14: NOAA's reference for how much rain counts as rare at a given location. For
  example, "a 24-hour storm of 5.2 inches happens on average once every 25 years here."

- ARI (Average Recurrence Interval): the "once every N years" number, such as 1, 2, 5,
  10, 25, 50, 100, 200 or 500 years.

- AOI (Area of Interest) file: a file of watershed outlines that you supply. Each
  watershed has an ID called dam_id.

- USGS gages: stream monitoring stations that report flow and water level.


## How a check works, step by step

1. Get the forecast.
   The app downloads the WPC rainfall forecast for Day 1, 2 and 3. It keeps the files for
   30 minutes before downloading again. If NOAA is unreachable, it keeps using the last
   copy it has.

2. Read the forecast map.
   NOAA's file is a set of contour areas, each labeled with a rainfall amount. The app
   turns each area into a polygon with a rainfall value.

3. Load the watersheds.
   You upload an AOI file in the browser. The server uses it for that one request and does
   not save it.

4. Get the forecast rainfall for each watershed.
   For each watershed and each day, the app finds every forecast area that touches the
   watershed and takes the highest rainfall value. This is the maximum, not an average.
   (In the output the field is named avg_qpf_day1 and so on, but the value is a maximum.)

5. Compare it to Atlas 14.
   The app looks up that watershed's Atlas 14 values by dam_id. It reports the largest
   ARI the forecast meets or exceeds. For example, a 4.0 inch forecast against a 25-year
   value of 3.8 inches and a 50-year value of 4.3 inches gives "25-year."

6. Summarize.
   The app lists every watershed at or above the 1-year level. If there are none, it
   reports the watershed that came closest. The summary also comes as plain text, which
   could be used as an email.

7. Display.
   The browser shows the results on a map and in a table, and can export a PDF report.

Separately, the app reads a list of gage IDs from gages.txt. It then fetches each gage's
location and its last 7 days of readings from USGS.


## Where the code is

All of the server code is in app.py. Most functions don't depend on Flask, so they can
be copied into another project. The main ones:

- parse_forecast_kml: reads a NOAA forecast file into polygons with rainfall values
  (steps 1-2). It uses only the shapely library, not GDAL or geopandas.

- calculate_max_qpf: finds the highest forecast rainfall over one watershed (step 4).

- load_atlas14_data and classify_severity: load the Atlas 14 values and compare a
  forecast against them (step 5).

- process_watersheds: runs steps 4-5 for every watershed in an AOI file.

- build_daily_summary and format_summary_text: build the summary (step 6).

- get_gage_info and get_gage_week_data: get USGS gage data.

Browser code is in templates/index.html and static/js/. It uses Leaflet for the map,
DataTables for the table and jsPDF for the PDF.

Other scripts:

- atlas14_fetch.py builds the Atlas 14 file from an AOI file (see below).
- preprocess_shapefiles.py builds an AOI file from a folder of shapefiles. It needs
  geopandas, which isn't in requirements.txt.
- utils/compress_aoi.py makes an AOI file smaller by rounding coordinates and gzipping.


## Data files

AOI file (JSON, optionally gzipped). Coordinates must be WGS84 longitude and latitude.
The layout is grouped by installation, then by shapefile:

    {
      "Installation A": {
        "Shapefile 1": [
          {
            "polygon": { "type": "Polygon", "coordinates": [ ... ] },
            "properties": { "dam_id": "XX00001", "name": "Example Dam" }
          }
        ]
      }
    }

atlas14_precip_frequency.csv. One row per watershed and ARI:

    dam_id, name, duration_hr, ari_years, precip_in, series, source, retrieved_utc

To build it, run:

    python atlas14_fetch.py your_aoi_file.json

For each watershed, it finds the center point and asks NOAA for the Atlas 14 values at
that one point. Only the 24-hour values are used for the comparison.

gages.txt lists USGS site numbers, one per line.


## Server endpoints

    GET  /                     the web page
    GET  /geojsonQPF           3-day forecast as map data (GeoJSON)
    POST /analyze              upload an AOI file (form field "aoi_file"); returns
                               per-watershed results and the summary
    GET  /atlas14/<dam_id>     Atlas 14 values for one watershed
    GET  /gages                location and name of each gage in gages.txt
    GET  /gage_data/<site_no>  last 7 days of readings for one gage


## Things to keep in mind

- The outside services are NOAA WPC, NOAA Atlas 14 and USGS. None of them need an API
  key. Atlas 14 is only used by atlas14_fetch.py.

- Caches are held in memory and in files next to app.py. Run the app as a single process,
  or move the caches somewhere shared.

- Atlas 14 is read at one point per watershed, and the forecast is the maximum over the
  watershed. Treat the result as a screening flag, not a full hydrologic analysis.

- The app reads the Atlas 14 file once at startup. Restart it after changing the file.
