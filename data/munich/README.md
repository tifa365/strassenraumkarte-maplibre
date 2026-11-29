# Munich open data for the Parkraumkarte pilot

`./fetch.sh` downloads these files (not committed, see `.gitignore`); `.fetched` holds the retrieval time.

| File | Dataset (opendata.muenchen.de) | Used for |
|---|---|---|
| `bezirk_pkw.csv` | Indikatorenatlas: Verkehr – Motorisierungsgrad Personenkraftwagen (`indikatorenatlas-verkehr-motorisierungsgrad-personenkraftwagen-83r65mct`). Columns `Ausprägung` (`insgesamt` / `privat`), `Jahr`, `Raumbezug` ("05 Au - Haidhausen"), `Basiswert 1` = cars, `Basiswert 2` = residents. | private cars per resident by Stadtbezirk (latest year, `privat`) |
| `bezirksteil_einwohner_2017.csv` | Bevölkerung Stadtbezirksteile München (`bevoelkerung-stadtbezirksteile-muenchen`), residents 2017-12 per Bezirksteil (`Bezirksteilnummer` "05.2") | distribution of residents inside a Stadtbezirk |
| `bezirksteile.geojson` | Stadtbezirksteile München (`vablock_bezirksteil_opendata`, WFS, EPSG:25832, `bt_nummer`) | polygons for the above |
| `parkseiten.geojson` | Parkseiten (`opendata_ruhver_parkseiten_line`, WFS, EPSG:25832): one line per surveyed kerb side inside the parking-management zones, `angebot` = number of spaces, `parkregel_gruppe`/`_name`/`_beschreibung` = regulation, `prm_name` = zone, `strasse` | surveyed capacities and regulations of parking lanes; fills streets without OSM parking tags inside the zones |
| `stadtbezirke.geojson` | Stadtbezirke (`vablock_stadtbezirke_opendata`, WFS, EPSG:25832, `sb_nummer`, `sb_name`) | polygons for the car rate |

Licence of all four: Datenlizenz Deutschland – Namensnennung – Version 2.0 (dl-de/by-2.0).
Attribution: "Datenquelle: Landeshauptstadt München – opendata.muenchen.de".

A fifth file is not city data: `parkraumwende_parkraummap.csv`, the list of underground garages, multi-storey
car parks and open-air spaces collected by Parkraumwende München (adverts, crowdsourcing, city open data, own
research). Licence CC BY 4.0, attribution "Parkraumwende München, data.parkraumwende.de, CC BY 4.0".
`scripts/build_parkraumwende_garages.py` turns it into `web/data/parkraumwende_garagen.geojson`, drawn as its
own layer of the Parkraumkarte. It is shown only; it does not enter the density cells.

Optional, not used yet: `opendata_ruhver_prm_gebiete_poly` (parking-management and licence zones, GeoJSON).

The OSM extract (`data/osm/oberbayern-latest.osm.pbf`, Geofabrik, ODbL) is separate; `run.sh --bbox`
cuts the pilot area out of it.
