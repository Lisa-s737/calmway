from __future__ import annotations
import hashlib, json, os, re, shutil, time
from pathlib import Path
from typing import Any

APP_DIR = Path.home() / ".navi"
CITIES_DIR = APP_DIR / "cities"
SETTINGS_FILE = APP_DIR / "settings.json"


def configure_storage(directory: str | Path) -> None:
    global APP_DIR, CITIES_DIR, SETTINGS_FILE
    APP_DIR = Path(directory) / ".navi"
    CITIES_DIR = APP_DIR / "cities"
    SETTINGS_FILE = APP_DIR / "settings.json"


def ensure_dirs() -> None:
    CITIES_DIR.mkdir(parents=True, exist_ok=True)


def load_settings() -> dict[str, Any]:
    ensure_dirs()
    try:
        return json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"geoapify_api_key": os.getenv("GEOAPIFY_API_KEY", "")}


def save_settings(settings: dict[str, Any]) -> None:
    ensure_dirs()
    tmp = SETTINGS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(settings, indent=2), encoding="utf-8")
    tmp.replace(SETTINGS_FILE)


def slugify(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.casefold()).strip("-")
    return slug[:64] or "city"


def installed_cities() -> list[dict[str, Any]]:
    from graph import GRAPH_NAME, ready
    ensure_dirs()
    cities: list[dict[str, Any]] = []
    for folder in CITIES_DIR.iterdir():
        if folder.name.startswith("."):
            continue
        info_file = folder / "city.json"
        map_file = folder / "map.mbtiles"
        if not folder.is_dir() or not info_file.is_file():
            continue
        has_map = map_file.is_file()
        has_graph = ready(folder / GRAPH_NAME)
        if not (has_map or has_graph or (folder / GRAPH_NAME).is_file()):
            continue
        try:
            info = json.loads(info_file.read_text(encoding="utf-8"))
            info["slug"] = folder.name
            info["has_map"] = has_map
            info["has_graph"] = has_graph
            cities.append(info)
        except (OSError, json.JSONDecodeError):
            continue
    return sorted(cities, key=lambda item: str(item.get("name", "")).casefold())



def match_city(city):
    for saved in installed_cities():
        if city.get("place_id") and city["place_id"] == saved.get("place_id"):
            return saved
        if city.get("name") == saved.get("name") and city.get("country") == saved.get("country"):
            lon,lat = city["center"]
            west,south,east,north = saved["bounds"]
            if west <= lon <= east and south <= lat <= north:
                return saved
    city = dict(city)
    identity = str(city.get("place_id") or city["bounds"])
    city["slug"] = slugify(city["name"]) + "-" + hashlib.sha256(identity.encode()).hexdigest()[:10]
    return city


def delete_installed_city(slug: str) -> None:
    """Permanently remove a downloaded city's complete on-device data folder."""
    ensure_dirs()
    if not slug or slug in {".", ".."} or Path(slug).name != slug:
        raise ValueError("Invalid city identifier.")
    city_dir = (CITIES_DIR / slug).resolve()
    cities_root = CITIES_DIR.resolve()
    if city_dir.parent != cities_root:
        raise ValueError("Invalid city storage path.")
    if not city_dir.exists():
        raise FileNotFoundError(f"Downloaded city {slug!r} was not found.")
    if not city_dir.is_dir():
        raise RuntimeError("City storage entry is not a directory.")
    shutil.rmtree(city_dir)
    partial = CITIES_DIR / f".{slug}.partial"
    if partial.is_dir():
        shutil.rmtree(partial)


def save_city_metadata(directory, city):
    directory.mkdir(parents=True, exist_ok=True)
    metadata = directory / "city.json"
    temporary = directory / "city.json.tmp"
    temporary.write_text(json.dumps(city, ensure_ascii=False), encoding="utf-8")
    temporary.replace(metadata)


def install_city_package(
    staging: Path,
    city: dict[str, Any],
    tile_count: int,
    zoom_levels: list[int],
) -> dict[str, Any]:
    native_max_zoom = max(zoom_levels)
    info = {
        **city,
        "slug": city.get("slug") or slugify(city["name"]),
        "min_zoom": min(zoom_levels),
        "max_zoom": native_max_zoom,
        "display_max_zoom": min(20, native_max_zoom + 4),
        "zoom_levels": zoom_levels,
        "tile_count": tile_count,
        "map_attribution": "Powered by Geoapify · © OpenStreetMap contributors · © OpenMapTiles",
        "data_attribution": "© OpenStreetMap contributors",
        "routing_provider": "Geoapify online; on-device A* offline",
        "downloaded_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    (staging / "city.json").write_text(json.dumps(info, ensure_ascii=False), encoding="utf-8")
    return info
