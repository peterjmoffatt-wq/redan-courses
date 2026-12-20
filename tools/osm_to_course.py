#!/usr/bin/env python3
"""Build a course JSON file (same layout as the files in this repo) from
OpenStreetMap, for free, using the public Overpass API.

Standard library only. Examples:

  # One course at a club with several courses: filter by OSM golf:course:name
  python3 tools/osm_to_course.py --lat 40.7508 --lon -73.453 \
      --course "Black" --club "Bethpage State Park" --name "Bethpage Black" \
      -o bethpage_black_osm.json

  # A single-course club: the leisure=golf_course area holding the point is used
  python3 tools/osm_to_course.py --lat 40.6232 --lon -74.0999 --name "Silver Lake"

Data is (c) OpenStreetMap contributors, available under the ODbL 1.0:
https://www.openstreetmap.org/copyright

Scorecard data (course rating, slope, per-tee yardages) is not in OSM, so
those fields are left null and the hole yardage is measured along the OSM
hole line from tee to green.
"""
import argparse
import json
import math
import re
import sys
import time
import urllib.parse
import urllib.request

MIRRORS = [
    "https://overpass-api.de/api/interpreter",
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
]

# OSM golf=* value -> polygon type used in this repo's files
POLY_TYPES = {
    "green": "green",
    "tee": "tee",
    "fairway": "fairway",
    "bunker": "bunker",
    "water_hazard": "water",
    "lateral_water_hazard": "water",
    "rough": "rough",
}
FEATURE_MAX_M = 45   # a feature belongs to the nearest hole line within this
GREEN_MAX_M = 80     # a green belongs to the hole whose line ends within this
YARDS_PER_M = 1.0936133


# ---------------------------------------------------------------- Overpass
def overpass(query, tries_per_mirror=2):
    data = urllib.parse.urlencode({"data": query}).encode()
    errors = []
    for url in MIRRORS:
        for attempt in range(tries_per_mirror):
            try:
                req = urllib.request.Request(
                    url, data=data,
                    headers={"User-Agent": "redan-courses-osm-import/1.0"})
                with urllib.request.urlopen(req, timeout=180) as r:
                    body = r.read()
                if body.lstrip()[:1] == b"{":
                    res = json.loads(body)
                    remark = res.get("remark", "")
                    if "error" in remark.lower():
                        errors.append(f"{url}: {remark}")
                    elif not res.get("elements"):
                        errors.append(f"{url}: empty reply")
                    else:
                        return res
                else:
                    errors.append(f"{url}: non-JSON reply (server error)")
            except Exception as e:  # network reset, timeout, HTTP 429/504...
                errors.append(f"{url}: {e}")
            time.sleep(5 * (attempt + 1))
    raise SystemExit("All Overpass servers failed:\n  " + "\n  ".join(errors))


# ---------------------------------------------------------------- geometry
class Proj:
    """Local equirectangular projection to metres around a point."""

    def __init__(self, lat, lon):
        self.lat0, self.lon0 = lat, lon
        self.kx = 111320.0 * math.cos(math.radians(lat))
        self.ky = 110540.0

    def xy(self, p):
        return ((p[1] - self.lon0) * self.kx, (p[0] - self.lat0) * self.ky)


def dist(a, b):
    return math.hypot(a[0] - b[0], a[1] - b[1])


def seg_dist(p, a, b):
    dx, dy = b[0] - a[0], b[1] - a[1]
    L = dx * dx + dy * dy
    t = 0 if L == 0 else max(0, min(1, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / L))
    return dist(p, (a[0] + t * dx, a[1] + t * dy))


def line_dist(p, line):
    return min(seg_dist(p, line[i], line[i + 1]) for i in range(len(line) - 1))


def line_len(line):
    return sum(dist(line[i], line[i + 1]) for i in range(len(line) - 1))


def centroid(ring):
    a = cx = cy = 0.0
    n = len(ring)
    for i in range(n):
        x0, y0 = ring[i]
        x1, y1 = ring[(i + 1) % n]
        c = x0 * y1 - x1 * y0
        a += c
        cx += (x0 + x1) * c
        cy += (y0 + y1) * c
    if abs(a) < 1e-9:
        return (sum(p[0] for p in ring) / n, sum(p[1] for p in ring) / n)
    return (cx / (3 * a), cy / (3 * a))


def latlon_centroid(ring_ll):
    """Centroid of a [lat, lon] ring, returned as (lat, lon). Computed
    relative to the first point: raw degrees lose precision in the shoelace."""
    lat0, lon0 = ring_ll[0]
    c = centroid([(p[1] - lon0, p[0] - lat0) for p in ring_ll])
    return (c[1] + lat0, c[0] + lon0)


def point_in_ring(p, ring):
    x, y = p
    inside = False
    j = len(ring) - 1
    for i in range(len(ring)):
        xi, yi = ring[i]
        xj, yj = ring[j]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi) + xi:
            inside = not inside
        j = i
    return inside


# ---------------------------------------------------------------- OSM parsing
def way_coords(geom):
    return [[round(g["lat"], 7), round(g["lon"], 7)] for g in geom]


def join_rings(parts):
    """Stitch outer member ways of a multipolygon into closed rings."""
    parts = [p[:] for p in parts if len(p) >= 2]
    rings = []
    while parts:
        ring = parts.pop(0)
        changed = True
        while ring[0] != ring[-1] and changed:
            changed = False
            for i, p in enumerate(parts):
                if p[0] == ring[-1]:
                    ring += p[1:]
                elif p[-1] == ring[-1]:
                    ring += p[::-1][1:]
                elif p[-1] == ring[0]:
                    ring = p[:-1] + ring
                elif p[0] == ring[0]:
                    ring = p[::-1][:-1] + ring
                else:
                    continue
                parts.pop(i)
                changed = True
                break
        if len(ring) >= 4:
            rings.append(ring)
    return rings


def element_rings(e):
    if e["type"] == "way" and "geometry" in e:
        c = way_coords(e["geometry"])
        return [c] if len(c) >= 4 and c[0] == c[-1] else []
    if e["type"] == "relation":
        outers = [way_coords(m["geometry"]) for m in e.get("members", [])
                  if m.get("role") in ("outer", "") and "geometry" in m]
        return join_rings(outers)
    return []


def hole_number(v):
    """Hole number from an OSM ref: "7", "Black - 7", "B7" and so on."""
    m = re.search(r"(\d+)\s*$", str(v or ""))
    return int(m.group(1)) if m else None


def to_int(v):
    try:
        return int(str(v).strip())
    except (TypeError, ValueError):
        return None


def pick_by_routing(refs, here):
    """Several courses share hole numbers and OSM doesn't name them. Build one
    chain per candidate hole 1, each time taking the next-numbered hole whose
    tee is nearest the previous green, and keep the chain with the shortest
    walks between holes (plus its distance from the given point)."""
    nums = sorted(refs)
    best, best_score = None, float("inf")
    for first in refs[nums[0]]:
        chain, gaps = {nums[0]: [first]}, 0.0
        prev = first
        for n in nums[1:]:
            nxt = min(refs[n], key=lambda h: dist(prev["xy"][-1], h["xy"][0])
                      if dist(prev["xy"][-1], h["xy"][0]) <= dist(prev["xy"][-1], h["xy"][-1])
                      else dist(prev["xy"][-1], h["xy"][-1]))
            gaps += min(dist(prev["xy"][-1], nxt["xy"][0]),
                        dist(prev["xy"][-1], nxt["xy"][-1]),
                        dist(prev["xy"][0], nxt["xy"][0]))
            chain[n] = [nxt]
            prev = nxt
        near = min(line_dist(here, h[0]["xy"]) for h in chain.values())
        score = gaps + near
        if score < best_score:
            best, best_score = chain, score
    return best


# ---------------------------------------------------------------- main build
def build(args):
    r = args.radius
    dlat = r / 110540.0
    dlon = r / (111320.0 * math.cos(math.radians(args.lat)))
    bbox = f"{args.lat - dlat},{args.lon - dlon},{args.lat + dlat},{args.lon + dlon}"
    q = (f"[out:json][timeout:150][bbox:{bbox}];"
         '(way["golf"];relation["golf"];'
         'way["leisure"="golf_course"];relation["leisure"="golf_course"];);'
         "out geom;")
    if args.input:
        with open(args.input, encoding="utf-8") as f:
            els = json.load(f)["elements"]
    else:
        print(f"Querying Overpass for golf features within {r} m...", file=sys.stderr)
        els = overpass(q)["elements"]
    if args.save_raw:
        with open(args.save_raw, "w", encoding="utf-8") as f:
            json.dump({"elements": els}, f)

    P = Proj(args.lat, args.lon)
    here = P.xy((args.lat, args.lon))

    # All hole lines in the area (other courses' holes are needed too, so a
    # bunker between two courses goes to the right one)
    all_holes = []
    for e in els:
        t = e.get("tags", {})
        if t.get("golf") == "hole" and e["type"] == "way" and len(e.get("geometry", [])) >= 2:
            ll = way_coords(e["geometry"])
            all_holes.append({"id": e["id"], "tags": t, "ll": ll,
                              "xy": [P.xy(p) for p in ll]})
    if not all_holes:
        raise SystemExit("No golf=hole lines mapped in OSM here; this course "
                         "can't be built from OSM yet.")

    # Choose this course's holes
    if args.course:
        key = args.course.lower()
        sel = [h for h in all_holes
               if key in h["tags"].get("golf:course:name", "").lower()
               or key in h["tags"].get("name", "").lower()]
        how = f'holes tagged with course name containing "{args.course}"'
    else:
        areas, near = [], []
        for e in els:
            if e.get("tags", {}).get("leisure") == "golf_course":
                for ring in element_rings(e):
                    xy = [P.xy(p) for p in ring]
                    if point_in_ring(here, xy):
                        areas.append((e, xy))
                    else:
                        near.append((line_dist(here, xy), e, xy))
        if not areas and near:
            # point just outside every course outline (e.g. at the clubhouse):
            # use the nearest outline within 500 m
            d, e, xy = min(near, key=lambda a: a[0])
            if d <= 500:
                areas.append((e, xy))
        if areas:
            # smallest golf_course area containing the point
            def area(xy):
                return abs(sum(xy[i][0] * xy[i - 1][1] - xy[i - 1][0] * xy[i][1]
                               for i in range(len(xy)))) / 2
            e, ring = min(areas, key=lambda a: area(a[1]))
            sel = [h for h in all_holes
                   if any(point_in_ring(q, ring) for q in
                          (h["xy"][0], h["xy"][len(h["xy"]) // 2], h["xy"][-1]))]
            how = f'holes inside golf course area "{e["tags"].get("name", e["id"])}"'
            if len({hole_number(h["tags"].get("ref")) for h in sel}) < 9:
                # outline broken or partial in OSM: fall back to a radius search
                sel = [h for h in all_holes if line_dist(here, h["xy"]) < args.radius * 0.8]
                how = (f"holes within {int(args.radius * 0.8)} m of the point (the OSM "
                       f'outline "{e["tags"].get("name", e["id"])}" held too few holes)')
        else:
            sel = [h for h in all_holes if line_dist(here, h["xy"]) < 1300]
            how = "holes within 1300 m of the point"

    refs = {}
    for h in sel:
        n = hole_number(h["tags"].get("ref"))
        if n is not None:
            refs.setdefault(n, []).append(h)
    dupes = {n: v for n, v in refs.items() if len(v) > 1}
    if dupes:
        names = sorted({h["tags"].get("golf:course:name", "?")
                        for v in dupes.values() for h in v})
        if len(names) > 1 and not args.by_routing:
            raise SystemExit(f"Found duplicate hole numbers using {how}: several "
                             f"courses here. Pass --course with one of: {names}")
        # No course names to tell them apart: follow the routing instead
        refs = pick_by_routing(refs, here)
        how += ", split from neighbouring courses by following green-to-tee routing"
    if not refs:
        raise SystemExit(f"No numbered holes found using {how}.")
    print(f"Using {len(refs)} {how}.", file=sys.stderr)

    holes = []
    sel_ids = {h["id"] for v in refs.values() for h in v}
    for n in sorted(refs):
        holes.append(refs[n][0])

    # Polygon features
    feats = []
    for e in els:
        t = e.get("tags", {})
        ptype = POLY_TYPES.get(t.get("golf"))
        if not ptype:
            continue
        for ring in element_rings(e):
            xy = [P.xy(p) for p in ring]
            feats.append({"type": ptype, "ll": ring, "c": centroid(xy)})

    # Greens: the one nearest each hole line's end (orient lines tee->green)
    greens = [f for f in feats if f["type"] == "green"]
    for h in holes:
        start, end = h["xy"][0], h["xy"][-1]
        if greens:
            ds = min(dist(start, g["c"]) for g in greens)
            de = min(dist(end, g["c"]) for g in greens)
            if ds < de:  # mapped green->tee: reverse
                h["ll"].reverse()
                h["xy"].reverse()
        end = h["xy"][-1]
        best = min(greens, key=lambda g: dist(end, g["c"]), default=None)
        h["green"] = best if best and dist(end, best["c"]) <= GREEN_MAX_M else None
    used_greens = {id(h["green"]) for h in holes if h["green"]}

    # Every other feature: nearest hole line (of any course) within 45 m
    per_hole = {h["id"]: [] for h in holes}
    for f in feats:
        if f["type"] == "green":
            continue
        best, bd = None, FEATURE_MAX_M
        for h in all_holes:
            d = line_dist(f["c"], h["xy"])
            if d < bd:
                best, bd = h, d
        if best is not None and best["id"] in sel_ids:
            per_hole[best["id"]].append(f)

    out_holes = []
    total = 0
    total_par = 0
    order = ["tee", "fairway", "rough", "bunker", "water"]
    for h in holes:
        t = h["tags"]
        yards = round(line_len(h["xy"]) * YARDS_PER_M)
        par = to_int(t.get("par"))
        total += yards
        total_par += par or 0
        polys = sorted(per_hole[h["id"]], key=lambda f: order.index(f["type"]))
        if h["green"]:
            polys.insert(0, h["green"])
        tee = {"lat": h["ll"][0][0], "lng": h["ll"][0][1]}
        # per-tee card yardages, when mapped as dist:<tee colour>=* on the hole
        card = {}
        for k, v in t.items():
            if k.startswith("dist:"):
                m = re.match(r"\s*([\d.]+)\s*(yd|yds|y|m)?\s*$", v)
                if m:
                    val = float(m.group(1))
                    if m.group(2) == "m":
                        val *= YARDS_PER_M
                    card[k[5:]] = round(val)
        if h["green"]:
            c = latlon_centroid(h["green"]["ll"])
            flag = {"lat": round(c[0], 7), "lng": round(c[1], 7)}
        else:
            flag = {"lat": h["ll"][-1][0], "lng": h["ll"][-1][1]}
        out_holes.append({
            "number": hole_number(t.get("ref")),
            "par": par,
            "yardage": yards,
            "handicap": to_int(t.get("handicap") or t.get("handicap:men")),
            "polygons": [{"type": f["type"], "coordinates": f["ll"]} for f in polys],
            "tee_yardages": card or {"blue": yards, "white": yards},
            "tee_positions": {k: dict(tee) for k in (card or {"blue": 0, "white": 0})},
            "flag_position": flag,
        })
        if not h["green"]:
            print(f"  warning: hole {t.get('ref')} has no green mapped nearby",
                  file=sys.stderr)
        if par is None:
            print(f"  warning: hole {t.get('ref')} has no par in OSM", file=sys.stderr)

    club = args.club or args.name
    return {
        "id": args.id,
        "club_name": club,
        "course_name": args.name,
        "location": {"city": args.city, "state": args.state, "country": args.country,
                     "latitude": args.lat, "longitude": args.lon},
        "par": total_par or None,
        "yardage": total,
        "course_rating": None,
        "slope_rating": None,
        "source": "osm",
        "attribution": "© OpenStreetMap contributors, ODbL 1.0",
        "holes": out_holes,
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--lat", type=float, required=True)
    ap.add_argument("--lon", type=float, required=True)
    ap.add_argument("--name", required=True, help="course name for the file")
    ap.add_argument("--club", help="club name (defaults to --name)")
    ap.add_argument("--course", help="match OSM golf:course:name (clubs with several courses)")
    ap.add_argument("--by-routing", action="store_true",
                    help="when courses share hole numbers, split them by routing "
                         "even if OSM names them (default only when it doesn't)")
    ap.add_argument("--radius", type=int, default=2500, help="search radius in metres")
    ap.add_argument("--id", type=int, default=None)
    ap.add_argument("--city")
    ap.add_argument("--state")
    ap.add_argument("--country", default="USA")
    ap.add_argument("--input", help="use a saved Overpass JSON reply instead of querying "
                    "(e.g. exported from overpass-turbo.eu with 'out geom')")
    ap.add_argument("--save-raw", help="also save the raw Overpass reply to this file")
    ap.add_argument("-o", "--output", help="output file (default: stdout)")
    args = ap.parse_args()

    course = build(args)
    text = json.dumps(course, indent=2, ensure_ascii=False)
    if args.output:
        with open(args.output, "w", encoding="utf-8") as f:
            f.write(text + "\n")
        n_poly = sum(len(h["polygons"]) for h in course["holes"])
        print(f"Wrote {args.output}: {len(course['holes'])} holes, par "
              f"{course['par']}, {course['yardage']} yds, {n_poly} polygons",
              file=sys.stderr)
    else:
        print(text)


if __name__ == "__main__":
    main()
