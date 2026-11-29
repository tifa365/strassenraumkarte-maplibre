-- Tunables of the Parkraumkarte (parking map) layers, data/processing/sql/parkingmap/*.sql.
-- Included by data/build_parkingmap.sh via -f before the scripts run (psql variables).
\set hex_size_m 58
-- ST_HexagonGrid size = circumradius; 58 m gives ~100 m flat-to-flat (~8,700 m2) cells
\set walk_radius_m 350
-- neighbourhood of a cell centre in which spaces and cars are counted (original: 350 m)
\set lot_m2_per_space 25
-- gross area per space of a surface lot incl. aisles when capacity is not mapped
\set garage_m2_per_space 30
-- gross area per space and level of multi-storey / underground garages
\set default_levels 4
-- storeys assumed for residential buildings without building:levels (Gründerzeit blocks)
\set min_cars_per_cell 20
-- cells with fewer cars within the radius get no ratio (parks, railway land, water)
