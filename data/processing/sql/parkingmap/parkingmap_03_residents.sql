-- Parkraumkarte: residents and private cars per residential building.
-- Munich open data (loaded by data/build_parkingmap.sh): muc_bezirk_pkw_raw (cars and residents
-- per Stadtbezirk, Indikatorenatlas), muc_bezirksteil_pop_raw (residents per Stadtbezirksteil,
-- 2017), muc_bezirksteil (polygons; a Bezirksteil can come as several parts, they are unioned). The 2017 distribution is rescaled to the latest Stadtbezirk
-- totals, clipped to the share of each Bezirksteil inside the imported extent, and spread over the
-- residential buildings by floor area. Variables: utm_srid, default_levels.

DROP TABLE IF EXISTS public.muc_bezirk_rate;
CREATE TABLE public.muc_bezirk_rate AS
SELECT DISTINCT ON (left(raumbezug, 2))
       left(raumbezug, 2) AS bezirk_nr, jahr::int AS jahr,
       basiswert1::int AS cars, basiswert2::int AS residents,
       basiswert1::numeric / NULLIF(basiswert2::numeric, 0) AS cars_per_resident
FROM muc_bezirk_pkw_raw
WHERE auspraegung = 'privat' AND raumbezug ~ '^[0-9]{2} '
ORDER BY left(raumbezug, 2), jahr::int DESC;

DROP TABLE IF EXISTS public.muc_bezirksteil_pop;
CREATE TABLE public.muc_bezirksteil_pop AS
WITH p AS (
  SELECT bt_nummer, left(bt_nummer, 2) AS bezirk_nr, einwohner::int AS residents_2017
  FROM muc_bezirksteil_pop_raw WHERE bt_nummer ~ '^[0-9]{2}\.[0-9]+$'
), t AS (SELECT bezirk_nr, sum(residents_2017) AS total_2017 FROM p GROUP BY 1),
extent AS (SELECT ST_SetSRID(ST_Extent(geom), 3857) AS g FROM building)
SELECT p.bt_nummer, p.bezirk_nr, p.residents_2017,
       round(p.residents_2017::numeric * r.residents / NULLIF(t.total_2017, 0))::int AS residents_scaled,
       ST_Area(ST_Intersection(b.geom, extent.g)) / NULLIF(ST_Area(b.geom), 0) AS extent_share,
       r.cars_per_resident, r.jahr,
       b.geom
FROM p
JOIN t USING (bezirk_nr)
JOIN public.muc_bezirk_rate r USING (bezirk_nr)
JOIN (SELECT bt_nummer, ST_Union(geom) AS geom FROM muc_bezirksteil GROUP BY 1) b ON b.bt_nummer = p.bt_nummer
CROSS JOIN extent
WHERE ST_Intersects(b.geom, extent.g);
CREATE INDEX muc_bezirksteil_pop_geom_idx ON public.muc_bezirksteil_pop USING gist (geom);

DROP TABLE IF EXISTS public.parkingmap_building_cars;
CREATE TABLE public.parkingmap_building_cars AS
WITH b AS (
  SELECT osm_id, building,
         ST_Area(ST_Transform(geom, :utm_srid)) AS area_m2,
         -- building.sql fills height from building:levels*3 or defaults 3/5 m; only an explicit
         -- level count or a height that is not one of those defaults says anything about storeys
         COALESCE("building:levels",
                  CASE WHEN height IS NOT NULL AND height NOT IN (3, 5) THEN GREATEST(1, round(height / 3.2))::int END,
                  :default_levels) AS levels,
         ST_PointOnSurface(geom) AS pt
  FROM building
  WHERE "building:part" IS NULL AND NOT COALESCE(floating, false)
    AND building IN ('apartments', 'residential', 'house', 'terrace', 'detached',
                     'semidetached_house', 'dormitory', 'yes')
), w AS (
  SELECT b.*, bt.bt_nummer, bt.residents_scaled * bt.extent_share AS residents_in_extent,
         bt.cars_per_resident, b.area_m2 * b.levels AS weight
  FROM b JOIN public.muc_bezirksteil_pop bt ON ST_Contains(bt.geom, b.pt)
), s AS (SELECT bt_nummer, sum(weight) AS weight_sum FROM w GROUP BY 1)
SELECT w.osm_id, w.building, w.levels, w.bt_nummer,
       w.residents_in_extent * w.weight / NULLIF(s.weight_sum, 0) AS residents,
       w.residents_in_extent * w.weight / NULLIF(s.weight_sum, 0) * w.cars_per_resident AS cars,
       ST_Transform(w.pt, :utm_srid)::geometry(Point, :utm_srid) AS geom_utm
FROM w JOIN s USING (bt_nummer);
CREATE INDEX parkingmap_building_cars_geom_idx ON public.parkingmap_building_cars USING gist (geom_utm);
ANALYZE public.parkingmap_building_cars;
