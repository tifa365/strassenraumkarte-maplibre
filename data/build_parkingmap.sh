#!/bin/bash
#
# Usage:
#   ./data/build_parkingmap.sh --generation GEN --bbox xmin,ymin,xmax,ymax [--munich-dir data/munich] [--utm-srid N]
#
# Builds the Parkraumkarte (parking map) tables for the MapLibre port from
#   * the street-parking generation schema parking_<GEN> (data/build_parking.sh),
#   * the parking_lot_* tables and buildings of the processed database (run.sh),
#   * Munich open data in --munich-dir (data/munich/fetch.sh).
# --bbox is the core area (WGS84) that gets density cells; the database should
# hold data for ~400 m around it so every 350 m neighbourhood is complete.
# Output: public.parkingmap_lanes, parkingmap_lots, parkingmap_lot_labels,
# parkingmap_density_hex (served by Martin, render/mvt/martin-config.yaml) plus
# helper tables (parkingmap_space_points, parkingmap_building_cars, muc_*).

set -euo pipefail
ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
# shellcheck source=db_config.sh
source "$ROOT/data/db_config.sh"
SQL_DIR="$ROOT/data/processing/sql"
GEN=""; BBOX=""; MUNICH_DIR="$ROOT/data/munich"; UTM_SRID=""
usage(){ echo "Usage: $0 --generation GEN --bbox xmin,ymin,xmax,ymax [--munich-dir DIR] [--utm-srid N]"; }
while [[ $# -gt 0 ]]; do
  case "$1" in
    --generation) GEN=${2:?--generation requires an id}; shift 2;;
    --bbox) BBOX=${2:?--bbox requires four coordinates}; shift 2;;
    --munich-dir) MUNICH_DIR=${2:?--munich-dir requires a path}; shift 2;;
    --utm-srid) UTM_SRID=${2:?--utm-srid requires an EPSG code}; shift 2;;
    -h|--help) usage; exit 0;;
    *) echo "Unknown option: $1" >&2; usage >&2; exit 2;;
  esac
done
[[ "$GEN" =~ ^[0-9a-f]{16,64}$ ]] || { echo "--generation: hexadecimal generation id required (see data/parking/)." >&2; exit 2; }
[[ "$BBOX" =~ ^-?[0-9]+([.][0-9]+)?,-?[0-9]+([.][0-9]+)?,-?[0-9]+([.][0-9]+)?,-?[0-9]+([.][0-9]+)?$ ]] || { echo "--bbox xmin,ymin,xmax,ymax (WGS84) required." >&2; exit 2; }
IFS=, read -r XMIN YMIN XMAX YMAX <<< "$BBOX"
for f in bezirk_pkw.csv bezirksteil_einwohner_2017.csv bezirksteile.geojson stadtbezirke.geojson; do
  [[ -f "$MUNICH_DIR/$f" ]] || { echo "Missing $MUNICH_DIR/$f (run $MUNICH_DIR/fetch.sh)." >&2; exit 1; }
done
command -v ogr2ogr >/dev/null || { echo "ogr2ogr (GDAL) is required." >&2; exit 1; }
[[ -n "$UTM_SRID" ]] || UTM_SRID=$(python3 -c 'import sys,math; v=[float(x) for x in sys.argv[1].split(",")]; print(25800+int(math.floor(((v[0]+v[2])/2+180)/6))+1)' "$BBOX")
SCHEMA="parking_$GEN"
log(){ echo "$(date +'%Y-%m-%d %H:%M:%S')  [INFO] $*"; }

exists=$(psql_base -d "$DB_NAME" -Atc "SELECT to_regclass('$SCHEMA.parking_lines') IS NOT NULL AND to_regclass('$SCHEMA.parking_points') IS NOT NULL")
[[ "$exists" == t ]] || { echo "Schema $SCHEMA has no parking_lines/parking_points (run data/build_parking.sh first)." >&2; exit 1; }
for t in parking_lot_polygon parking_lot_node building; do
  [[ $(psql_base -d "$DB_NAME" -Atc "SELECT to_regclass('public.$t') IS NOT NULL") == t ]] || { echo "Table public.$t missing (run ./run.sh with the current data/lua/osm_import.lua)." >&2; exit 1; }
done

log "Loading Munich boundaries ($MUNICH_DIR) -> $DB_NAME.public.muc_bezirksteil / muc_stadtbezirk"
PG="PG:host=$DB_HOST port=$DB_PORT dbname=$DB_NAME user=$DB_USER"
ogr2ogr -f PostgreSQL "$PG" "$MUNICH_DIR/bezirksteile.geojson" -nln muc_bezirksteil -overwrite -t_srs "EPSG:$CRS" -nlt PROMOTE_TO_MULTI -lco GEOMETRY_NAME=geom -lco FID=gid >/dev/null
ogr2ogr -f PostgreSQL "$PG" "$MUNICH_DIR/stadtbezirke.geojson" -nln muc_stadtbezirk -overwrite -t_srs "EPSG:$CRS" -nlt PROMOTE_TO_MULTI -lco GEOMETRY_NAME=geom -lco FID=gid >/dev/null

if [[ -f "$MUNICH_DIR/parkseiten.geojson" ]]; then
  log "Loading surveyed kerb sides (Parkseiten) -> muc_parkseiten"
  ogr2ogr -f PostgreSQL "$PG" "$MUNICH_DIR/parkseiten.geojson" -nln muc_parkseiten -overwrite -t_srs "EPSG:$CRS" -lco GEOMETRY_NAME=geom -lco FID=gid >/dev/null
  psql_base -d "$DB_NAME" -q -c "CREATE INDEX IF NOT EXISTS muc_parkseiten_geom_idx ON muc_parkseiten USING gist (geom)"
fi

log "Loading Munich statistics CSVs"
psql_base -d "$DB_NAME" -v ON_ERROR_STOP=1 -q <<SQL
DROP TABLE IF EXISTS muc_bezirk_pkw_raw;
CREATE TABLE muc_bezirk_pkw_raw (indikator text, auspraegung text, jahr text, raumbezug text, indikatorwert text, basiswert1 text, basiswert2 text, name_basiswert1 text, name_basiswert2 text);
\\copy muc_bezirk_pkw_raw FROM '$MUNICH_DIR/bezirk_pkw.csv' WITH (FORMAT csv, HEADER true, ENCODING 'UTF8')
DROP TABLE IF EXISTS muc_bezirksteil_pop_raw;
CREATE TABLE muc_bezirksteil_pop_raw (stadtbezirk text, bt_nummer text, einwohner text);
\\copy muc_bezirksteil_pop_raw FROM '$MUNICH_DIR/bezirksteil_einwohner_2017.csv' WITH (FORMAT csv, HEADER true, ENCODING 'UTF8')
SQL

run_sql(){
  log "  - $(basename "$1")"
  psql_base -d "$DB_NAME" -v ON_ERROR_STOP=1 -q \
    -v "schema=$SCHEMA" -v "utm_srid=$UTM_SRID" -v "crs=$CRS" \
    -v "core_xmin=$XMIN" -v "core_ymin=$YMIN" -v "core_xmax=$XMAX" -v "core_ymax=$YMAX" \
    -f "$SQL_DIR/params/params_parkingmap.sql" -f "$1"
}
log "Building Parkraumkarte tables (generation $GEN, UTM $UTM_SRID, core $BBOX)"
run_sql "$SQL_DIR/parkingmap/parkingmap_01_lanes.sql"
[[ -f "$MUNICH_DIR/parkseiten.geojson" ]] && run_sql "$SQL_DIR/parkingmap/parkingmap_01b_parkseiten.sql"
run_sql "$SQL_DIR/parkingmap/parkingmap_02_lots.sql"
run_sql "$SQL_DIR/parkingmap/parkingmap_03_residents.sql"
run_sql "$SQL_DIR/parkingmap/parkingmap_04_density.sql"

psql_base -d "$DB_NAME" -At <<'SQL'
SELECT 'lanes: ' || count(*) || ' segments, ' || sum(capacity) || ' spaces' FROM parkingmap_lanes;
SELECT 'lane sides by source: ' || string_agg(capacity_source || '=' || c, ', ') FROM (SELECT capacity_source, count(*) c FROM parkingmap_lanes WHERE label GROUP BY 1 ORDER BY 2 DESC) q;
SELECT 'no-data streets: ' || count(*) || ' ways, ' || round((sum(ST_Length(geom))/1000)::numeric,1) || ' km (map units)' FROM parkingmap_nodata;
SELECT 'lots: ' || count(*) || ' polygons, ' || sum(capacity) || ' spaces (' || count(*) FILTER (WHERE estimated) || ' estimated)' FROM parkingmap_lots;
SELECT 'lot labels: ' || count(*) || ' (' || count(*) FILTER (WHERE capacity IS NULL) || ' without capacity)' FROM parkingmap_lot_labels;
SELECT 'buildings with residents: ' || count(*) || ', residents ' || round(sum(residents)) || ', cars ' || round(sum(cars)) FROM parkingmap_building_cars;
SELECT 'density cells: ' || count(*) || ' (' || string_agg(band || '=' || n, ', ' ORDER BY band) || ')' FROM (SELECT band, count(*) n FROM parkingmap_density_hex GROUP BY 1) q;
SQL
# the lots as points for the clustered discs of the web map (with Parkraumwende's list, if fetched)
python3 "$ROOT/scripts/build_parkingmap_points.py"
log "Done."
