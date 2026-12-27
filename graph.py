from __future__ import annotations

import asyncio
from contextlib import closing
import math
from pathlib import Path
import sqlite3

import osm
from extracts import find_extract, download_extract, logical_bounds

GRAPH_NAME = "walking_graph.sqlite3"
GRAPH_FORMAT = "osm-node-ids-v1"
WEIGHTS = {
    "footway": 1.0, "pedestrian": 1.0, "path": 1.1, "steps": 1.2,
    "living_street": 1.0, "residential": 1.15, "unclassified": 1.25,
    "minor": 1.25, "service": 1.1, "alley": 1.0, "track": 1.3,
    "tertiary": 1.8, "secondary": 3.0, "primary": 4.5, "cycleway": 1.3,
}
ALLOWED = {"yes","designated","permissive","official"}
DENIED = {"no","private","customers","destination","permit","delivery","agricultural","forestry","use_sidepath"}
BLOCKED_BARRIERS = {"wall","fence","hedge","retaining_wall","ditch","block","jersey_barrier","yes"}


def pedestrian_weight(tags):
    highway = tags.get("highway","")
    foot = tags.get("foot","")
    if foot and foot not in ALLOWED:
        return None
    if tags.get("access") in DENIED and foot not in ALLOWED:
        return None
    if highway not in WEIGHTS:
        return None
    if highway == "cycleway" and foot not in ALLOWED:
        return None
    if tags.get("service") == "alley":
        return WEIGHTS["alley"]
    if tags.get("service") in ("driveway","parking_aisle") and foot not in ALLOWED:
        return None
    if tags.get("indoor") == "yes" or tags.get("area") == "yes":
        return None
    return WEIGHTS[highway]


def blocked(tags):
    foot = tags.get("foot","")
    return (foot and foot not in ALLOWED) or (
        foot not in ALLOWED and (
            tags.get("access") in DENIED or tags.get("barrier") in BLOCKED_BARRIERS
            or tags.get("locked") == "yes"
        )
    )


def distance(a,b):
    lat1,lat2 = map(math.radians,(a[0],b[0]))
    dlat = lat2-lat1
    dlon = math.radians(b[1]-a[1])
    h = math.sin(dlat/2)**2 + math.cos(lat1)*math.cos(lat2)*math.sin(dlon/2)**2
    return 12742000*math.asin(min(1,math.sqrt(h)))


def create_database(path):
    db = sqlite3.connect(path)
    db.executescript("""
        CREATE TABLE nodes(id INTEGER PRIMARY KEY,lat REAL NOT NULL,lon REAL NOT NULL,grade TEXT NOT NULL DEFAULT '');
        CREATE TABLE edges(src INTEGER,dst INTEGER,length REAL,weight REAL,PRIMARY KEY(src,dst)) WITHOUT ROWID;
        CREATE INDEX edges_dst ON edges(dst);
        CREATE TABLE segments(a INTEGER,b INTEGER,minlat REAL,maxlat REAL,minlon REAL,maxlon REAL,PRIMARY KEY(a,b)) WITHOUT ROWID;
        CREATE INDEX segments_lat ON segments(minlat,maxlat);
        CREATE TABLE metadata(key TEXT PRIMARY KEY,value TEXT);
        CREATE TABLE street_names(name TEXT,normalized TEXT,lat REAL,lon REAL,PRIMARY KEY(normalized,lat,lon));
        CREATE TABLE components(node INTEGER PRIMARY KEY,component INTEGER NOT NULL);
    """)
    return db


def ready(path):
    if not Path(path).is_file():
        return False
    try:
        with closing(sqlite3.connect(Path(path).resolve().as_uri()+"?mode=ro",uri=True)) as db:
            return dict(db.execute("SELECT key,value FROM metadata WHERE key IN ('complete','format')")) == {"complete":"1","format":GRAPH_FORMAT}
    except sqlite3.Error:
        return False


def in_bounds(lat,lon,bounds):
    west,south,east,north = bounds
    return west <= lon <= east and south <= lat <= north


def load_nodes(db,source,bounds):
    batch = []
    for identity,lat,lon,tags in osm.objects(source,"nodes"):
        if in_bounds(lat,lon,bounds) and not blocked(tags):
            batch.append((identity,lat,lon))
            if len(batch) >= 5000:
                db.executemany("INSERT OR REPLACE INTO nodes(id,lat,lon) VALUES (?,?,?)",batch)
                batch.clear()
    db.executemany("INSERT OR REPLACE INTO nodes(id,lat,lon) VALUES (?,?,?)",batch)
    db.commit()


def node_positions(db,refs):
    result = {}
    for offset in range(0,len(refs),500):
        ids = refs[offset:offset+500]
        params = ",".join("?" for _ in ids)
        result.update((i,(lat,lon)) for i,lat,lon in db.execute(f"SELECT id,lat,lon FROM nodes WHERE id IN ({params})",ids))
    return result


def add_way(db,tags,refs):
    weight = pedestrian_weight(tags)
    if weight is None or len(refs)<2:
        return
    positions = node_positions(db,refs)
    if len(positions)<2:
        return
    direction = tags.get("oneway:foot","")
    forward = direction != "-1" and tags.get("foot:forward") != "no"
    backward = direction not in ("yes","1","true") and tags.get("foot:backward") != "no"
    edges,segments = [],[]
    for a,b in zip(refs,refs[1:]):
        if a == b or a not in positions or b not in positions:
            continue
        pa,pb = positions[a],positions[b]
        length = distance(pa,pb)
        if forward:
            edges.append((a,b,length,weight))
        if backward:
            edges.append((b,a,length,weight))
        if forward or backward:
            segments.append((*sorted((a,b)),min(pa[0],pb[0]),max(pa[0],pb[0]),min(pa[1],pb[1]),max(pa[1],pb[1])))
    db.executemany("INSERT INTO edges VALUES (?,?,?,?) ON CONFLICT(src,dst) DO UPDATE SET weight=max(weight,excluded.weight)",edges)
    db.executemany("INSERT OR IGNORE INTO segments VALUES (?,?,?,?,?,?)",segments)
    name = tags.get("name")
    if name and edges:
        point = positions[edges[len(edges)//2][0]]
        db.execute("INSERT OR IGNORE INTO street_names VALUES (?,?,?,?)",(name,name.casefold(),*point))


def components(db):
    parent = {n:n for n, in db.execute("SELECT id FROM nodes")}
    sizes = dict.fromkeys(parent,1)
    def root(n):
        while parent[n]!=n:
            parent[n]=parent[parent[n]]
            n=parent[n]
        return n
    for a,b in db.execute("SELECT src,dst FROM edges"):
        a,b = root(a),root(b)
        if a!=b:
            if sizes[a]<sizes[b]:
                a,b=b,a
            parent[b]=a
            sizes[a]+=sizes[b]
    db.executemany("INSERT INTO components VALUES (?,?)",((n,root(n)) for n in parent))


def import_osm(source,path,bounds,provider):
    with closing(create_database(path)) as db:
        load_nodes(db,source,bounds)
        for count,(_,tags,refs) in enumerate(osm.objects(source,"ways"),1):
            add_way(db,tags,refs)
            if count % 10000 == 0:
                db.commit()
        if not db.execute("SELECT 1 FROM edges LIMIT 1").fetchone():
            raise RuntimeError("The raw OSM extract has no usable walking streets in this city.")
        db.execute("DELETE FROM nodes WHERE id NOT IN (SELECT src FROM edges) AND id NOT IN (SELECT dst FROM edges)")
        components(db)
        db.executemany("INSERT INTO metadata VALUES (?,?)",(
            ("format",GRAPH_FORMAT),("complete","1"),("source",provider),
            ("bounds",",".join(map(str,bounds))),
        ))
        db.commit()
        db.execute("VACUUM")


def search_streets(path,query):
    if not ready(path):
        raise RuntimeError("Download the raw OSM walking map first.")
    with closing(sqlite3.connect(Path(path).resolve().as_uri()+"?mode=ro",uri=True)) as db:
        rows=db.execute("SELECT name,lat,lon FROM street_names WHERE instr(normalized,?)>0 GROUP BY normalized ORDER BY length(normalized) LIMIT 12",(query.strip().casefold(),))
        return [{"formatted":name+" (street)","lat":lat,"lon":lon} for name,lat,lon in rows]


async def download_graph(client,city,path,progress,confirm_region):
    if ready(path):
        return
    await progress("Finding raw OSM extract",0,0)
    extract = await find_extract(client,city)
    if extract.regional and not await confirm_region(extract.label):
        raise RuntimeError("Regional OSM download cancelled.")
    path.parent.mkdir(parents=True,exist_ok=True)
    source = path.with_suffix(".osm.pbf")
    partial = path.with_suffix(".raw.partial")
    partial.unlink(missing_ok=True)
    source.unlink(missing_ok=True)
    try:
        await download_extract(client,extract,source,progress)
        await progress("Building connected walking graph",0,0)
        await asyncio.to_thread(import_osm,source,partial,logical_bounds(city),extract.label)
        partial.replace(path)
        path.with_suffix(".partial").unlink(missing_ok=True)
    finally:
        source.unlink(missing_ok=True)
        partial.unlink(missing_ok=True)
