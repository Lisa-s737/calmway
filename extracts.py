from dataclasses import dataclass
from html.parser import HTMLParser
import math
from urllib.parse import quote, unquote, urlparse
import unicodedata

import geoapify
import httpx

BBBIKE = "https://download.bbbike.org/osm/bbbike/"
GEOFABRIK = "https://download.geofabrik.de/index-v1.json"
MAX_BYTES = 400 * 1024 * 1024


@dataclass(frozen=True)
class Extract:
    url: str
    label: str
    regional: bool


def normalize(name):
    return "".join(c for c in unicodedata.normalize("NFKD",name).casefold() if c.isascii() and c.isalnum())


def logical_bounds(city, margin=2000):
    west,south,east,north = city["bounds"]
    latitude = (south+north)/2
    dy = margin/111320
    dx = dy/max(.05,math.cos(math.radians(latitude)))
    return west-dx,south-dy,east+dx,north+dy


def polygon(text):
    rings = []
    ring = []
    for line in text.splitlines()[1:]:
        parts = line.split()
        if len(parts) == 2:
            ring.append([float(parts[0]),float(parts[1])])
        elif parts == ["END"] and ring:
            rings.append(ring+[ring[0]] if ring[0] != ring[-1] else ring)
            ring = []
    return {"type":"Polygon","coordinates":rings}


def covers(geometry,bounds):
    west,south,east,north = bounds
    return all(geoapify.point_in_geometry(lon,lat,geometry) for lon in (west,(west+east)/2,east) for lat in (south,(south+north)/2,north))


class CityLinks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.names = []
    def handle_starttag(self,tag,attrs):
        href = dict(attrs).get("href","")
        if tag == "a" and href.endswith("/") and "/" not in href[:-1] and href not in ("../","./"):
            self.names.append(unquote(href[:-1]))


async def find_extract(client,city):
    bounds = logical_bounds(city)
    wanted = normalize(city["name"])
    try:
        index = await client.get(BBBIKE)
        index.raise_for_status()
        links = CityLinks()
        links.feed(index.text)
        for name in links.names:
            if normalize(name) != wanted:
                continue
            escaped = quote(name,safe="")
            base = BBBIKE+escaped+"/"+escaped
            boundary = await client.get(base+".poly")
            if boundary.status_code == 200 and covers(polygon(boundary.text),bounds):
                return Extract(base+".osm.pbf","BBBike · "+name,False)
    except (ValueError,OSError,httpx.HTTPError):
        pass
    response = await client.get(GEOFABRIK)
    response.raise_for_status()
    candidates = []
    for feature in response.json()["features"]:
        geometry = feature.get("geometry")
        props = feature.get("properties",{})
        url = props.get("urls",{}).get("pbf","")
        if not geometry or urlparse(url).hostname != "download.geofabrik.de" or not covers(geometry,bounds):
            continue
        west,south,east,north = geoapify.bounds_from_geometry(geometry,buffer_m=0)
        candidates.append(((east-west)*(north-south),Extract(url,"Geofabrik · "+props["name"],True)))
    if not candidates:
        raise RuntimeError("No complete raw OSM extract covers this city and its surroundings.")
    return min(candidates,key=lambda candidate:candidate[0])[1]


async def download_extract(client,extract,path,progress):
    done = reported = 0
    async with client.stream("GET",extract.url) as response:
        response.raise_for_status()
        total = int(response.headers.get("content-length") or 0)
        if total > MAX_BYTES:
            raise RuntimeError("The available OSM extract exceeds the 400 MB download limit.")
        with path.open("wb") as file:
            await progress("Downloading raw OSM",0,total)
            async for chunk in response.aiter_bytes(256*1024):
                done += len(chunk)
                if done > MAX_BYTES:
                    raise RuntimeError("The OSM extract exceeded the 400 MB download limit.")
                file.write(chunk)
                if done-reported >= 2*1024*1024:
                    await progress("Downloading raw OSM",done,total)
                    reported=done
        await progress("Downloading raw OSM",done,total or done)
        if total and done != total:
            raise RuntimeError("The OSM download is incomplete.")
