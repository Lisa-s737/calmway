import io
import tempfile
import unittest
from urllib.request import urlopen
import httpx
from PIL import Image
import geoapify
import storage
import tiles
from tile_server import LocalTileServer

class StorageTests(unittest.IsolatedAsyncioTestCase):
    async def test_download_storage_server_delete(self):
        with tempfile.TemporaryDirectory() as directory:
            storage.configure_storage(directory); storage.ensure_dirs()
            storage.save_settings({'geoapify_api_key':'abc'}); self.assertEqual(storage.load_settings()['geoapify_api_key'],'abc')
            city={'name':'Test','slug':'test','country':'NL','center':[5,52],'bounds':[5,52,5.00001,52.00001]}
            staging=storage.CITIES_DIR/'test'; staging.mkdir()
            image=io.BytesIO(); Image.new('RGB',(256,256),'green').save(image,format='PNG'); payload=image.getvalue()
            def handler(req): return httpx.Response(200,content=payload,headers={'content-type':'image/png'})
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                count=await tiles.download_map_tiles(client,'test',staging/'map.mbtiles','Test',tuple(city['bounds']),lambda a,b:None,zoom_levels=[7])
            self.assertEqual(count,1)
            storage.install_city_package(staging,city,count,[7]); self.assertEqual(len(storage.installed_cities()),1)
            x,y=tiles.tile_x(5,7),tiles.tile_y(52,7)
            self.assertEqual(tiles.read_mbtiles_tile(staging/'map.mbtiles',7,x,y),payload)
            self.assertIsNotNone(tiles.read_mbtiles_tile(staging/'map.mbtiles',8,x*2,y*2))
            server=LocalTileServer(); server.activate(staging/'map.mbtiles')
            try:
                with urlopen(server.url_template.format(z=7,x=x,y=y),timeout=2) as response:
                    self.assertEqual(response.read(),payload)
            finally: server.httpd.shutdown(); server.httpd.server_close()
            storage.delete_installed_city('test'); self.assertFalse(staging.exists())
            self.assertFalse((storage.APP_DIR/'route_cache.sqlite').exists())

    def test_polygon_and_region_rejection(self):
        geometry={'type':'Polygon','coordinates':[[[5,52],[5.01,52],[5.01,52.01],[5,52.01],[5,52]]]}
        city={'geometry':geometry,'properties':{'name':'Test','city':'Test'}}
        region={'geometry':geometry,'properties':{'name':'Region','categories':['region']}}
        self.assertIs(geoapify.choose_city_boundary([region,city],'Test'),city)
        with self.assertRaises(RuntimeError): geoapify.choose_city_boundary([region],'Test')
        self.assertGreater(tiles.plan_tile_download(tuple(geoapify.bounds_from_geometry(geometry)),geometry=geometry)['tile_count'],0)


if __name__=='__main__': unittest.main()
