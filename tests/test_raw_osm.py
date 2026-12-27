import sqlite3
import struct
import tempfile
import unittest
from pathlib import Path
import zlib

import httpx

import extracts
import graph
import routing

CITY={"name":"Test","bounds":[4.99,51.99,5.15,52.03]}
BOUNDS=extracts.logical_bounds(CITY)


def varint(number):
    result=bytearray()
    while number>127:
        result.append((number&127)|128)
        number >>= 7
    result.append(number)
    return bytes(result)


def field(n,v):
    if isinstance(v,int):
        return varint(n<<3)+varint(v)
    return varint(n<<3|2)+varint(len(v))+v


def zig(n):
    return n*2 if n>=0 else -n*2-1


def delta(values):
    previous=0
    data=b""
    for value in values:
        data+=varint(zig(value-previous))
        previous=value
    return data


def block(kind,data):
    blob=field(2,len(data))+field(3,zlib.compress(data))
    header=field(1,kind)+field(3,len(blob))
    return struct.pack(">I",len(header))+header+blob


def fixture(nodes,ways):
    strings=[""]
    def index(s):
        if s not in strings:
            strings.append(s)
        return strings.index(s)
    keys_vals=b""
    for _,_,_,tags in nodes:
        for k,v in tags.items():
            keys_vals+=varint(index(k))+varint(index(v))
        keys_vals+=b"\x00"
    dense=field(1,delta([i for i,*_ in nodes]))+field(8,delta([round(lat*1e7) for _,lat,_,_ in nodes]))+field(9,delta([round(lon*1e7) for _,_,lon,_ in nodes]))+field(10,keys_vals)
    group=field(2,dense)
    for way_id,refs,tags in ways:
        keys=b"".join(varint(index(k)) for k in tags)
        vals=b"".join(varint(index(v)) for v in tags.values())
        group+=field(3,field(1,way_id)+field(2,keys)+field(3,vals)+field(8,delta(refs)))
    data=field(1,b"".join(field(1,s.encode()) for s in strings))+field(2,group)
    return block(b"OSMHeader",field(4,b"OsmSchema-V0.6")+field(4,b"DenseNodes"))+block(b"OSMData",data)


NODES=[(10,52,5,{}),(20,52,5.025,{}),(30,52,5.05,{}),(40,52,5.075,{}),(50,52,5.10,{})]
WAYS=[(1,[10,20],{"highway":"residential","name":"First Street"}),(2,[20,30,40],{"highway":"footway","bridge":"yes"}),(3,[40,50],{"highway":"residential"})]


class RawTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path=Path(self.temp.name)/graph.GRAPH_NAME
        self.source=Path(self.temp.name)/"source.osm.pbf"

    def build(self,nodes=NODES,ways=WAYS):
        self.source.write_bytes(fixture(nodes,ways))
        graph.import_osm(self.source,self.path,BOUNDS,"Test")

    def test_long_route_between_districts(self):
        self.build()
        for profile in ("fast","quiet"):
            route=routing.calculate_route(self.path,(52,5),(52,5.10),profile)
            self.assertGreater(route["distance_m"],6000)
            self.assertEqual(len(route["coordinates"]),5)
        with sqlite3.connect(self.path) as db:
            self.assertEqual({row[0] for row in db.execute("SELECT id FROM nodes")},{10,20,30,40,50})
        self.assertEqual(graph.search_streets(self.path,"first")[0]["formatted"],"First Street (street)")

    def test_ordinary_nodes_separate_blocks_and_large_ids(self):
        strings=field(1,b"")+field(1,b"highway")+field(1,b"residential")
        def node(identity,lat,lon):
            return field(1,zig(identity))+field(8,zig(round(lat*1e7)))+field(9,zig(round(lon*1e7)))
        first=5000000001
        second=5000000002
        data1=field(1,strings)+field(2,field(1,node(first,52,5))+field(1,node(second,52,5.02)))
        way=field(1,100)+field(2,varint(1))+field(3,varint(2))+field(8,delta([first,second]))
        data2=field(1,strings)+field(2,field(3,way))
        self.source.write_bytes(block(b"OSMHeader",field(4,b"OsmSchema-V0.6"))+block(b"OSMData",data2)+block(b"OSMData",data1))
        graph.import_osm(self.source,self.path,BOUNDS,"Test")
        self.assertGreater(routing.calculate_route(self.path,(52,5),(52,5.02),"fast")["distance_m"],1000)

    def test_crossing_without_shared_id_is_disconnected(self):
        self.build(NODES+[(60,52.01,5.05,{}),(70,52,5.05,{}),(80,51.99,5.05,{})],WAYS+[(4,[60,70,80],{"highway":"path"})])
        with self.assertRaisesRegex(RuntimeError,"No connected"):
            routing.calculate_route(self.path,(52,5),(52.01,5.05),"fast")

    def test_private_and_blocked_node(self):
        nodes=NODES.copy()
        nodes[2]=(30,52,5.05,{"barrier":"gate","access":"private"})
        self.build(nodes,WAYS+[(4,[10,50],{"highway":"service","access":"private"})])
        with self.assertRaisesRegex(RuntimeError,"No connected"):
            routing.calculate_route(self.path,(52,5),(52,5.10),"fast")

    def test_quiet_prefers_side_street(self):
        nodes=[(1,52,5,{}),(2,52,5.02,{}),(3,52.001,5,{}),(4,52.001,5.02,{})]
        ways=[(1,[1,2],{"highway":"primary"}),(2,[1,3,4,2],{"highway":"residential"})]
        self.build(nodes,ways)
        fast=routing.calculate_route(self.path,(52,5),(52,5.02),"fast")
        quiet=routing.calculate_route(self.path,(52,5),(52,5.02),"quiet")
        self.assertGreater(quiet["distance_m"],fast["distance_m"])
        self.assertEqual(len(quiet["coordinates"]),4)

    def test_foot_direction(self):
        self.build(NODES,[(1,[10,20,30,40,50],{"highway":"path","oneway:foot":"yes"})])
        routing.calculate_route(self.path,(52,5),(52,5.10),"fast")
        with self.assertRaisesRegex(RuntimeError,"No connected"):
            routing.calculate_route(self.path,(52,5.10),(52,5),"fast")

    def test_legacy_graph_requires_upgrade(self):
        with sqlite3.connect(self.path) as db:
            db.execute("CREATE TABLE metadata(key,value)")
            db.execute("INSERT INTO metadata VALUES ('complete','1')")
        self.assertFalse(graph.ready(self.path))

    async def test_download_one_extract_and_cleanup(self):
        calls=[]
        def handler(request):
            calls.append(str(request.url))
            if request.url.path.endswith("/bbbike/"):
                return httpx.Response(200,text='<a href="Test/">Test/</a>')
            if request.url.path.endswith(".poly"):
                return httpx.Response(200,text="Test\n1\n4 51\n6 51\n6 53\n4 53\nEND\nEND")
            if request.url.path.endswith(".osm.pbf"):
                return httpx.Response(200,content=fixture(NODES,WAYS))
            raise AssertionError(request.url)
        async def progress(*args): pass
        async def confirm(*args): raise AssertionError("City extract should not require regional confirmation")
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            await graph.download_graph(client,CITY,self.path,progress,confirm)
        self.assertTrue(graph.ready(self.path))
        self.assertEqual(len([s for s in calls if s.endswith(".osm.pbf")]),1)
        self.assertEqual(list(self.path.parent.iterdir()),[self.path])

    async def test_regional_confirmation_prevents_download(self):
        calls=[]
        def handler(request):
            calls.append(str(request.url))
            if request.url.path.endswith("/bbbike/"):
                return httpx.Response(200,text="")
            if request.url.path.endswith("index-v1.json"):
                return httpx.Response(200,json={"features":[{"geometry":{"type":"Polygon","coordinates":[[[4,51],[6,51],[6,53],[4,53],[4,51]]]},"properties":{"name":"Region","urls":{"pbf":"https://download.geofabrik.de/region-latest.osm.pbf"}}}]})
            raise AssertionError("Download not approved")
        async def progress(*args): pass
        async def confirm(*args): return False
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            with self.assertRaisesRegex(RuntimeError,"cancelled"):
                await graph.download_graph(client,CITY,self.path,progress,confirm)
        self.assertEqual(len(calls),2)
