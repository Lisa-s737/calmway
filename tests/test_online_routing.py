import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
import routing

START = (52, 5)
FINISH = (52.002, 5.002)


def response(road="primary", length=300):
    step = {"distance": length, "from_index": 0, "to_index": 2}
    if road:
        step["road_class"] = road
    feature = {
        "geometry": {"type": "MultiLineString",
                     "coordinates": [[[5, 52], [5.001, 52.001], [5.002, 52.002]]]},
        "properties": {"distance": length, "time": length / 1.4,
                       "legs": [{"steps": [step]}]},
    }
    return httpx.Response(200, json={"features": [feature]})


class OnlineRoutingTests(unittest.IsolatedAsyncioTestCase):
    async def online(self, profile, road="primary", alternative_length=330):
        calls = []

        def handler(request):
            params = request.url.params
            calls.append(params)
            self.assertEqual(request.url.host, "api.geoapify.com")
            self.assertEqual(request.url.path, "/v1/routing")
            self.assertEqual(params["mode"], "walk")
            self.assertEqual(params["waypoints"], "52,5|52.002,5.002")
            self.assertEqual(params["apiKey"], "test-key")
            if "avoid" in params:
                self.assertTrue(params["avoid"].startswith("location:"))
                self.assertEqual(params["details"], "route_details")
                return response("residential", alternative_length)
            return response(road)

        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        with patch("routing.geoapify.api_client", return_value=client), patch("routing.calculate_route", side_effect=AssertionError("Local graph used online")):
            result = await routing.navigate(START, FINISH, profile, offline=False, api_key="test-key")
        return result, calls

    async def test_fast_online_without_graph(self):
        result, calls = await self.online("fast")
        self.assertEqual(result["provider"], "Geoapify")
        self.assertEqual(result["distance_m"], 300)
        self.assertEqual(result["coordinates"][0], START)
        self.assertEqual(result["coordinates"][-1], FINISH)
        self.assertEqual(len(calls), 1)
        self.assertNotIn("details", calls[0])

    async def test_quiet_prefers_residential(self):
        result, calls = await self.online("quiet")
        self.assertEqual(result["distance_m"], 330)
        self.assertEqual(len(calls), 2)

    async def test_quiet_rejects_long_detour(self):
        result, calls = await self.online("quiet", alternative_length=500)
        self.assertEqual(result["distance_m"], 300)
        self.assertIn("40%", result["warning"])

    async def test_quiet_unknown_road_classes(self):
        result, calls = await self.online("quiet", road=None)
        self.assertEqual(len(calls), 1)
        self.assertIn("classification unavailable", result["warning"])

    async def test_offline_never_calls_geoapify(self):
        graph = Path("walking_graph.sqlite3")
        with patch("routing.geoapify.api_client", side_effect=AssertionError("Network used offline")), patch("routing.calculate_route", return_value={"coordinates": [START, FINISH]}) as local:
            result = await routing.navigate(START, FINISH, "quiet", offline=True, graph_path=graph)
        local.assert_called_once_with(graph, START, FINISH, "quiet")
        self.assertEqual(result["provider"], "On-device A*")

    async def test_missing_offline_graph_never_falls_back_to_api(self):
        with patch("routing.geoapify.api_client", side_effect=AssertionError("Network used offline")):
            with self.assertRaisesRegex(RuntimeError, "Download the raw OSM walking map"):
                await routing.navigate(START, FINISH, "fast", offline=True)
