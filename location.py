import asyncio
import flet as ft
import flet_geolocator as ftg

def create_geolocator():
    return ftg.Geolocator(configuration=ftg.GeolocatorConfiguration(accuracy=ftg.GeolocatorPositionAccuracy.HIGH, time_limit=ft.Duration(seconds=45)))

async def read_device_position(geolocator, location_lock) -> tuple[tuple[float, float], bool]:
    async with location_lock:
        if not await geolocator.is_location_service_enabled():
            raise RuntimeError("Location is turned off. Enable Location in Android settings.")
        permission = await geolocator.get_permission_status()
        if permission == ftg.GeolocatorPermissionStatus.DENIED:
            permission = await geolocator.request_permission()
        if permission in (
            ftg.GeolocatorPermissionStatus.DENIED,
            ftg.GeolocatorPermissionStatus.DENIED_FOREVER,
        ):
            raise RuntimeError("Allow Navi to access precise location in Android app permissions.")
        try:
            position = await asyncio.wait_for(geolocator.get_current_position(), timeout=55)
            if position is None:
                raise RuntimeError("No current position returned.")
            return (float(position.latitude), float(position.longitude)), False
        except Exception as error:
            try:
                last_position = await asyncio.wait_for(geolocator.get_last_known_position(), timeout=5)
            except Exception:
                last_position = None
            if last_position is None:
                raise RuntimeError(f"No GPS fix. Try outside with Location enabled. {error}") from error
            return (float(last_position.latitude), float(last_position.longitude)), True

