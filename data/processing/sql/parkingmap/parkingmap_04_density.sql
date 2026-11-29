-- Parkraumkarte: parking-space density cells. For every hexagon of the core area, the spaces
-- (street + lots) and the private cars within walk_radius_m of its centre, their ratio and a
-- colour band (original Neukölln map: 0.5 / 0.75 / 0.9 / 1.1 / 1.25).
-- Variables: utm_srid, core_xmin/ymin/xmax/ymax (WGS84), hex_size_m, walk_radius_m, min_cars_per_cell.

DROP TABLE IF EXISTS parkingmap_lot_pts_utm;
CREATE TEMP TABLE parkingmap_lot_pts_utm AS
SELECT capacity, COALESCE(access, '') NOT IN ('private', 'no', 'customers', 'permit') AS public_access,
       ST_Transform(geom, :utm_srid) AS geom_utm
FROM public.parkingmap_lot_labels WHERE capacity IS NOT NULL;
CREATE INDEX ON parkingmap_lot_pts_utm USING gist (geom_utm);

DROP TABLE IF EXISTS public.parkingmap_density_hex;
CREATE TABLE public.parkingmap_density_hex AS
WITH core AS (
  SELECT ST_Transform(ST_MakeEnvelope(:core_xmin, :core_ymin, :core_xmax, :core_ymax, 4326), :utm_srid) AS g
), cells AS (
  SELECT row_number() OVER () AS hex_id, h.geom AS cell, ST_Centroid(h.geom) AS c
  FROM core, LATERAL ST_HexagonGrid(:hex_size_m, core.g) AS h
  WHERE ST_Within(ST_Centroid(h.geom), core.g)
), stats AS (
  SELECT hex_id, cell,
    (SELECT COALESCE(sum(weight), 0) FROM public.parkingmap_space_points p WHERE ST_DWithin(p.geom_utm, c, :walk_radius_m)) AS spaces_street,
    (SELECT COALESCE(sum(capacity), 0) FROM parkingmap_lot_pts_utm l WHERE ST_DWithin(l.geom_utm, c, :walk_radius_m)) AS spaces_lots,
    (SELECT COALESCE(sum(capacity), 0) FROM parkingmap_lot_pts_utm l WHERE l.public_access AND ST_DWithin(l.geom_utm, c, :walk_radius_m)) AS spaces_lots_public,
    (SELECT COALESCE(sum(residents), 0) FROM public.parkingmap_building_cars b WHERE ST_DWithin(b.geom_utm, c, :walk_radius_m)) AS residents,
    (SELECT COALESCE(sum(cars), 0) FROM public.parkingmap_building_cars b WHERE ST_DWithin(b.geom_utm, c, :walk_radius_m)) AS cars
  FROM cells
), r AS (
  SELECT *, CASE WHEN cars >= :min_cars_per_cell THEN (spaces_street + spaces_lots) / cars END AS ratio FROM stats
)
SELECT hex_id, round(spaces_street)::int AS spaces_street, spaces_lots::int, spaces_lots_public::int,
       round(residents)::int AS residents, round(cars)::int AS cars,
       round(ratio::numeric, 3)::real AS ratio,
       CASE WHEN ratio IS NULL THEN 'none'
            WHEN ratio < 0.5 THEN 'lt050' WHEN ratio < 0.75 THEN '050_075' WHEN ratio < 0.9 THEN '075_090'
            WHEN ratio < 1.1 THEN '090_110' WHEN ratio < 1.25 THEN '110_125' ELSE 'gt125' END AS band,
       ST_Transform(cell, 3857)::geometry(Polygon, 3857) AS geom
FROM r;
ALTER TABLE public.parkingmap_density_hex ADD PRIMARY KEY (hex_id);
CREATE INDEX parkingmap_density_hex_geom_idx ON public.parkingmap_density_hex USING gist (geom);
ANALYZE public.parkingmap_density_hex;
