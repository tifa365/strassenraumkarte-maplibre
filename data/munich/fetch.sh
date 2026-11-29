#!/bin/bash
# Download the Munich open data the Parkraumkarte pilot needs into data/munich/.
# All files: Landeshauptstadt München, opendata.muenchen.de, Datenlizenz Deutschland
# Namensnennung 2.0 (dl-de/by-2.0). See README.md for what each file is used for.
set -euo pipefail
DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
UA='strassenraumkarte-parkingmap/0.1'
fetch() { echo "-> $2"; curl -fsSL --retry 3 -A "$UA" -o "$DIR/$2" "$1"; }
fetch 'https://opendata.muenchen.de/dataset/040c8a8c-6934-48e6-8413-70b07f99a970/resource/627ff66d-010b-4e37-9509-d68646ba7a6f/download/indikat_2605verkehr_motorisierungsgrad_personenkraftwagen_18_05_26.csv' bezirk_pkw.csv
fetch 'https://opendata.muenchen.de/dataset/15aa8720-cd0c-45db-ba37-d90924a9dc5c/resource/ffcdc8ec-1fc4-4186-9fbf-9114448e80a7/download/bevoelkerung_hws_2017_12_stadtbezirksteile_korr_ohne_btnamen.csv' bezirksteil_einwohner_2017.csv
fetch 'https://geoportal.muenchen.de/geoserver/gsm_wfs/ows?service=WFS&version=1.0.0&request=GetFeature&typeName=gsm_wfs:vablock_bezirksteil&outputFormat=application/json' bezirksteile.geojson
fetch 'https://geoportal.muenchen.de/geoserver/gsm_wfs/ows?service=WFS&version=1.0.0&request=GetFeature&typeName=gsm_wfs:vablock_stadtbezirk&outputFormat=application/json' stadtbezirke.geojson
fetch 'https://geoportal.muenchen.de/geoserver/mor_wfs/ows?service=WFS&version=1.0.0&request=GetFeature&typeName=mor_wfs:ruhver_parkseiten_line&outputFormat=application/json' parkseiten.geojson
# Not city data: Parkraumwende München's hand-collected list of garages and car parks
# (data.parkraumwende.de, CC BY 4.0), shown as its own layer by scripts/build_parkraumwende_garages.py
fetch 'https://data.parkraumwende.de/data/parkraummap.csv' parkraumwende_parkraummap.csv
date -u +%Y-%m-%dT%H:%M:%SZ > "$DIR/.fetched"
for f in bezirk_pkw.csv bezirksteil_einwohner_2017.csv; do echo "== $f"; head -3 "$DIR/$f"; done
