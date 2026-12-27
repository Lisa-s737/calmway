from __future__ import annotations
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse
from typing import Any
from tiles import read_mbtiles_tile

class LocalTileServer:
    """Loopback-only reader for this device's own MBTiles database."""

    def __init__(self) -> None:
        class Handler(BaseHTTPRequestHandler):
            def handle(self):
                try:
                    super().handle()
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    pass

            def do_GET(self) -> None:
                import re

                match = re.fullmatch(r"/tiles/(\d+)/(\d+)/(\d+)\.png", urlparse(self.path).path)
                if not match:
                    self.send_error(404)
                    return
                z, x, y = map(int, match.groups())
                if z > 20 or x >= (1 << z) or y >= (1 << z):
                    self.send_error(404)
                    return
                db_path = getattr(self.server, "db_path", None)
                if not db_path or not Path(db_path).is_file():
                    self.send_error(404)
                    return
                payload = read_mbtiles_tile(Path(db_path), z, x, y)
                if payload is None:
                    self.send_error(404)
                    return
                try:
                    self.send_response(200)
                    self.send_header("Content-Type", "image/png")
                    self.send_header("Content-Length", str(len(payload)))
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    self.wfile.write(payload)
                except (BrokenPipeError, ConnectionResetError):
                    # The map widget often cancels tile requests while panning or zooming.
                    # The client has gone away; this is normal and needs no traceback.
                    return

            def log_message(self, *_args: Any) -> None:
                return

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.db_path: str | None = None
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def activate(self, mbtiles: Path | None) -> None:
        self.httpd.db_path = str(mbtiles.resolve()) if mbtiles else None

    @property
    def url_template(self) -> str:
        return f"http://127.0.0.1:{self.port}/tiles/{{z}}/{{x}}/{{y}}.png"



