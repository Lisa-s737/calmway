# CalmWay

## About the Project
CalmWay is an interdisciplinary pedestrian navigation application designed at the intersection of computer science, urban studies, and sensory-friendly design.
While conventional map services optimize exclusively for minimum travel time—funnelling crowds along noisy, polluted avenues and historic streets—CalmWay prioritizes acoustic comfort, greenery, and architectural preservation. By gently redirecting foot traffic toward parks, residential alleys, and quieter historic lanes, the app protects both pedestrians sensitive to urban noise and fragile historical architecture from excessive wear.

## Pilot User Research (N = 54, Dec 2026)
To validate the core routing logic before deployment, a pilot survey was conducted among 54 respondents:
•	Nearly 70% of pedestrians stated they would willingly choose a calmer, greener walking route even if it takes up to 10 minutes longer than the fastest path.
•	This empirical insight directly informs CalmWay's Quiet routing algorithm, which penalizes major roads while bounding detours within a 40% time/distance threshold.

## Visual Storytelling & Interface
Beyond the routing engine, CalmWay features an original author-illustrated comic tracing a cross-continental journey from Toronto and Saint Petersburg through Istanbul, Abu Dhabi, Kyoto, and Amsterdam. Blending personal storytelling with urban design metaphors, the comic explores acoustic preservation, micromobility, and how algorithmic routing and cultural heritage protection come together to shape calmer cities of tomorrow.

## Future Roadmap
•	Eco-Districts & Green Zones Tab: Dedicated exploration mode highlighting low-emission neighborhoods, botanical spaces, and quiet cultural corridors.
•	Real-Time Crowd & Noise Estimation: Integrating time-of-day pedestrian density heuristics to dynamically adjust quiet route weights.

## Install

Python 3.11 or later:

```sh
python -m pip install .
flet run main.py
flet build apk
```

Install over the previous APK with the same application ID/signing key to keep raster maps and settings. Enter the Geoapify key if prompted.

## Download a city

1. Switch Online and select a city, or tap point A.
2. Tap Download. Existing raster maps do not need to be downloaded again.
3. Navi finds a raw `.osm.pbf` extract at BBBike matching the selected city and covering its bounds plus a 2 km margin. If unavailable, it checks Geofabrik's published geographic index for the smallest covering extract. It asks for confirmation before downloading a regional fallback.
4. One extract is downloaded (400 MiB safety limit), processed on-device, and removed after importing. Only the walkable graph within the city bounding box plus 2 km is stored. The raster download area stays unchanged.
5. Turn Offline, select the downloaded city, and tap A and B. Switch Fast/Quiet to recalculate.

A legacy graph reconstructed from vector tiles is intentionally not accepted. Use the existing Download button or Download raw OSM map in the saved-city menu while Online. Raster images are kept. The old graph is replaced only after the new import finishes successfully.

BBBike offers extracts for more than 200 cities, not every city. Geofabrik fallback can exceed the safety cap or not cover the full bounds. That case reports an error rather than claiming the city has a complete walking map. Raw extracts may be much bigger than the final graph; processing temporarily needs storage and can take several minutes on a phone.

## Logical map

`osm.py` reads raw OSM PBF file blocks in pure Python, including compressed blocks, ordinary/dense nodes, 64-bit IDs, ways, and tags. It does not read Mapbox vector tiles. Two streaming passes import local nodes and connect consecutive original way references. This preserves actual junction IDs and avoids connecting grade-separated crossings merely because the coordinates intersect. There is no guessed topology repair. OSM node barriers, pedestrian access, one-way foot tags and common walking highway classes are considered; no off-network straight-line route is invented.

A* uses great-circle distance and indexed SQLite edges. Connected components allow the router to find nearby compatible snaps rather than arbitrarily selecting an isolated street. Fast minimizes distance, while Quiet penalizes major streets and prefers paths and residential/alley streets, subject to the 40% detour limit. Both modes are walking-only.

Online Fast uses Geoapify's balanced walking route. Online Quiet compares available road-class information and up to three avoidance requests (extra API credits). Online routes do not need a downloaded city.

The city folder holds:
- `city.json`: city information and raster zooms.
- `map.mbtiles`: raster map served from localhost.
- `walking_graph.sqlite3`: original OSM walking network, street names and component index.
- Temporary `.osm.pbf` and `.raw.partial` files during import.

Offline street-name search uses locally indexed OSM way names. House-number search remains online.

## Limitations

This improves topology fidelity but cannot guarantee a route between every pair of points. Missing OSM data, actual isolated paths, barriers, the selected coverage boundary and access restrictions can still prevent a route. The importer does not implement all OSM conditional access rules, turn restrictions, area routing or pedestrian access defaults for every country. Some conservative exclusions can prevent valid routes. Check local signs. Routing can extend through the 2 km margin outside the raster coverage, where imagery may be absent. Provider requests and Android runtime have not been tested with live credentials on a phone.

Data attribution: © OpenStreetMap contributors (ODbL), BBBike/Geofabrik extracts. Map imagery: Powered by Geoapify · © OpenStreetMap contributors · © OpenMapTiles. See the providers' usage requirements and ODbL attribution/redistribution terms.

## Modules

- main.py, ui.py, state.py: application and user interface.
- geoapify.py: Geoapify API, city bounds.
- extracts.py: select and download raw OSM extracts.
- osm.py: raw PBF decoding.
- graph.py: walking graph import, storage and street index.
- routing.py: local A* and online Geoapify routing.
- storage.py, tiles.py, tile_server.py: city files and raster maps.
- location.py: device GPS.

## Test

```sh
python -m unittest discover -s tests -v
```

Synthetic raw OSM files and mocked HTTP exercise long-distance routing, actual node IDs, bridges, distinct crossing IDs, pedestrian barriers, walking directions, quiet mode, raw download and regional consent, online/offline separation, raster storage and the loopback server. No Geoapify key is required.

## Author & Mentorship

Elizaveta Belaia — Project Creator, Concept, UI/UX Design, Quiet-Routing Weight Logic, User Research ((N = 54)), and Visual Storytelling (Blueprint of Us).

Technical Mentor Denis_____ — Technical Mentorship & Software Engineering Support (Python / Flet implementation, on-device A* integration, and mobile packaging).
