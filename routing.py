from __future__ import annotations

import asyncio
import heapq
import math
import sqlite3
from contextlib import closing
from itertools import chain

import httpx
import geoapify
from graph import distance, ready, WEIGHTS

MAX_SNAP_METERS = 150
MAX_DETOUR = 1.4
WALK_SPEED = 1.3


def project(point, a, b):
    scale = math.cos(math.radians(point[0]))
    dx, dy = (b[1]-a[1])*scale, b[0]-a[0]
    px, py = (point[1]-a[1])*scale, point[0]-a[0]
    fraction = max(0,min(1,(px*dx+py*dy)/(dx*dx+dy*dy))) if dx or dy else 0
    if fraction < 1e-10:
        return 0,a
    if fraction > 1-1e-10:
        return 1,b
    return fraction, (a[0]+fraction*(b[0]-a[0]),a[1]+fraction*(b[1]-a[1]))


def snap_candidates(db, point):
    lat, lon = point
    lat_delta = MAX_SNAP_METERS / 111000
    lon_delta = lat_delta / max(.01, math.cos(math.radians(lat)))
    rows = db.execute("""
        SELECT s.a,s.b,a.lat,a.lon,b.lat,b.lon,a.grade,c.component FROM segments s
        JOIN nodes a ON a.id=s.a JOIN nodes b ON b.id=s.b
        JOIN components c ON c.node=a.id
        WHERE s.minlat<=? AND s.maxlat>=? AND s.minlon<=? AND s.maxlon>=?
    """, (lat+lat_delta,lat-lat_delta,lon+lon_delta,lon-lon_delta))
    candidates = []
    for a,b,alat,alon,blat,blon,grade,component in rows:
        first,second = (alat,alon),(blat,blon)
        fraction,position = project(point,first,second)
        error = distance(point,position)
        if error < MAX_SNAP_METERS:
            candidates.append((error,grade,component,(a,b,first,second,fraction,position)))
    if not candidates:
        raise RuntimeError("Tap closer to a downloaded walkable street or footpath.")
    candidates.sort(key=lambda candidate: candidate[0])
    closest = candidates[0]
    nearby = [c for c in candidates if c[1] == closest[1] and c[0] <= closest[0]+15]
    unique = {}
    for c in nearby:
        unique.setdefault(c[2],c)
    return list(unique.values())


def connected_snaps(db, start, finish):
    starts, finishes = snap_candidates(db,start), snap_candidates(db,finish)
    pairs = [(a[0]+b[0],a,b) for a in starts for b in finishes if a[2] == b[2]]
    if not pairs:
        raise RuntimeError("No connected walking route in this downloaded map. Try tapping directly on nearby streets.")
    return sorted(pairs,key=lambda pair: pair[0])[:4]


def endpoint_links(db, start, finish):
    links = {}
    def connect(a,b,first,second,weight):
        links.setdefault(a,[]).append((b,distance(first,second),weight,*second))

    def weight(a,b):
        row = db.execute("SELECT weight FROM edges WHERE src=? AND dst=?",(a,b)).fetchone()
        return row[0] if row else None

    sa,sb,pa,pb,sf,sp = start
    ta,tb,qa,qb,tf,tp = finish
    if (w := weight(sa,sb)) is not None:
        connect(-1,sb,sp,pb,w)
    if (w := weight(sb,sa)) is not None:
        connect(-1,sa,sp,pa,w)
    if (w := weight(ta,tb)) is not None:
        connect(ta,-2,qa,tp,w)
    if (w := weight(tb,ta)) is not None:
        connect(tb,-2,qb,tp,w)
    if sf == 0:
        connect(-1,sa,sp,pa,1)
    if sf == 1:
        connect(-1,sb,sp,pb,1)
    if tf == 0:
        connect(ta,-2,qa,tp,1)
    if tf == 1:
        connect(tb,-2,qb,tp,1)
    if (sa,sb) == (ta,tb):
        w = weight(sa,sb) if tf >= sf else weight(sb,sa)
        if w is not None:
            connect(-1,-2,sp,tp,w)
    return links


def astar(db, start, target, links, quiet=False):
    target_id = target[0]
    queue = [(distance(start[1:],target[1:]),0,start[0])]
    costs = {start[0]: 0.0}
    parents = {start[0]: None}
    travelled = {start[0]: 0.0}
    positions = {start[0]: start[1:]}
    while queue:
        _, cost, node = heapq.heappop(queue)
        if cost != costs[node]:
            continue
        if node == target_id:
            path = []
            current = node
            while current is not None:
                position = positions[current]
                if not path or position != path[-1]:
                    path.append(position)
                current = parents[current]
            return path[::-1], travelled[node]
        neighbors = db.execute("""
            SELECT e.dst,e.length,e.weight,n.lat,n.lon FROM edges e
            JOIN nodes n ON n.id=e.dst WHERE e.src=?
        """, (node,))
        for neighbor, length, weight, lat, lon in chain(neighbors,links.get(node,())):
            new_cost = cost + length * (weight if quiet else 1)
            if new_cost >= costs.get(neighbor, math.inf):
                continue
            position = (lat,lon)
            costs[neighbor] = new_cost
            parents[neighbor] = node
            travelled[neighbor] = travelled[node] + length
            positions[neighbor] = position
            heapq.heappush(queue, (new_cost + distance(position,target[1:]),new_cost,neighbor))
    raise RuntimeError("No connected walking route in this downloaded map.")


def calculate_route(path, start, finish, profile):
    if not ready(path):
        raise RuntimeError("Download the raw OSM walking map for this city first.")
    if profile not in ("fast","quiet"):
        raise ValueError("Unknown walking profile")
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True)) as db:
        pairs = connected_snaps(db,start,finish)
        for _, first, last in pairs:
            a,b = first[-1],last[-1]
            links = endpoint_links(db,a,b)
            origin, target = (-1,*a[-1]),(-2,*b[-1])
            try:
                coordinates, length = astar(db,origin,target,links)
                break
            except RuntimeError:
                continue
        else:
            raise RuntimeError("No connected walking route in this downloaded map.")
        warning = "OSM walking route; obey local signs."
        if first[0] > 10 or last[0] > 10:
            warning += " Endpoints snapped to nearby streets."
        if profile == "quiet":
            quiet_coordinates, quiet_length = astar(db,origin,target,links,quiet=True)
            if quiet_length <= length * MAX_DETOUR:
                coordinates,length = quiet_coordinates,quiet_length
            else:
                warning += " Quiet detour exceeds 40%; showing fast route."
        if len(coordinates)<2:
            raise RuntimeError("Both taps snap to the same point.")
        return dict(coordinates=coordinates,distance_m=length,duration_s=length/WALK_SPEED,
                    profile=profile,mode="walk",warning=warning)


ROUTING_URL = "https://api.geoapify.com/v1/routing"
ONLINE_WEIGHTS = {**WEIGHTS, "service_other": 1.1, "trunk": 5.0, "motorway": 5.0}


def route_geometry(feature):
    geometry = feature.get("geometry") or {}
    coordinates = geometry.get("coordinates") or []
    if geometry.get("type") == "LineString":
        return [coordinates]
    if geometry.get("type") == "MultiLineString":
        return coordinates
    raise RuntimeError("Geoapify returned unsupported route geometry.")


def route_points(feature):
    points = []
    for line in route_geometry(feature):
        for lon, lat, *_ in line:
            point = (float(lat), float(lon))
            if not points or points[-1] != point:
                points.append(point)
    if len(points) < 2:
        raise RuntimeError("Geoapify returned an empty walking route.")
    return points


def road_sections(feature):
    lines = route_geometry(feature)
    legs = feature.get("properties", {}).get("legs", [])
    for line, leg in zip(lines, legs):
        for step in leg.get("steps", []):
            length = max(0.0, float(step.get("distance") or 0))
            road = step.get("road_class")
            weight = ONLINE_WEIGHTS.get(road, 1.5)
            if road == "service_other" and step.get("surface") == "path":
                weight = 1.0
            point = None
            first, last = step.get("from_index"), step.get("to_index")
            if isinstance(first, int) and isinstance(last, int) and 0 <= first < last < len(line):
                index = (first + last - 1) // 2
                a, b = line[index], line[index + 1]
                point = ((a[1] + b[1]) / 2, (a[0] + b[0]) / 2)
            yield length, weight, point, road in ONLINE_WEIGHTS


def quiet_score(feature):
    length = float(feature["properties"]["distance"])
    sections = list(road_sections(feature))
    classified = sum(meters for meters, _, _, known in sections if known)
    covered = sum(meters for meters, _, _, _ in sections)
    if length <= 0 or classified < 0.8 * length or covered > 1.1 * length:
        return None
    return sum(meters * weight for meters, weight, _, _ in sections) + max(0, length - covered) * 1.5


async def request_online_route(client, api_key, start, finish, detailed=False, avoid=()):
    params = {
        "waypoints": f"{start[0]},{start[1]}|{finish[0]},{finish[1]}",
        "mode": "walk",
        "type": "balanced",
        "units": "metric",
        "format": "geojson",
        "apiKey": api_key,
    }
    if detailed:
        params["details"] = "route_details"
    if avoid:
        params["avoid"] = "|".join(f"location:{lat:.7f},{lon:.7f}" for lat, lon in avoid)
    try:
        payload = await geoapify._get_json(client, ROUTING_URL, params)
    except httpx.HTTPStatusError as exc:
        raise RuntimeError(f"Geoapify routing failed (HTTP {exc.response.status_code}).") from exc
    except httpx.RequestError as exc:
        raise RuntimeError("Cannot reach Geoapify. Check your connection or switch Offline.") from exc
    features = payload.get("features") or []
    if not features:
        raise RuntimeError("Geoapify found no walking route.")
    feature = features[0]
    route_points(feature)
    return feature


async def calculate_geoapify_route(client, api_key, start, finish, profile):
    if profile not in ("fast", "quiet"):
        raise ValueError("Unknown walking profile")
    base = await request_online_route(client, api_key, start, finish, detailed=profile == "quiet")
    selected = base
    warning = ""
    if profile == "quiet":
        baseline_score = quiet_score(base)
        if baseline_score is None:
            warning = "Road classification unavailable; showing the standard walking route."
        else:
            busy_points = sorted(
                ((meters * (weight - 1), point)
                 for meters, weight, point, known in road_sections(base)
                 if known and weight >= 1.6 and meters >= 20 and point
                 and distance(start, point) > 20 and distance(finish, point) > 20),
                reverse=True,
            )
            points = list(dict.fromkeys(point for _, point in busy_points))[:3]
            if points:
                requests = [points[:1]] if len(points) == 1 else [points[:1], points[1:2], points]
                alternatives = await asyncio.gather(
                    *(request_online_route(client, api_key, start, finish, detailed=True, avoid=avoid)
                      for avoid in requests),
                    return_exceptions=True,
                )
                best_score = baseline_score
                limit = float(base["properties"]["distance"]) * MAX_DETOUR
                for candidate in alternatives:
                    if isinstance(candidate, BaseException):
                        continue
                    candidate_score = quiet_score(candidate)
                    if candidate_score is not None and float(candidate["properties"]["distance"]) <= limit and candidate_score < best_score:
                        selected, best_score = candidate, candidate_score
                if selected is base:
                    warning = "No quieter alternative found within the 40% detour limit."
                if any(isinstance(candidate, BaseException) for candidate in alternatives):
                    warning = (warning + " Some quiet alternatives were unavailable.").strip()
            else:
                warning = "No avoidable busy-road sections identified."
    props = selected["properties"]
    return dict(coordinates=route_points(selected), distance_m=float(props["distance"]),
                duration_s=float(props["time"]), profile=profile, mode="walk",
                warning=warning, provider="Geoapify")


async def navigate(start, finish, profile, *, offline, graph_path=None, api_key=""):
    if offline:
        if graph_path is None:
            raise RuntimeError("Download the raw OSM walking map for this city first.")
        result = await asyncio.to_thread(calculate_route, graph_path, start, finish, profile)
        result["provider"] = "On-device A*"
        return result
    if not api_key:
        raise RuntimeError("Set a Geoapify API key in City → Settings.")
    async with geoapify.api_client() as client:
        return await calculate_geoapify_route(client, api_key, start, finish, profile)
