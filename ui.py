from __future__ import annotations
import asyncio
from urllib.parse import quote
import flet as ft
import flet_map as fm
import geoapify as geo
import storage
import tiles
from state import AppState
from location import create_geolocator, read_device_position
from tile_server import LocalTileServer
from routing import navigate
from graph import GRAPH_NAME, ready, download_graph, search_streets, in_bounds
from extracts import logical_bounds

def coordinate(point):
    return fm.MapLatitudeLongitude(latitude=point[0], longitude=point[1])

def label(city):
    return ', '.join(filter(None, (city.get('name'), city.get('country'))))

class Navigator:

    def __init__(self, page):
        self.page = page
        self.state = AppState(api_key=storage.load_settings().get('geoapify_api_key', '').strip())
        self.server = LocalTileServer()
        self.gps = create_geolocator()
        self.location_lock = asyncio.Lock()
        self.city_revision = 0
        self.tile_layer = fm.TileLayer(url_template=self.online_url(), user_agent_package_name='navi')
        self.markers = fm.MarkerLayer(markers=[])
        self.lines = fm.PolylineLayer(polylines=[])
        self.map = fm.Map(expand=True, initial_center=coordinate((52, 5)), initial_zoom=11, min_zoom=tiles.MIN_ZOOM, max_zoom=19, on_tap=self.tap, layers=[self.tile_layer, self.lines, self.markers, fm.SimpleAttribution(text=geo.ATTRIBUTION)])
        self.city_button = ft.TextButton(content='City', expand=True, on_click=self.find_city)
        self.download_button = ft.IconButton(icon=ft.Icons.DOWNLOAD, width=40, visible=False, on_click=self.download)
        self.profile_button = ft.TextButton(content='Fast', width=66, on_click=self.change_profile)
        self.mode_button = ft.TextButton(content='Online', width=76, on_click=self.change_mode)
        self.menu_button = ft.IconButton(icon=ft.Icons.MENU, width=44, on_click=self.manager)
        self.locate_button = ft.IconButton(icon=ft.Icons.MY_LOCATION, on_click=self.locate)
        self.search_field = ft.TextField(hint_text='Search', expand=True, border=ft.NoInputBorder(), on_submit=self.search)
        self.notice = ft.Text('', expand=True, size=12)
        self.progress = ft.ProgressBar(value=0)
        self.progress_text = ft.Text('', size=12)
        self.city_rows = ft.Column(scroll=ft.ScrollMode.AUTO, expand=True)
        self.manager_panel = self.panel(ft.Column(expand=True, controls=[ft.Row([ft.Text('Downloaded cities', expand=True, weight=ft.FontWeight.BOLD), ft.IconButton(icon=ft.Icons.CLOSE, on_click=self.close_manager)]), self.city_rows]), top=80, left=10, right=10, bottom=80, visible=False)
        self.notice_panel = self.panel(ft.Row([self.notice, ft.IconButton(icon=ft.Icons.CLOSE, on_click=self.dismiss)]), top=80, left=10, right=10, visible=False)
        self.download_panel = self.panel(ft.Column([self.progress_text, self.progress], tight=True), bottom=72, left=10, right=10, visible=False)

    def panel(self, content, **kwargs):
        return ft.Container(content=content, padding=6, bgcolor=ft.Colors.SURFACE, border_radius=10, shadow=ft.BoxShadow(blur_radius=8, color=ft.Colors.with_opacity(0.16, ft.Colors.BLACK), offset=ft.Offset(0, 2)), **kwargs)

    def mount(self):
        p = self.page
        p.title = 'Navi'
        p.padding = 0
        p.spacing = 0
        p.services.append(self.gps)
        top = self.panel(ft.Row([self.city_button, self.download_button, self.profile_button, self.mode_button, self.menu_button], spacing=0), top=10, left=10, right=10)
        zoom = ft.Container(right=10, top=0, bottom=0, alignment=ft.Alignment.CENTER_RIGHT, content=self.panel(ft.Column([ft.IconButton(icon=ft.Icons.ADD, on_click=self.zoom_in), ft.IconButton(icon=ft.Icons.REMOVE, on_click=self.zoom_out)], tight=True, spacing=0)))
        search = self.panel(ft.Row([self.search_field, ft.IconButton(icon=ft.Icons.SEARCH, on_click=self.search)], spacing=2), bottom=10, left=10, right=10)
        p.add(ft.SafeArea(expand=True, content=ft.Stack(expand=True, controls=[self.map, zoom, self.panel(self.locate_button, right=10, bottom=142), search, self.download_panel, top, self.notice_panel, self.manager_panel])))
        self.refresh()
        if not self.state.api_key:
            self.show_settings()

    def online_url(self):
        return geo.TILE_URL + '?apiKey=' + quote(self.state.api_key, safe='') if self.state.api_key else ''

    def key(self):
        if not self.state.api_key:
            raise RuntimeError('Set a Geoapify API key in City → Settings.')
        return self.state.api_key

    def refresh(self):
        s = self.state
        self.city_button.content = ft.Text(s.city['name'] if s.city else 'City', max_lines=1, overflow=ft.TextOverflow.ELLIPSIS)
        self.profile_button.content = 'Quiet' if s.profile == 'quiet' else 'Fast'
        self.mode_button.content = 'Offline' if s.offline else 'Online'
        self.download_button.visible = bool(s.city and not s.offline and (
            not (storage.CITIES_DIR / s.city['slug'] / 'map.mbtiles').is_file()
            or not ready(storage.CITIES_DIR / s.city['slug'] / GRAPH_NAME)
        ))
        self.download_button.disabled = s.downloading
        self.page.update()

    def message(self, text):
        self.notice.value = str(text)
        self.notice_panel.visible = True
        self.page.update()

    async def dismiss(self, e=None):
        self.notice_panel.visible = False
        self.page.update()

    def render_markers(self):
        s = self.state
        markers = []
        if s.position:
            markers.append(fm.Marker(coordinates=coordinate(s.position), content=ft.Icon(icon=ft.Icons.MY_LOCATION, color=ft.Colors.BLUE, size=28)))
        if s.search_point:
            markers.append(fm.Marker(coordinates=coordinate(s.search_point), content=ft.Icon(icon=ft.Icons.PLACE, color=ft.Colors.DEEP_PURPLE, size=30)))
        for i, p in enumerate(s.points):
            markers.append(fm.Marker(coordinates=coordinate(p), content=ft.Container(width=30, height=30, bgcolor=ft.Colors.GREEN if i == 0 else ft.Colors.RED, border_radius=15, alignment=ft.Alignment.CENTER, content=ft.Text('AB'[i], color=ft.Colors.WHITE))))
        self.markers.markers = markers
        self.page.update()

    def clear_route(self):
        self.state.clear_route()
        self.lines.polylines = []
        self.render_markers()

    async def move(self, p, zoom=14):
        self.page.update()
        await self.map.move_to(destination=coordinate(p), zoom=max(self.map.min_zoom, min(zoom, self.map.max_zoom)))

    async def zoom_in(self, e=None):
        await self.map.zoom_in()

    async def zoom_out(self, e=None):
        await self.map.zoom_out()

    def local_city(self, p):
        lat, lon = p
        return next((c for c in storage.installed_cities() if (not self.state.offline or c.get("has_map")) and c['bounds'][0] <= lon <= c['bounds'][2] and c['bounds'][1] <= lat <= c['bounds'][3] and (not c.get('geometry') or geo.point_in_geometry(lon, lat, c['geometry']))), None)

    async def select_city(self, city, offline=False):
        self.city_revision += 1
        self.state.city = city
        self.state.offline = offline
        self.clear_route()
        self.state.search_point = None
        if offline:
            self.server.activate(storage.CITIES_DIR / city['slug'] / 'map.mbtiles')
            self.tile_layer.url_template = self.server.url_template + '?city=' + quote(city['slug'])
            self.map.min_zoom = city.get('min_zoom', tiles.MIN_ZOOM)
            self.map.max_zoom = city.get('display_max_zoom', 20)
        else:
            self.server.activate(None)
            self.tile_layer.url_template = self.online_url()
            self.map.min_zoom = tiles.MIN_ZOOM
            self.map.max_zoom = 19
        self.render_markers()
        self.refresh()
        await self.move((city['center'][1], city['center'][0]))

    async def change_mode(self, e=None):
        if self.state.offline:
            self.state.offline = False
            self.server.activate(None)
            self.tile_layer.url_template = self.online_url()
            self.map.min_zoom = tiles.MIN_ZOOM
            self.map.max_zoom = 19
            self.clear_route()
            self.refresh()
        else:
            await self.manager()

    async def change_profile(self, e=None):
        self.state.profile = 'quiet' if self.state.profile == 'fast' else 'fast'
        self.state.revision += 1
        self.refresh()
        if len(self.state.points) == 2:
            await self.route()

    async def tap(self, e):
        s = self.state
        p = (float(e.coordinates.latitude), float(e.coordinates.longitude))
        if len(s.points) != 1:
            self.clear_route()
            s.points = [p]
            s.search_point = None
            self.render_markers()
            if s.offline:
                self.message('Point A selected. Tap point B.')
                return
            self.city_revision += 1
            revision = self.city_revision
            s.city = None
            self.refresh()
            try:
                city = self.local_city(p)
                if not city:
                    async with geo.api_client() as client:
                        city = await geo.city_at_position(client, self.key(), *p)
                    city = storage.match_city(city)
                if revision == self.city_revision and (not s.offline) and s.points and (s.points[0] == p):
                    s.city = city
                    self.refresh()
            except Exception as exc:
                if revision == self.city_revision and not s.offline and s.points == [p]:
                    self.message(f'City detection failed: {exc}. You can still select point B.')
        else:
            s.points.append(p)
            s.revision += 1
            self.render_markers()
            await self.route()

    def city_contains(self, city, point):
        if not city:
            return False
        lat,lon = point
        west,south,east,north = city["bounds"]
        return west <= lon <= east and south <= lat <= north and (
            not city.get("geometry") or geo.point_in_geometry(lon,lat,city["geometry"])
        )

    async def confirm_region(self, label):
        decision = asyncio.get_running_loop().create_future()

        async def choose(event, accepted):
            if not decision.done():
                decision.set_result(accepted)
            self.page.pop_dialog()

        async def yes(event):
            await choose(event, True)

        async def no(event):
            await choose(event, False)

        async def dismissed(event):
            if not decision.done():
                decision.set_result(False)

        self.page.show_dialog(ft.AlertDialog(
            modal=True, title=ft.Text("Larger OSM extract required"),
            content=ft.Text(f"{label} is the smallest available covering extract. Up to 400 MB may be downloaded temporarily. Navi will retain only the city walking network and its 2 km buffer."),
            actions=[ft.TextButton(content="Cancel",on_click=no),ft.TextButton(content="Download",on_click=yes)],
            on_dismiss=dismissed))
        return await decision

    async def get_walking_data(self, city):
        directory = storage.CITIES_DIR / city["slug"]
        path = directory / GRAPH_NAME
        if ready(path):
            if not (directory / "city.json").exists():
                storage.save_city_metadata(directory, city)
            return path

        async def progress(stage,done,total):
            self.progress.value = min(1,done/total) if total else None
            self.progress_text.value = f"{stage} · {done/1048576:.1f}/{total/1048576:.1f} MB" if total else stage
            self.page.update()

        async with geo.api_client() as client:
            await download_graph(client,city,path,progress,self.confirm_region)
        if not (directory / "city.json").exists():
            storage.save_city_metadata(directory, city)
        return path

    async def add_walking_data(self, city):
        if self.state.offline:
            self.message("Switch online once to download walking data.")
            return None
        if self.state.downloading:
            self.message("Another download is in progress. Try again when it finishes.")
            return None
        self.state.downloading = True
        self.download_panel.visible = True
        self.refresh()
        try:
            return await self.get_walking_data(city)
        finally:
            self.state.downloading = False
            self.download_panel.visible = False
            self.refresh()

    async def route(self):
        s = self.state
        revision = s.revision
        points = tuple(s.points)
        profile = s.profile
        offline = s.offline
        if len(points) != 2:
            return
        s.route = None
        self.lines.polylines = []
        self.page.update()
        self.message("Calculating walking route locally…" if offline else "Calculating walking route with Geoapify…")
        try:
            path = None
            if offline:
                city = s.city
                if not city or not all(in_bounds(*p,logical_bounds(city)) for p in points):
                    raise RuntimeError("Both points must be inside the downloaded walking area.")
                path = storage.CITIES_DIR / city["slug"] / GRAPH_NAME
                if not ready(path):
                    raise RuntimeError("Switch Online and download the new raw OSM walking map. Your raster tiles will be kept.")
            result = await navigate(*points, profile, offline=offline, graph_path=path,
                                    api_key="" if offline else self.key())
            if revision != s.revision or s.offline != offline:
                return
            s.route = result
            self.lines.polylines = [fm.PolylineMarker(coordinates=[coordinate(p) for p in result["coordinates"]],color=ft.Colors.BLUE,border_color=ft.Colors.WHITE,stroke_width=6,border_stroke_width=2)]
            self.message(f"{profile.title()} · {result['distance_m']/1000:.2f} km · {max(1,round(result['duration_s']/60))} min · {result['provider']}. {result['warning']}")
        except Exception as exc:
            if revision == s.revision and s.offline == offline:
                self.message(f"Route failed: {exc}")

    async def locate(self, e=None):
        if self.locate_button.disabled:
            return
        self.locate_button.disabled = True
        self.message('Finding GPS position…')
        try:
            p, old = await read_device_position(self.gps, self.location_lock)
            self.state.position = p
            self.render_markers()
            if self.state.offline:
                city = self.local_city(p)
                if city and not city.get("has_map"):
                    city = None
                if not city:
                    self.message('Position is outside downloaded cities. Switch online to view it.')
                    return
                if city['slug'] != self.state.city['slug']:
                    await self.select_city(city, True)
            await self.move(p, 16)
            self.message('Last known position' if old else 'GPS position found')
        except Exception as exc:
            self.message(f'GPS error: {exc}')
        finally:
            self.locate_button.disabled = False
            self.page.update()

    async def manager(self, e=None):
        self.notice_panel.visible = False
        self.city_rows.controls.clear()
        for city in storage.installed_cities():

            async def select(event, c=city):
                await self.close_manager()
                await self.select_city(c, bool(c.get("has_map")))
                if not c.get("has_graph"):
                    self.message("Switch Online to download the new raw OSM walking map.")

            async def confirm(event, c=city):
                self.confirm_delete(c)
            async def walking(event, c=city):
                await self.close_manager()
                try:
                    if await self.add_walking_data(c):
                        self.message("Walking data downloaded. Offline routing is ready.")
                except Exception as exc:
                    self.message(f"Walking data download failed: {exc}")
            details = ("Map" if city.get("has_map") else "No raster map") + (" + walking" if city.get("has_graph") else " · no walking data")
            controls = [ft.TextButton(content=label(city), expand=True, on_click=select), ft.TextButton(content="Delete", on_click=confirm)]
            self.city_rows.controls.append(ft.Column([ft.Row(controls),ft.Text(details,size=12)]))
            if not city.get("has_graph"):
                self.city_rows.controls.append(ft.TextButton(content="Download raw OSM map",on_click=walking))
        if not self.city_rows.controls:
            self.city_rows.controls.append(ft.Text('No downloaded cities.'))
        self.manager_panel.visible = True
        self.page.update()

    async def close_manager(self, e=None):
        self.manager_panel.visible = False
        self.page.update()

    def confirm_delete(self, city):
        if self.state.downloading:
            self.notice.value = "Wait for the current download to finish before deleting a city."
            self.manager_panel.visible = False
            self.notice_panel.visible = True
            self.page.update()
            return

        async def cancel(e):
            await self.manager()

        async def delete(e):
            try:
                if self.state.city and self.state.city['slug'] == city['slug']:
                    if self.state.offline:
                        await self.change_mode()
                    self.state.city = None
                    self.clear_route()
                await asyncio.to_thread(storage.delete_installed_city, city['slug'])
                self.refresh()
                await self.manager()
            except Exception as exc:
                await self.close_manager()
                self.message(f'Delete failed: {exc}')
        self.city_rows.controls = [ft.Text('Delete ' + label(city) + '?', weight=ft.FontWeight.BOLD), ft.Text('All downloaded map data for this city will be removed.'), ft.Row([ft.TextButton(content='Cancel', on_click=cancel), ft.TextButton(content='Delete permanently', on_click=delete)], wrap=True)]
        self.page.update()

    def show_settings(self):
        field = ft.TextField(label='Geoapify API key', value=self.state.api_key, password=True, can_reveal_password=True)

        async def save(e):
            self.state.api_key = (field.value or '').strip()
            storage.save_settings({'geoapify_api_key': self.state.api_key})
            self.page.pop_dialog()
            if not self.state.offline:
                self.tile_layer.url_template = self.online_url()
            self.refresh()
        self.page.show_dialog(ft.AlertDialog(modal=True, title=ft.Text('Settings'), content=field, actions=[ft.TextButton(content='Save', on_click=save)]))

    async def find_city(self, e=None):
        field = ft.TextField(hint_text='City name', expand=True)
        rows = ft.Column(scroll=ft.ScrollMode.AUTO, height=220)

        async def settings(event):
            self.page.pop_dialog()
            self.show_settings()

        async def close(event):
            self.page.pop_dialog()

        async def find(event):
            try:
                async with geo.api_client() as client:
                    results = await geo.search_cities(client, self.key(), field.value.strip())
                rows.controls.clear()
                for r in results:

                    async def pick(event, result=r):
                        try:
                            async with geo.api_client() as client:
                                city = await geo.city_from_search_result(client, self.key(), result)
                            city = storage.match_city(city)
                            self.page.pop_dialog()
                            await self.select_city(city)
                        except Exception as exc:
                            rows.controls = [ft.Text(str(exc))]
                            self.page.update()
                    rows.controls.append(ft.TextButton(content=r.get('formatted') or r.get('city') or r.get('name', 'City'), on_click=pick))
                if not results:
                    rows.controls.append(ft.Text('No cities found.'))
            except Exception as exc:
                rows.controls = [ft.Text(str(exc))]
            self.page.update()
        field.on_submit = find
        self.page.show_dialog(ft.AlertDialog(modal=True, title=ft.Text('Find city'), content=ft.Column([ft.Row([field, ft.IconButton(icon=ft.Icons.SEARCH, on_click=find)]), rows], tight=True, width=280), actions=[ft.TextButton(content='Settings', on_click=settings), ft.TextButton(content='Close', on_click=close)]))

    async def search(self, e=None):
        query = (self.search_field.value or '').strip()
        if not query:
            return
        try:
            if self.state.offline:
                if not self.state.city:
                    raise RuntimeError("Choose a downloaded city first.")
                path = storage.CITIES_DIR / self.state.city["slug"] / GRAPH_NAME
                results = await asyncio.to_thread(search_streets, path, query)
            else:
                async with geo.api_client() as client:
                    if self.state.city:
                        results = await geo.search_address(client, self.key(), query, self.state.city)
                    else:
                        results = (await geo._get_json(client, geo.GEOCODE_URL, dict(text=query, format='json', limit=5, apiKey=self.key()))).get('results', [])
            if not results:
                self.message("No offline street found. Try a street name without a house number." if self.state.offline else "No address found.")
                return

            async def close(event):
                self.page.pop_dialog()
            buttons = []
            for result in results:

                async def pick(event, r=result):
                    self.page.pop_dialog()
                    p = (float(r['lat']), float(r['lon']))
                    self.state.search_point = p
                    self.render_markers()
                    await self.move(p, 16)
                buttons.append(ft.TextButton(content=result.get('formatted', query), on_click=pick))
            self.page.show_dialog(ft.AlertDialog(title=ft.Text('Addresses'), content=ft.Column(buttons, tight=True, scroll=ft.ScrollMode.AUTO, height=220), actions=[ft.TextButton(content='Close', on_click=close)]))
        except Exception as exc:
            self.message(f'Search failed: {exc}')

    async def download(self, e=None):
        s = self.state
        city = s.city
        if not city or s.downloading or s.offline:
            return
        final = storage.CITIES_DIR / city['slug']
        staging = storage.CITIES_DIR / f".{city['slug']}.partial"
        if (final / "map.mbtiles").is_file() and ready(final / GRAPH_NAME):
            self.message("City already downloaded.")
            return
        s.downloading = True
        self.download_panel.visible = True
        self.progress.value = 0
        self.progress_text.value = 'Planning download…'
        self.refresh()
        try:
            await self.get_walking_data(city)
            if (final / "map.mbtiles").is_file():
                self.message("Walking data added to your downloaded city.")
                return
            staging.mkdir(parents=True, exist_ok=True)
            plan = await asyncio.to_thread(tiles.plan_tile_download, tuple(city['bounds']), geometry=city.get('geometry'))

            async def progress(done, total):
                self.progress.value = done / max(total, 1)
                self.progress_text.value = f"{city['name']} · {done:,}/{total:,} tiles"
                self.page.update()
            async with geo.api_client() as client:
                count = await tiles.download_map_tiles(client, self.key(), staging / 'map.mbtiles', city['name'], tuple(city['bounds']), progress, zoom_levels=plan['zoom_levels'], geometry=city.get('geometry'))
            info = storage.install_city_package(staging,city,count,plan["zoom_levels"])
            final.mkdir(parents=True,exist_ok=True)
            (staging / "map.mbtiles").replace(final / "map.mbtiles")
            storage.save_city_metadata(final,info)
            (staging / "city.json").unlink(missing_ok=True)
            staging.rmdir()
            self.message("City map and walking data downloaded.")
        except Exception as exc:
            self.message(f'Download paused: {exc}. Retry to resume.')
        finally:
            s.downloading = False
            self.download_panel.visible = False
            self.refresh()
