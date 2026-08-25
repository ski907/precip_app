"""
compress_aoi.py — Utility to create compressed AOI JSON cache files.

Usage:
  # Compress an existing JSON cache file:
  python utils/compress_aoi.py --compress shapefiles_cache_all.json --output aoi_cache.json.gz

  # Build cache from a shapefiles directory and compress:
  python utils/compress_aoi.py --from-shapefiles installation_watersheds --output aoi_cache.json.gz
"""

import argparse
import gzip
import json
import os
import sys


def round_coordinates(obj, decimals=5):
    """Recursively round all float values in nested dicts/lists (coordinate precision)."""
    if isinstance(obj, float):
        return round(obj, decimals)
    if isinstance(obj, list):
        return [round_coordinates(v, decimals) for v in obj]
    if isinstance(obj, dict):
        return {k: round_coordinates(v, decimals) for k, v in obj.items()}
    return obj


def compress_json_file(input_path, output_path):
    print(f"Reading {input_path}...")
    with open(input_path, 'r', encoding='utf-8') as f:
        data = json.load(f)

    print("Rounding coordinates to 5 decimal places...")
    data = round_coordinates(data)

    json_bytes = json.dumps(data, separators=(',', ':')).encode('utf-8')
    compressed = gzip.compress(json_bytes)

    with open(output_path, 'wb') as f:
        f.write(compressed)

    original_kb = os.path.getsize(input_path) / 1024
    compressed_kb = len(compressed) / 1024
    ratio = original_kb / compressed_kb if compressed_kb > 0 else 0
    print(f"Done. {original_kb:.1f} KB -> {compressed_kb:.1f} KB ({ratio:.1f}x reduction)")
    print(f"Output: {output_path}")


def build_from_shapefiles(shapefiles_dir, output_path):
    try:
        import geopandas as gpd
        from shapely.geometry import mapping
    except ImportError:
        print("Error: geopandas and shapely are required for --from-shapefiles mode.")
        sys.exit(1)

    if not os.path.isdir(shapefiles_dir):
        print(f"Error: directory not found: {shapefiles_dir}")
        sys.exit(1)

    print(f"Building cache from shapefiles in {shapefiles_dir}...")
    cache = {}

    for root, dirs, files in os.walk(shapefiles_dir):
        shp_files = [f for f in files if f.endswith('.shp')]
        if not shp_files:
            continue

        installation_name = os.path.basename(os.path.dirname(root)) if root != shapefiles_dir else os.path.basename(root)
        shapefile_name = os.path.basename(root)

        for shp_file in shp_files:
            shp_path = os.path.join(root, shp_file)
            key = os.path.splitext(shp_file)[0]
            try:
                gdf = gpd.read_file(shp_path)
                gdf = gdf.to_crs(epsg=4326)

                polygons = []
                for _, row in gdf.iterrows():
                    if row.geometry is None or row.geometry.is_empty:
                        continue
                    props = {k: v for k, v in row.items() if k != 'geometry'}
                    # Convert non-serializable types
                    props = {k: (str(v) if not isinstance(v, (str, int, float, bool, type(None))) else v)
                             for k, v in props.items()}
                    # Ensure 'name' field exists
                    name = (props.get('name') or props.get('Name') or props.get('NAME') or
                            props.get('watershed') or props.get('WATERSHED') or key)
                    polygons.append({
                        'polygon': mapping(row.geometry),
                        'properties': {**props, 'name': name}
                    })

                if installation_name not in cache:
                    cache[installation_name] = {}
                cache[installation_name][key] = polygons
                print(f"  {installation_name}/{key}: {len(polygons)} polygons")

            except Exception as e:
                print(f"  Warning: failed to read {shp_path}: {e}")

    if not cache:
        print("No shapefiles found. Check the directory structure.")
        sys.exit(1)

    print("Rounding coordinates to 5 decimal places...")
    cache = round_coordinates(cache)

    json_bytes = json.dumps(cache, separators=(',', ':')).encode('utf-8')
    compressed = gzip.compress(json_bytes)

    with open(output_path, 'wb') as f:
        f.write(compressed)

    compressed_kb = len(compressed) / 1024
    print(f"Done. {compressed_kb:.1f} KB compressed.")
    print(f"Output: {output_path}")


def main():
    parser = argparse.ArgumentParser(description='Create compressed AOI JSON cache files.')
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument('--compress', metavar='INPUT_JSON',
                       help='Compress an existing JSON cache file')
    group.add_argument('--from-shapefiles', metavar='SHAPEFILES_DIR',
                       help='Build cache from a directory of shapefiles and compress')
    parser.add_argument('--output', metavar='OUTPUT_GZ', required=True,
                        help='Output path for compressed file (e.g. aoi_cache.json.gz)')

    args = parser.parse_args()

    if args.compress:
        if not os.path.isfile(args.compress):
            print(f"Error: file not found: {args.compress}")
            sys.exit(1)
        compress_json_file(args.compress, args.output)
    else:
        build_from_shapefiles(args.from_shapefiles, args.output)


if __name__ == '__main__':
    main()
