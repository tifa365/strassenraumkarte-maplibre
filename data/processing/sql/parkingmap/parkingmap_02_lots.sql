-- Parkraumkarte: off-street lots and garages (amenity=parking) with mapped or estimated
-- capacity. Street-side parking areas are left to the street pipeline (parking_04).
-- Variables: utm_srid, lot_m2_per_space, garage_m2_per_space.
--
-- One lot, two OSM objects: a garage is often mapped as an outline AND as a point inside it, the
-- point carrying capacity=*. A parking node inside a lot polygon of the same parking type is that
-- lot: it gets no label of its own and is not counted again (public.parkingmap_lot_nodes_merged).
-- The polygon takes the node's capacity when it has none itself and the node plausibly stands for
-- the whole facility: same name, or a garage (multi-storey / underground). A small unnamed point in
-- a large surface lot is a part of it (the polygon keeps its estimate). A node of another type
-- (an underground garage beneath a surface lot) remains a lot of its own.

DROP TABLE IF EXISTS public.parkingmap_lot_nodes_merged;
CREATE TABLE public.parkingmap_lot_nodes_merged AS
SELECT n.osm_id AS node_id, p.osm_type AS lot_osm_type, p.osm_id AS lot_osm_id, n.capacity,
       (NULLIF(n.name, '') IS NOT NULL AND n.name = p.name)
         OR COALESCE(NULLIF(n.parking, ''), 'surface') IN ('multi-storey', 'underground') AS whole_facility
FROM parking_lot_node n
JOIN parking_lot_polygon p
  ON ST_Contains(p.geom, n.geom)
 AND COALESCE(NULLIF(p.parking, ''), 'surface') = COALESCE(NULLIF(n.parking, ''), 'surface');

DROP TABLE IF EXISTS public.parkingmap_lots;
CREATE TABLE public.parkingmap_lots AS
WITH from_node AS (   -- the node whose capacity a polygon without one takes (the largest, if several)
  SELECT DISTINCT ON (lot_osm_type, lot_osm_id) lot_osm_type, lot_osm_id, node_id, capacity
  FROM public.parkingmap_lot_nodes_merged
  WHERE whole_facility AND capacity IS NOT NULL
  ORDER BY lot_osm_type, lot_osm_id, capacity DESC, node_id
), src AS (
  SELECT osm_type, osm_id,
         COALESCE(NULLIF(parking, ''), 'surface') AS parking_type,
         access, name, fee, operator, COALESCE(p.capacity, f.capacity) AS capacity_mapped,
         CASE WHEN p.capacity IS NULL THEN f.node_id END AS capacity_from_node,
         NULLIF(regexp_replace(COALESCE("parking:levels", ''), '[^0-9]', '', 'g'), '')::int AS parking_levels,
         "building:levels" AS building_levels,
         ST_Multi(geom)::geometry(MultiPolygon, 3857) AS geom,
         ST_Area(ST_Transform(geom, :utm_srid)) AS area_m2
  FROM parking_lot_polygon p
  LEFT JOIN from_node f ON f.lot_osm_type = p.osm_type AND f.lot_osm_id = p.osm_id
  WHERE COALESCE(parking, '') NOT IN ('lane', 'street_side', 'on_kerb', 'half_on_kerb', 'shoulder')
    AND COALESCE(location, '') NOT IN ('lane_centre', 'median')
), lv AS (
  SELECT *, GREATEST(COALESCE(parking_levels,
                              CASE WHEN parking_type = 'multi-storey' THEN building_levels END, 1), 1) AS levels
  FROM src
)
SELECT row_number() OVER (ORDER BY osm_type, osm_id) AS id,
       osm_type, osm_id, parking_type, access, name, fee, operator, capacity_mapped, capacity_from_node,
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
-- Nodes that are part of a polygon lot (parkingmap_lot_nodes_merged) are left out.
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
WHERE COALESCE(parking, '') NOT IN ('lane', 'street_side', 'on_kerb', 'half_on_kerb', 'shoulder')
  AND osm_id NOT IN (SELECT node_id FROM public.parkingmap_lot_nodes_merged);
ALTER TABLE public.parkingmap_lot_labels ADD PRIMARY KEY (id);
CREATE INDEX parkingmap_lot_labels_geom_idx ON public.parkingmap_lot_labels USING gist (geom);
ANALYZE public.parkingmap_lot_labels;
