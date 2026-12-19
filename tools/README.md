# Importing a course from OpenStreetMap (free)

`osm_to_course.py` builds a course file in this repo's JSON format from
OpenStreetMap, using the free public Overpass API. It needs Python 3.9+ and
nothing else.

```sh
# Club with several courses: pick one by its OSM golf:course:name
python3 tools/osm_to_course.py --lat 40.7508 --lon -73.453 --course Black \
  --club "Bethpage State Park - Black Course" --name "Bethpage Black" \
  --city Farmingdale --state "New York" -o bethpage_black_osm.json

# Single-course club: uses the OSM golf course area that contains the point
python3 tools/osm_to_course.py --lat 40.6231 --lon -74.0988 \
  --name "Silver Lake" --radius 1500 -o silver_lake_osm.json
```

What comes from OSM, per hole: number, par, stroke index (when mapped), the
green, tees, fairways, bunkers, water and rough as polygons, a tee position
(start of the hole line) and a flag position (centre of the green).

What OSM doesn't have, so you fill it in by hand: course rating, slope, and
scorecard yardages per tee. `yardage` is measured along the OSM hole line,
which usually starts at the back tee, so it can run longer than the card.
`tee_positions` and `tee_yardages` repeat the same value for blue and white.

Tips:
- If the script says several courses share hole numbers, rerun it with
  `--course` set to one of the names it lists.
- If no holes come back, the course isn't mapped in OSM yet. Anyone can map
  it at openstreetmap.org (tags: `golf=hole` lines tee to green with `ref`
  and `par`, plus `golf=green`, `golf=tee`, `golf=fairway`, `golf=bunker`).
- The public Overpass servers are sometimes busy. The script tries several
  mirrors. You can also run the query at overpass-turbo.eu, export the raw
  JSON and pass it with `--input file.json`.
- Check pars against the real scorecard: OSM is volunteer-mapped.

Data © OpenStreetMap contributors, under the ODbL 1.0. Files made with this
script carry that attribution and must stay under the ODbL.
