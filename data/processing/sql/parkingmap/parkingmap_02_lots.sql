-- Parkraumkarte: off-street lots and garages (amenity=parking) with mapped or estimated
-- capacity. Street-side parking areas are left to the street pipeline (parking_04).
-- Variables: utm_srid, lot_m2_per_space, garage_m2_per_space.

DROP TABLE IF EXISTS public.parkingmap_lots;
CREATE TABLE public.parkingmap_lots AS
WITH src AS (
  SELECT osm_type, osm_id,
         COALESCE(NULLIF(parking, ''), 'surface') AS parking_type,
         access, name, fee, operator, capacity AS capacity_mapped,
         NULLIF(regexp_replace(COALESCE("parking:levels", ''), '[^0-9]', '', 'g'), '')::int AS parking_levels,
         "building:levels" AS building_levels,
         ST_Multi(geom)::geometry(MultiPolygon, 3857) AS geom,
         ST_Area(ST_Transform(geom, :utm_srid)) AS area_m2
  FROM parking_lot_polygon
  WHERE COALESCE(parking, '') NOT IN ('lane', 'street_side', 'on_kerb', 'half_on_kerb', 'shoulder')
    AND COALESCE(location, '') NOT IN ('lane_centre', 'median')
), lv AS (
  SELECT *, GREATEST(COALESCE(parking_levels,
                              CASE WHEN parking_type = 'multi-storey' THEN building_levels END, 1), 1) AS levels
  FROM src
)
SELECT row_number() OVER (ORDER BY osm_type, osm_id) AS id,
       osm_type, osm_id, parking_type, access, name, fee, operator, capacity_mapped,
       round(area_m2)::int AS area_m2, levels,
       CASE WHEN capacity_mapped IS NOT NULL THEN capacity_mapped
            WHEN parking_type IN ('multi-storey', 'underground', 'rooftop', 'garage_boxes')
              THEN GREATEST(1, floor(area_m2 * levels / :garage_m2_per_space))
            ELSE GREATEST(1, floor(area_m2 / :lot_m2_per_space)) END::int AS capacity,
       (capacity_mapped IS NULL) AS estimated,
       geom
FROM lv;
ALTER TABLE public.parkingmap_lots ADD PRIMARY KEY (id);
CREATE INDEX parkingmap_lots_geom_idx ON public.parkingmap_lots USING gist (geom);
ANALYZE public.parkingmap_lots;

-- One label point per lot: polygon lots at their point on surface, plus lots mapped as nodes
-- (capacity only when mapped; unknown -> NULL, shown as "k. A." and ignored by the density).
DROP TABLE IF EXISTS public.parkingmap_lot_labels;
CREATE TABLE public.parkingmap_lot_labels AS
SELECT id, osm_type, osm_id, parking_type, access, name, capacity, estimated,
       ST_PointOnSurface(geom)::geometry(Point, 3857) AS geom
FROM public.parkingmap_lots
UNION ALL
SELECT (SELECT COALESCE(max(id), 0) FROM public.parkingmap_lots) + row_number() OVER (ORDER BY osm_id),
       osm_type, osm_id, COALESCE(NULLIF(parking, ''), 'surface'), access, name, capacity,
       false, geom::geometry(Point, 3857)
FROM parking_lot_node
WHERE COALESCE(parking, '') NOT IN ('lane', 'street_side', 'on_kerb', 'half_on_kerb', 'shoulder');
ALTER TABLE public.parkingmap_lot_labels ADD PRIMARY KEY (id);
CREATE INDEX parkingmap_lot_labels_geom_idx ON public.parkingmap_lot_labels USING gist (geom);
ANALYZE public.parkingmap_lot_labels;
