import os
import geopandas as gpd
from shapely.geometry import mapping
import json
import logging
import pandas as pd

# Directory containing shapefiles
SHAPEFILE_DIR = 'installation_watersheds_TEST'
#SHAPEFILE_DIR = 'installation_watersheds'

def pre_process_shapefiles():
    cache = {}

    for root, dirs, files in os.walk(SHAPEFILE_DIR):
        for file in files:
            if file.endswith(".shp"):
                shapefile_path = os.path.join(root, file)
                installation_name = os.path.basename(root)
                shapefile_name = os.path.splitext(file)[0]

                # Read shapefile
                shapefile_gdf = gpd.read_file(shapefile_path)
                shapefile_gdf = shapefile_gdf.to_crs(epsg=4326)  # Ensure CRS is WGS84
                
                if 'geometry' not in shapefile_gdf.columns:
                    logging.error(f"No geometry column found in {shapefile_path}")
                    continue

                location_results = []
                for _, row in shapefile_gdf.iterrows():
                    if not row['geometry'].is_valid:
                        row['geometry'] = row['geometry'].buffer(0)  # Fix invalid geometries

                    polygon = row['geometry']
                    location_data = {
                        'installation': installation_name,
                        'shapefile': shapefile_name,
                        'name': row.get('name', 'Unknown'),
                        'polygon': mapping(polygon),  # Convert to GeoJSON format
                        'properties': row.drop('geometry').to_dict(),  # Exclude the geometry column
                    }
                    location_results.append(location_data)

                if installation_name not in cache:
                    cache[installation_name] = {}
                cache[installation_name][shapefile_name] = location_results

    with open('shapefiles_cache.json', 'w') as f:
        json.dump(cache, f)
    
if __name__ == '__main__':
    pre_process_shapefiles()
