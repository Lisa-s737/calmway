from __future__ import annotations
import asyncio, math, io, sqlite3, time
from functools import lru_cache
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any
import httpx
from geoapify import point_in_geometry, _geometry_coordinates, TILE_URL, ATTRIBUTION

ZOOM_LEVEL_CANDIDATES = (7, 10, 13, 16)
MIN_ZOOM = ZOOM_LEVEL_CANDIDATES[0]
MAX_ZOOM = ZOOM_LEVEL_CANDIDATES[-1]
MAX_SYNTHESIZED_ZOOM_GAP = 4
MAX_DISPLAY_ZOOM = MAX_ZOOM + MAX_SYNTHESIZED_ZOOM_GAP
MAX_CITY_TILES = 40_000
TILE_SIZE = 256


TILE_REQUESTS_PER_SECOND = 18.0
TILE_DOWNLOAD_CONCURRENCY = 24
TILE_HTTP_MAX_CONNECTIONS = 32
TILE_RETRY_ATTEMPTS = 5
TILE_WRITE_BATCH = 200
TILE_PROGRESS_EVERY = 100
def tile_x(lon: float, zoom: int) -> int:
    return max(0, min((1 << zoom) - 1, int((lon + 180) / 360 * (1 << zoom))))


def tile_y(lat: float, zoom: int) -> int:
    lat = max(-85.05112878, min(85.05112878, lat))
    value = (1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * (1 << zoom)
    return max(0, min((1 << zoom) - 1, int(value)))


def tile_count_for_bbox(bounds: tuple[float, float, float, float], zoom: int) -> int:
    """Estimate tile count without allocating an enormous coordinate list."""
    west, south, east, north = bounds
    if east < west:
        raise ValueError("City bounds cross the antimeridian; this downloader currently expects east > west.")
    x0, x1 = tile_x(west, zoom), tile_x(east, zoom)
    y0, y1 = tile_y(north, zoom), tile_y(south, zoom)
    return (x1 - x0 + 1) * (abs(y1 - y0) + 1)


def _tile_intersects_geometry(z: int, x: int, y: int, geometry: dict[str, Any]) -> bool:
    n = 1 << z
    west = x / n * 360.0 - 180.0
    east = (x + 1) / n * 360.0 - 180.0

    def latitude(tile_y_value: int) -> float:
        mercator = math.pi * (1 - 2 * tile_y_value / n)
        return math.degrees(math.atan(math.sinh(mercator)))

    north, south = latitude(y), latitude(y + 1)
    center_lon, center_lat = (west + east) / 2, (north + south) / 2
    probes = (
        (center_lon, center_lat), (west, north), (east, north),
        (east, south), (west, south), (center_lon, north),
        (center_lon, south), (west, center_lat), (east, center_lat),
    )
    if any(point_in_geometry(lon, lat, geometry) for lon, lat in probes):
        return True
    return any(west <= lon <= east and south <= lat <= north
               for lon, lat in _geometry_coordinates(geometry))


def tiles_for_bbox(
    bounds: tuple[float, float, float, float],
    zoom_levels: tuple[int, ...] | list[int],
    geometry: dict[str, Any] | None = None,
) -> list[tuple[int, int, int]]:
    west, south, east, north = bounds
    result: list[tuple[int, int, int]] = []
    for z in zoom_levels:
        x0, x1 = tile_x(west, z), tile_x(east, z)
        y0, y1 = tile_y(north, z), tile_y(south, z)
        for y in range(min(y0, y1), max(y0, y1) + 1):
            for x in range(x0, x1 + 1):
                if geometry is None or _tile_intersects_geometry(z, x, y, geometry):
                    result.append((z, x, y))
    return result


def plan_tile_download(
    bounds: tuple[float, float, float, float],
    max_tiles: int = MAX_CITY_TILES,
    geometry: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Prefer street-level zooms; count only tiles intersecting the city polygon."""
    levels = list(ZOOM_LEVEL_CANDIDATES)
    if tile_count_for_bbox(bounds, max(levels)) > max_tiles * 8:
        raise RuntimeError("City boundary is too large to plan safely.")
    counts = {z: len(tiles_for_bbox(bounds, [z], geometry)) for z in levels}
    while len(levels) > 1 and sum(counts[z] for z in levels) > max_tiles:
        levels.pop(0)
    total = sum(counts[z] for z in levels)
    if total > max_tiles:
        raise RuntimeError(
            f"The selected city needs {total:,} tiles even at the highest supported zoom. "
            "Choose a smaller city area."
        )
    return {
        "zoom_levels": levels,
        "tile_count": total,
        "counts_by_zoom": {str(z): counts[z] for z in levels},
        "max_native_zoom": max(levels),
    }


@lru_cache(maxsize=1024)
def _read_exact_mbtiles_tile(db_path: str, mtime_ns: int, z: int, x: int, tms_y: int) -> bytes | None:


    try:
        uri = Path(db_path).resolve().as_uri() + "?mode=ro"
        with sqlite3.connect(uri, uri=True, timeout=5) as conn:
            row = conn.execute(
                "SELECT tile_data FROM tiles WHERE zoom_level=? AND tile_column=? AND tile_row=?",
                (z, x, tms_y),
            ).fetchone()
            return bytes(row[0]) if row else None
    except sqlite3.Error:
        return None


@lru_cache(maxsize=2048)
def _read_or_synthesize_mbtiles_tile(
    db_path: str, mtime_ns: int, z: int, x: int, y: int
) -> bytes | None:
    exact = _read_exact_mbtiles_tile(
        db_path, mtime_ns, z, x, (1 << z) - 1 - y
    )
    if exact is not None:
        return exact


    source: tuple[int, int, int, bytes] | None = None
    for source_z in range(z - 1, max(MIN_ZOOM, z - MAX_SYNTHESIZED_ZOOM_GAP) - 1, -1):
        parent_x = x >> (z - source_z)
        parent_y = y >> (z - source_z)
        parent_tms_y = (1 << source_z) - 1 - parent_y
        payload = _read_exact_mbtiles_tile(
            db_path, mtime_ns, source_z, parent_x, parent_tms_y
        )
        if payload is not None:
            source = (source_z, parent_x, parent_y, payload)
            break
    if source is None:
        return None

    try:
        from PIL import Image

        source_z, _parent_x, _parent_y, payload = source
        factor = 1 << (z - source_z)
        with Image.open(io.BytesIO(payload)) as image:
            image = image.convert("RGBA")
            width, height = image.size
            left = round((x % factor) * width / factor)
            top = round((y % factor) * height / factor)
            right = round(((x % factor) + 1) * width / factor)
            bottom = round(((y % factor) + 1) * height / factor)
            region = image.crop((left, top, right, bottom))
            tile = region.resize(
                (TILE_SIZE, TILE_SIZE),
                resample=Image.Resampling.LANCZOS,
            )
            output = io.BytesIO()
            tile.save(output, format="PNG", optimize=False)
            return output.getvalue()
    except Exception:
        return None


def read_mbtiles_tile(db_path: Path, z: int, x: int, y: int) -> bytes | None:
    """Read an exact XYZ tile or synthesize it from the nearest stored ancestor.

    MBTiles stores TMS rows, while map widgets request XYZ. When a sparse zoom
    level is requested, the parent image is enlarged and the matching 256px
    quadrant is cropped. Synthesized output is cached in memory.
    """
    if z < MIN_ZOOM or z > 22 or x < 0 or y < 0 or x >= (1 << z) or y >= (1 << z):
        return None
    path = Path(db_path)
    try:
        mtime_ns = path.stat().st_mtime_ns
    except OSError:
        return None
    return _read_or_synthesize_mbtiles_tile(str(path.resolve()), mtime_ns, z, x, y)


class _RateLimiter:
    def __init__(self, requests_per_second: float):
        self.interval = 1 / max(0.2, requests_per_second)
        self.lock = asyncio.Lock()
        self.next_at = 0.0

    async def wait(self) -> None:
        async with self.lock:
            now = asyncio.get_running_loop().time()
            delay = max(0.0, self.next_at - now)
            self.next_at = max(now, self.next_at) + self.interval
        if delay:
            await asyncio.sleep(delay)


def _create_mbtiles(path: Path, city_name: str, bounds: tuple[float, float, float, float], zoom_levels: list[int]) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.unlink(missing_ok=True)
    db = sqlite3.connect(path, timeout=30.0)


    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA synchronous=NORMAL")
    db.execute("PRAGMA temp_store=MEMORY")
    db.execute("CREATE TABLE metadata (name TEXT PRIMARY KEY, value TEXT)")
    db.execute("""CREATE TABLE tiles (
        zoom_level INTEGER NOT NULL, tile_column INTEGER NOT NULL, tile_row INTEGER NOT NULL,
        tile_data BLOB NOT NULL, PRIMARY KEY (zoom_level,tile_column,tile_row)
    )""")
    west, south, east, north = bounds
    metadata = {
        "name": city_name, "type": "baselayer", "version": "1", "format": "png",
        "minzoom": str(min(zoom_levels)), "maxzoom": str(max(zoom_levels)),
        "tile_level_set": ",".join(map(str, zoom_levels)),
        "bounds": f"{west},{south},{east},{north}", "attribution": ATTRIBUTION,
    }
    db.executemany("INSERT INTO metadata(name,value) VALUES (?,?)", metadata.items())
    db.commit()
    return db


def _open_resumable_mbtiles(
    destination: Path,
    city_name: str,
    bounds: tuple[float, float, float, float],
    zoom_levels: list[int],
) -> tuple[sqlite3.Connection, Path]:
    """Open a compatible partial MBTiles DB, or create a new one.

    Successful tiles are committed during the download and kept on failure.
    The next user-initiated attempt skips the tiles already present.
    """
    partial = destination.with_name(destination.name + ".part")
    destination.parent.mkdir(parents=True, exist_ok=True)


    if destination.exists() and not partial.exists():
        destination.replace(partial)

    if partial.exists():
        try:
            db = sqlite3.connect(partial, timeout=30.0)
            db.execute("PRAGMA synchronous=NORMAL")
            db.execute("PRAGMA temp_store=MEMORY")
            metadata = dict(db.execute("SELECT name,value FROM metadata"))
            expected_bounds = ",".join(map(str, bounds))
            compatible = (
                metadata.get("name") == city_name
                and metadata.get("tile_level_set") == ",".join(map(str, zoom_levels))
                and metadata.get("bounds") == expected_bounds
            )
            integrity = db.execute("PRAGMA quick_check").fetchone()[0] if compatible else "mismatch"
            if compatible and integrity == "ok":
                return db, partial
            db.close()
        except sqlite3.Error:
            pass
        partial.unlink(missing_ok=True)

    db = _create_mbtiles(partial, city_name, bounds, zoom_levels)
    return db, partial


def _retry_delay(response: httpx.Response | None, attempt: int) -> float:
    """Respect Retry-After when present; otherwise use bounded backoff."""
    if response is not None:
        raw = response.headers.get("Retry-After", "").strip()
        try:
            return min(30.0, max(1.0, float(raw)))
        except ValueError:
            pass
    return min(20.0, 1.0 * (2 ** attempt))


async def _fetch_tile(
    client: httpx.AsyncClient,
    gate: _RateLimiter,
    api_key: str,
    z: int,
    x: int,
    y: int,
) -> bytes:
    url = TILE_URL.format(z=z, x=x, y=y)
    for attempt in range(TILE_RETRY_ATTEMPTS):
        await gate.wait()
        response: httpx.Response | None = None
        try:
            response = await client.get(url, params={"apiKey": api_key})
            if response.status_code in (401, 403):
                raise RuntimeError("Geoapify denied tile access. Check the Map Tiles API permission for this key.")
            if response.status_code == 429:
                if attempt + 1 >= TILE_RETRY_ATTEMPTS:
                    raise RuntimeError(
                        "Geoapify returned HTTP 429 repeatedly. This can mean the account's request-rate or daily quota was reached. "
                        "Already downloaded tiles have been saved; retry later or check your Geoapify plan."
                    )
                await asyncio.sleep(_retry_delay(response, attempt))
                continue
            if response.status_code in (500, 502, 503, 504):
                if attempt + 1 >= TILE_RETRY_ATTEMPTS:
                    response.raise_for_status()
                await asyncio.sleep(_retry_delay(response, attempt))
                continue

            response.raise_for_status()
            payload = response.content
            content_type = response.headers.get("content-type", "")
            if not payload or not (content_type.startswith("image/") or payload.startswith(b"\x89PNG")):
                raise RuntimeError(f"Tile {z}/{x}/{y} did not return a valid image.")
            return payload
        except (httpx.TimeoutException, httpx.TransportError):
            if attempt + 1 >= TILE_RETRY_ATTEMPTS:
                raise
            await asyncio.sleep(_retry_delay(response, attempt))
    raise RuntimeError(f"Unable to download tile {z}/{x}/{y} after retries.")


async def download_map_tiles(
    client: httpx.AsyncClient,
    api_key: str,
    destination: Path,
    city_name: str,
    bounds: tuple[float, float, float, float],
    on_progress: Callable[[int, int], Awaitable[None] | None],
    zoom_levels: list[int] | None = None,
    geometry: dict[str, Any] | None = None,
) -> int:
    plan = plan_tile_download(bounds, geometry=geometry)
    levels = zoom_levels or plan["zoom_levels"]
    estimated = sum(len(tiles_for_bbox(bounds, [z], geometry)) for z in levels)
    if estimated > MAX_CITY_TILES:
        raise RuntimeError(
            f"The selected zoom levels need {estimated:,} tiles, above the {MAX_CITY_TILES:,}-tile safety limit."
        )
    tiles = tiles_for_bbox(bounds, levels, geometry)
    if len(tiles) != estimated:
        raise RuntimeError("Internal tile estimate mismatch; download cancelled safely.")

    db, partial_path = _open_resumable_mbtiles(destination, city_name, bounds, levels)
    gate = _RateLimiter(TILE_REQUESTS_PER_SECOND)
    write_lock = asyncio.Lock()
    index_lock = asyncio.Lock()
    failure_event = asyncio.Event()
    failures: list[BaseException] = []
    completed = 0
    pending_writes = 0

    try:

        existing = {
            (z, x, (1 << z) - 1 - tms_y)
            for z, x, tms_y in db.execute(
                "SELECT zoom_level,tile_column,tile_row FROM tiles"
            ).fetchall()
        }
        missing_tiles = [tile for tile in tiles if tile not in existing]
        completed = len(existing.intersection(set(tiles)))

        async def report_progress(force: bool = False) -> None:
            if force or completed % TILE_PROGRESS_EVERY == 0:
                result = on_progress(completed, len(tiles))
                if asyncio.iscoroutine(result):
                    await result


        await report_progress(force=True)
        if not missing_tiles:
            db.execute("PRAGMA optimize")
            integrity = db.execute("PRAGMA integrity_check").fetchone()[0]
            if integrity != "ok":
                raise RuntimeError(f"Map verification failed ({integrity}).")
            db.close()
            partial_path.replace(destination)
            return len(tiles)

        next_index = 0

        async def worker() -> None:
            nonlocal next_index, completed, pending_writes
            while not failure_event.is_set():
                async with index_lock:
                    if next_index >= len(missing_tiles):
                        return
                    z, x, y = missing_tiles[next_index]
                    next_index += 1
                try:
                    payload = await _fetch_tile(client, gate, api_key, z, x, y)
                    tms_y = (1 << z) - 1 - y
                    should_report = False
                    async with write_lock:
                        db.execute(
                            "INSERT OR REPLACE INTO tiles VALUES (?,?,?,?)",
                            (z, x, tms_y, payload),
                        )
                        completed += 1
                        pending_writes += 1
                        if pending_writes >= TILE_WRITE_BATCH:
                            db.commit()
                            pending_writes = 0
                        should_report = (
                            completed % TILE_PROGRESS_EVERY == 0
                            or completed == len(tiles)
                        )

                    if should_report:
                        await report_progress(force=True)
                except Exception as exc:
                    if not failures:
                        failures.append(exc)
                    failure_event.set()
                    return

        worker_count = min(TILE_DOWNLOAD_CONCURRENCY, len(missing_tiles))
        await asyncio.gather(*(worker() for _ in range(worker_count)))


        db.commit()
        if failures:
            raise failures[0]

        integrity = db.execute("PRAGMA integrity_check").fetchone()[0]
        count = db.execute("SELECT COUNT(*) FROM tiles").fetchone()[0]
        if integrity != "ok" or count != len(tiles):
            raise RuntimeError(f"Map verification failed ({integrity}; {count}/{len(tiles)} tiles).")
        db.execute("PRAGMA optimize")
        db.commit()
        db.close()
        partial_path.replace(destination)
        await report_progress(force=True)
        return len(tiles)
    except BaseException:
        try:
            db.commit()
            db.close()
        except sqlite3.Error:
            pass

        raise


