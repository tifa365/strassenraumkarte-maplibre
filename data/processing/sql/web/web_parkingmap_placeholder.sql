-- web_parkingmap_placeholder.sql — make sure the Parkraumkarte tables exist.
--
-- They are built by data/build_parkingmap.sh after the street-parking generation
-- (data/build_parking.sh). Martin refuses to start when a configured table is
-- missing, so a freshly processed database gets empty tables with the served
-- columns; the build replaces them.

CREATE TABLE IF NOT EXISTS parkingmap_lanes (
    id bigint PRIMARY KEY, line_id bigint, osm_id bigint, side text, orientation text, position text,
    capacity integer, estimated boolean, length_m integer, highway text, name text,
    condition_class text, vehicle_designated text, source_type text, way_capacity integer, label boolean,
    regulation text, capacity_source text, way_capacity_survey integer,
    way_capacity_osm integer, condition_class_osm text,
    geom geometry(LineString, :crs)
);
CREATE INDEX IF NOT EXISTS parkingmap_lanes_geom_idx ON parkingmap_lanes USING gist (geom);
CREATE TABLE IF NOT EXISTS parkingmap_nodata (
    id bigint PRIMARY KEY, osm_id bigint, highway text, name text, surveyed boolean, geom geometry(LineString, :crs)
);
CREATE INDEX IF NOT EXISTS parkingmap_nodata_geom_idx ON parkingmap_nodata USING gist (geom);
CREATE TABLE IF NOT EXISTS parkingmap_survey (
    id bigint PRIMARY KEY, capacity integer, position text, regulation text, condition_class text,
    parkregel_name text, prm_name text, strasse text, osm_id bigint, side text, geom geometry(LineString, :crs)
);
CREATE INDEX IF NOT EXISTS parkingmap_survey_geom_idx ON parkingmap_survey USING gist (geom);
CREATE TABLE IF NOT EXISTS parkingmap_lots (
    id bigint PRIMARY KEY, osm_type character(1), osm_id bigint, parking_type text, access text, name text,
    fee text, operator text, capacity_mapped integer, area_m2 integer, levels integer,
    capacity integer, estimated boolean, geom geometry(MultiPolygon, :crs)
);
CREATE INDEX IF NOT EXISTS parkingmap_lots_geom_idx ON parkingmap_lots USING gist (geom);
CREATE TABLE IF NOT EXISTS parkingmap_lot_labels (
    id bigint PRIMARY KEY, osm_type character(1), osm_id bigint, parking_type text, access text, name text,
    capacity integer, estimated boolean, geom geometry(Point, :crs)
);
CREATE INDEX IF NOT EXISTS parkingmap_lot_labels_geom_idx ON parkingmap_lot_labels USING gist (geom);
CREATE TABLE IF NOT EXISTS parkingmap_density_hex (
    hex_id bigint PRIMARY KEY, spaces_street integer, spaces_lots integer, spaces_lots_public integer,
    residents integer, cars integer, ratio real, band text, geom geometry(Polygon, :crs)
);
CREATE INDEX IF NOT EXISTS parkingmap_density_hex_geom_idx ON parkingmap_density_hex USING gist (geom);
