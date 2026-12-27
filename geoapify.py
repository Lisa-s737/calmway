from __future__ import annotations
import math, re
from typing import Any
import httpx
from storage import slugify

GEOCODE_URL = "https://api.geoapify.com/v1/geocode/search"
REVERSE_GEOCODE_URL = "https://api.geoapify.com/v1/geocode/reverse"
BOUNDARY_URL = "https://api.geoapify.com/v1/boundaries/part-of"
ATTRIBUTION = "Powered by Geoapify · © OpenStreetMap contributors · © OpenMapTiles"
USER_AGENT = f"Navi/2.2.0 (direct user-initiated downloads)"


TILE_HTTP_MAX_CONNECTIONS = 32
TILE_DOWNLOAD_CONCURRENCY = 24
def api_client() -> httpx.AsyncClient:


    limits = httpx.Limits(
        max_connections=TILE_HTTP_MAX_CONNECTIONS,
        max_keepalive_connections=TILE_DOWNLOAD_CONCURRENCY,
        keepalive_expiry=30.0,
    )
    return httpx.AsyncClient(
        timeout=httpx.Timeout(35.0, connect=12.0, pool=12.0),
        limits=limits,
        headers={"User-Agent": USER_AGENT},
        follow_redirects=True,
    )


async def _get_json(client: httpx.AsyncClient, url: str, params: dict[str, Any]) -> dict[str, Any]:
    response = await client.get(url, params=params)
    if response.status_code in (401, 403):
        raise RuntimeError("Geoapify rejected the API key. Check your enabled APIs and key restrictions.")
    if response.status_code == 429:
        raise RuntimeError("Geoapify daily quota or request-rate limit reached. Try later or upgrade your plan.")
    response.raise_for_status()
    data = response.json()
    if data.get("error"):
        raise RuntimeError(str(data["error"]))
    return data


def _geometry_coordinates(geometry: dict[str, Any]) -> list[tuple[float, float]]:
    points: list[tuple[float, float]] = []

    def walk(node: Any) -> None:
        if isinstance(node, (list, tuple)):
            if len(node) >= 2 and isinstance(node[0], (int, float)) and isinstance(node[1], (int, float)):
                points.append((float(node[0]), float(node[1])))
            else:
                for part in node:
                    walk(part)

    walk(geometry.get("coordinates", []))
    return points


def bounds_from_geometry(geometry: dict[str, Any], buffer_m: float = 100) -> tuple[float, float, float, float]:
    points = _geometry_coordinates(geometry)
    if not points:
        raise ValueError("The city boundary API returned no usable polygon coordinates.")
    lons = [p[0] for p in points]
    lats = [p[1] for p in points]
    south, north, west, east = min(lats), max(lats), min(lons), max(lons)
    mid_lat = (south + north) / 2
    lat_pad = buffer_m / 111_320
    lon_pad = buffer_m / max(1, 111_320 * math.cos(math.radians(mid_lat)))
    return (west - lon_pad, max(-85, south - lat_pad), east + lon_pad, min(85, north + lat_pad))


def _bbox_area(bounds: tuple[float, float, float, float]) -> float:
    west, south, east, north = bounds
    return max(0, east - west) * max(0, north - south)


def _normalized_place_name(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "").strip().casefold())


def choose_city_boundary(features: list[dict[str, Any]], target_name: str | None = None) -> dict[str, Any]:
    """Select the actual city polygon from Geoapify's containing-boundaries response.

    Geoapify returns a hierarchy (city, district, region, country). Its documented
    city discriminator is a feature whose name matches its own `city` property.
    Never fall back to a larger region just because it has a usable polygon.
    """
    target = _normalized_place_name(target_name)
    candidates: list[tuple[int, float, dict[str, Any]]] = []

    for feature in features:
        geometry = feature.get("geometry") or {}
        if geometry.get("type") not in ("Polygon", "MultiPolygon"):
            continue

        props = feature.get("properties") or {}
        name = _normalized_place_name(props.get("name"))
        city_name = _normalized_place_name(props.get("city"))
        categories = " ".join(str(item) for item in (props.get("categories") or [])).casefold()
        raw = ((props.get("datasource") or {}).get("raw") or {})
        admin_level = str(raw.get("admin_level") or "").strip()

        if not name:
            continue
        if any(term in categories for term in (
            "country_level", "state_level", "administrative.state",
            "region", "county_level", "administrative.county",
        )):
            continue
        if admin_level in {"2", "3", "4", "5", "6"}:
            continue

        is_city_self_match = bool(city_name and name == city_name)
        is_target_match = bool(target and name == target)
        is_city_category = any(term in categories for term in (
            "city_level", "administrative.city", "municipality",
            "town_level", "administrative.town",
        ))

        # A target name alone is not enough if Geoapify identifies the feature
        # as a district or region. Prefer its explicit city self-match.
        if is_city_self_match and (not target or name == target):
            priority = 500
        elif is_target_match and is_city_category:
            priority = 400
        elif is_target_match and is_city_self_match:
            priority = 500
        elif is_city_self_match and not target:
            priority = 300
        elif is_target_match and admin_level in {"7", "8"}:
            priority = 200
        else:
            continue

        bounds = bounds_from_geometry(geometry, 0)
        area = _bbox_area(bounds)
        candidates.append((priority, area, feature))

    if not candidates:
        wanted = f" matching {target_name!r}" if target_name else ""
        raise RuntimeError(
            "Geoapify did not return a matching city boundary" + wanted +
            ". Navi will not substitute a region or country. Try searching for the city by name."
        )

    candidates.sort(key=lambda item: (-item[0], item[1]))
    return candidates[0][2]


def _boundary_record(feature: dict[str, Any], fallback_name: str = "City", fallback_country: str = "", fallback_center: tuple[float, float] | None = None) -> dict[str, Any]:
    props = feature.get("properties") or {}
    geometry = feature.get("geometry") or {}
    if geometry.get("type") not in ("Polygon", "MultiPolygon"):
        raise RuntimeError("The selected place does not have a usable city boundary.")
    center_lon = props.get("lon")
    center_lat = props.get("lat")
    if center_lon is None or center_lat is None:
        points = _geometry_coordinates(geometry)
        center_lon = sum(p[0] for p in points) / len(points)
        center_lat = sum(p[1] for p in points) / len(points)
    if fallback_center:
        center_lat, center_lon = fallback_center
    return {
        "slug": slugify(str(props.get("name") or props.get("city") or fallback_name)),
        "name": str(props.get("name") or props.get("city") or fallback_name),
        "country": str(props.get("country") or fallback_country or ""),
        "center": [float(center_lon), float(center_lat)],
        "bounds": list(bounds_from_geometry(geometry)),
        "geometry": geometry,
        "place_id": props.get("place_id"),
    }


async def search_cities(client: httpx.AsyncClient, api_key: str, query: str) -> list[dict[str, Any]]:
    data = await _get_json(client, GEOCODE_URL, {
        "text": query, "type": "city", "format": "json", "limit": 8, "apiKey": api_key,
    })
    return data.get("results", [])


async def city_from_search_result(
    client: httpx.AsyncClient,
    api_key: str,
    result: dict[str, Any],
) -> dict[str, Any]:
    params: dict[str, Any] = {
        "geometry": "geometry_1000", "boundaries": "administrative", "apiKey": api_key,
    }


    if result.get("place_id"):
        params["id"] = result["place_id"]
    else:
        params["lat"] = float(result["lat"])
        params["lon"] = float(result["lon"])
    data = await _get_json(client, BOUNDARY_URL, params)
    feature = choose_city_boundary(data.get("features", []), result.get("city") or result.get("name"))
    return _boundary_record(
        feature,
        fallback_name=str(result.get("city") or result.get("name") or "City"),
        fallback_country=str(result.get("country") or ""),
        fallback_center=(float(result["lat"]), float(result["lon"])),
    )


async def city_at_position(client: httpx.AsyncClient, api_key: str, lat: float, lon: float) -> dict[str, Any]:
    reverse = await _get_json(client, REVERSE_GEOCODE_URL, {
        "lat": lat, "lon": lon, "type": "city", "format": "json", "apiKey": api_key,
    })
    results = reverse.get("results", [])
    city_result = next((item for item in results if item.get("city") or item.get("name")), None)
    if city_result:
        return await city_from_search_result(client, api_key, city_result)

    data = await _get_json(client, BOUNDARY_URL, {
        "geometry": "geometry_1000", "boundaries": "administrative", "lat": lat, "lon": lon,
        "apiKey": api_key,
    })
    feature = choose_city_boundary(data.get("features", []))
    return _boundary_record(feature, fallback_name="Detected city", fallback_center=(lat, lon))


def point_in_geometry(lon: float, lat: float, geometry: dict[str, Any]) -> bool:
    """Point-in-polygon check including holes and MultiPolygon boundaries."""
    def in_ring(ring: list[list[float]]) -> bool:
        inside = False
        if len(ring) < 3:
            return False
        j = len(ring) - 1
        for i, point in enumerate(ring):
            xi, yi = float(point[0]), float(point[1])
            xj, yj = float(ring[j][0]), float(ring[j][1])
            crosses = ((yi > lat) != (yj > lat)) and (lon < (xj - xi) * (lat - yi) / ((yj - yi) or 1e-30) + xi)
            if crosses:
                inside = not inside
            j = i
        return inside

    kind = geometry.get("type")
    polygons = [geometry.get("coordinates", [])] if kind == "Polygon" else geometry.get("coordinates", []) if kind == "MultiPolygon" else []
    for polygon in polygons:
        if not polygon or not in_ring(polygon[0]):
            continue
        if not any(in_ring(hole) for hole in polygon[1:]):
            return True
    return False


async def search_address(
    client: httpx.AsyncClient,
    api_key: str,
    query: str,
    city: dict[str, Any],
) -> list[dict[str, Any]]:
    params: dict[str, Any] = {"text": query, "format": "json", "limit": 5, "apiKey": api_key}
    if city.get("place_id"):
        params["filter"] = f"place:{city['place_id']}"
    else:
        west, south, east, north = city["bounds"]
        params["filter"] = f"rect:{west},{south},{east},{north}"
    data = await _get_json(client, GEOCODE_URL, params)
    results = data.get("results", [])
    geometry = city.get("geometry")
    if geometry:
        results = [r for r in results if point_in_geometry(float(r["lon"]), float(r["lat"]), geometry)]
    return results



TILE_URL = "https://maps.geoapify.com/v1/tile/osm-carto/{z}/{x}/{y}.png"
