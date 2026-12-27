from dataclasses import dataclass, field
from typing import Any

Point = tuple[float, float]

@dataclass
class AppState:
    api_key: str = ""
    city: dict[str, Any] | None = None
    offline: bool = False
    profile: str = "fast"
    points: list[Point] = field(default_factory=list)
    position: Point | None = None
    search_point: Point | None = None
    route: dict | None = None
    revision: int = 0
    downloading: bool = False

    def clear_route(self):
        self.points.clear()
        self.route = None
        self.revision += 1
