-- Obstruction cuts are intentionally performed before the final capacity pass.
SET search_path TO :"schema", public;

DROP TABLE IF EXISTS parking_obstructions;
CREATE TABLE parking_obstructions AS
SELECT 'crossing'::text AS kind, NULL::text AS side, NULL::text AS road_name, ST_Transform(ST_SetSRID(geom,3857),:utm_srid) AS geom_utm,
       CASE WHEN tags->>'crossing' IN ('zebra','traffic_signals') OR tags->>'crossing_ref'='zebra' THEN 4.5
            WHEN tags->>'crossing'='marked' THEN 2 ELSE 0 END::double precision AS radius_m
FROM raw_nodes WHERE tags->>'highway'='crossing' OR tags->>'crossing' IS NOT NULL
UNION ALL
SELECT 'crossing_protected',CASE WHEN COALESCE(tags->>'crossing:kerb_extension',tags->>'crossing:buffer_marking',tags->>'crossing:buffer_protection') IN ('left','right') THEN COALESCE(tags->>'crossing:kerb_extension',tags->>'crossing:buffer_marking',tags->>'crossing:buffer_protection') END,NULL,ST_Transform(ST_SetSRID(geom,3857),:utm_srid),3 FROM raw_nodes
WHERE tags->>'crossing:kerb_extension' IN ('left','right','both') OR tags->>'crossing:buffer_marking' IN ('left','right','both') OR tags->>'crossing:buffer_protection' IN ('left','right','both')
UNION ALL
SELECT 'signal',CASE tags->>'traffic_signals:direction' WHEN 'forward' THEN 'right' WHEN 'backward' THEN 'left' END,NULL,ST_Transform(ST_SetSRID(geom,3857),:utm_srid),0 FROM raw_nodes WHERE tags->>'highway'='traffic_signals'
UNION ALL
SELECT 'turning',NULL,NULL,ST_Transform(ST_SetSRID(geom,3857),:utm_srid),CASE WHEN tags->>'highway'='turning_loop' THEN 15 ELSE 10 END
FROM raw_nodes WHERE tags->>'highway' IN ('turning_circle','turning_loop')
UNION ALL
SELECT 'bus_stop',NULL,r.name,ST_Transform(ST_SetSRID(n.geom,3857),:utm_srid),15
FROM raw_nodes n LEFT JOIN LATERAL (SELECT name FROM source_roads r ORDER BY r.geom_utm <-> ST_Transform(ST_SetSRID(n.geom,3857),:utm_srid) LIMIT 1) r ON true
WHERE n.tags->>'highway'='bus_stop'
UNION ALL
SELECT 'obstacle',NULL,NULL,ST_Transform(ST_SetSRID(geom,3857),:utm_srid),2 FROM raw_nodes
WHERE tags->>'obstacle:parking'='yes' OR tags->>'amenity' IN ('bicycle_parking','motorcycle_parking','bicycle_rental','mobility_hub')
UNION ALL
SELECT 'obstacle_area',NULL,NULL,ST_Transform(ST_SetSRID(geom,3857),:utm_srid),1.6 FROM raw_ways
WHERE tags->>'obstacle:parking'='yes' OR tags->>'leisure'='parklet' OR tags->>'traffic_calming'='kerb_extension'
   OR tags->>'amenity' IN ('bicycle_parking','motorcycle_parking','bicycle_rental','mobility_hub');
CREATE INDEX parking_obstructions_geom_idx ON parking_obstructions USING gist(geom_utm);

DROP TABLE IF EXISTS parking_lane_cut;
CREATE TABLE parking_lane_cut AS
SELECT f.*, (d).geom AS cut_geom, row_number() OVER (PARTITION BY f.source_key ORDER BY ST_AsEWKB((d).geom)) AS cut_index
FROM parking_lane_fragments f
LEFT JOIN LATERAL (
    SELECT ST_UnaryUnion(ST_Collect(ST_Buffer(o.geom_utm,o.radius_m))) AS geom
    FROM parking_obstructions o
    WHERE o.geom_utm && ST_Expand(f.geom_utm,20)
      AND ST_DWithin(o.geom_utm,f.geom_utm,20)
      AND (o.side IS NULL OR o.side=f.side)
      AND (o.kind <> 'bus_stop' OR o.road_name IS NULL OR o.road_name=f.name)
) b ON true
CROSS JOIN LATERAL ST_Dump(
  ST_CollectionExtract(CASE WHEN b.geom IS NULL THEN f.geom_utm ELSE ST_Difference(f.geom_utm,b.geom) END,2)
) d
WHERE ST_Length((d).geom) > 0.01;
ALTER TABLE parking_lane_cut DROP COLUMN geom_utm;
ALTER TABLE parking_lane_cut RENAME COLUMN cut_geom TO geom_utm;
CREATE INDEX parking_lane_cut_geom_idx ON parking_lane_cut USING gist(geom_utm);

-- Intersections and driveways: keep the road network's original width rules.
DROP TABLE IF EXISTS driveway_cuts;
CREATE TABLE driveway_cuts AS
SELECT row_number() OVER () AS cut_id, ST_Buffer(ST_Intersection(a.geom_utm,b.geom_utm),GREATEST(a.width_m/2,2)) AS geom_utm
FROM source_roads a JOIN source_roads b ON a.osm_id <> b.osm_id
WHERE a.highway='service' AND a.tags->>'service'='driveway' AND b.highway IN ('primary','secondary','tertiary','residential','unclassified','living_street','road','pedestrian')
  AND a.geom_utm && ST_Expand(b.geom_utm,30) AND ST_Intersects(a.geom_utm,b.geom_utm);
CREATE INDEX driveway_cuts_geom_idx ON driveway_cuts USING gist(geom_utm);

DROP TABLE IF EXISTS parking_lane_cut2;
CREATE TABLE parking_lane_cut2 AS
SELECT c.*, (d).geom AS cut_geom
FROM parking_lane_cut c LEFT JOIN LATERAL (
  SELECT ST_UnaryUnion(ST_Collect(x.geom_utm)) AS geom_utm
  FROM driveway_cuts x
  WHERE x.geom_utm && ST_Expand(c.geom_utm,20) AND ST_DWithin(x.geom_utm,c.geom_utm,20)
) x ON true
CROSS JOIN LATERAL ST_Dump(ST_CollectionExtract(CASE WHEN x.geom_utm IS NULL THEN c.geom_utm ELSE ST_Difference(c.geom_utm,x.geom_utm) END,2)) d
WHERE ST_Length((d).geom)>0.01;
ALTER TABLE parking_lane_cut2 DROP COLUMN geom_utm;
ALTER TABLE parking_lane_cut2 RENAME COLUMN cut_geom TO geom_utm;

-- Street junctions: nobody may park in a junction or within 5 m of it (StVO § 12 (3) 1).
-- A way is not split where a side street joins it, so without this cut its parking lane runs
-- straight across the mouth of every side street.
-- A junction is a node where three or more carriageway ends meet. Around it each street b
-- clears its own carriageway plus the 5 m on both sides (flat ends: a side street that ends at
-- the junction clears only its own side of the through street). The lanes of the other streets
-- at that node are cut by it; a street does not cut its own continuation (same name).
\set junction_clear_m 5
\set junction_reach_m 40
DROP TABLE IF EXISTS junction_cuts;
CREATE TABLE junction_cuts AS
WITH nodes AS (
  SELECT r.osm_id, r.name, r.geom_utm, r.width_m, e.value::bigint AS node_id, e.ordinality::int AS idx,
         jsonb_array_length(r.node_ids) AS n
  FROM source_roads r CROSS JOIN LATERAL jsonb_array_elements_text(r.node_ids) WITH ORDINALITY e
  WHERE r.highway IN ('trunk','primary','secondary','tertiary','residential','unclassified','living_street','road',
                      'trunk_link','primary_link','secondary_link','tertiary_link')
    AND GeometryType(r.geom_utm)='LINESTRING' AND jsonb_array_length(r.node_ids)=ST_NPoints(r.geom_utm)
), junctions AS (
  SELECT node_id FROM nodes GROUP BY node_id HAVING sum(CASE WHEN idx IN (1,n) THEN 1 ELSE 2 END) >= 3
)
SELECT row_number() OVER () AS cut_id, n.node_id, n.osm_id, n.name,
       ST_Buffer(ST_Intersection(n.geom_utm, ST_Buffer(ST_PointN(n.geom_utm,n.idx), :junction_reach_m)),
                 GREATEST(n.width_m/2,2) + :junction_clear_m, 'endcap=flat join=round') AS geom_utm
FROM nodes n JOIN junctions j USING (node_id);
CREATE INDEX junction_cuts_geom_idx ON junction_cuts USING gist(geom_utm);
ANALYZE junction_cuts;

DROP TABLE IF EXISTS parking_lane_cut3;
CREATE TABLE parking_lane_cut3 AS
SELECT c.*, (d).geom AS cut_geom
FROM parking_lane_cut2 c LEFT JOIN LATERAL (
  SELECT ST_UnaryUnion(ST_Collect(x.geom_utm)) AS geom_utm
  FROM junction_cuts x
  WHERE x.geom_utm && c.geom_utm AND x.osm_id <> c.osm_id AND x.name IS DISTINCT FROM c.name
    AND c.node_ids @> to_jsonb(x.node_id)
) x ON true
CROSS JOIN LATERAL ST_Dump(ST_CollectionExtract(CASE WHEN x.geom_utm IS NULL THEN c.geom_utm ELSE ST_Difference(c.geom_utm,x.geom_utm) END,2)) d
WHERE ST_Length((d).geom)>0.01;
INSERT INTO diagnostics(stage,code,detail)
SELECT 'obstructions','junction_cut_m',round((SELECT sum(ST_Length(geom_utm)) FROM parking_lane_cut2) - (SELECT sum(ST_Length(cut_geom)) FROM parking_lane_cut3))::text;
DROP TABLE parking_lane_cut2;
ALTER TABLE parking_lane_cut3 RENAME TO parking_lane_cut2;
ALTER TABLE parking_lane_cut2 DROP COLUMN geom_utm;
ALTER TABLE parking_lane_cut2 RENAME COLUMN cut_geom TO geom_utm;
CREATE INDEX parking_lane_cut2_geom_idx ON parking_lane_cut2 USING gist(geom_utm);
ANALYZE parking_lane_cut2;

INSERT INTO diagnostics(stage,code,detail)
SELECT 'obstructions','crossing_cuts',count(*)::text FROM parking_lane_fragments f
WHERE EXISTS (SELECT 1 FROM parking_lane_cut c WHERE c.source_key=f.source_key AND ST_Length(c.geom_utm)<ST_Length(f.geom_utm));
