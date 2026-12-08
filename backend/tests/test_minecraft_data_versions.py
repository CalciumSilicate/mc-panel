import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from app import minecraft_data_versions as catalog, superflat


ROWS = [
    {"id": "26.4-rc-2", "data_version": 5135, "type": "snapshot"},
    {"id": "26.3", "data_version": 5023, "type": "release"},
    {"id": "26.2", "data_version": 4903, "type": "release"},
    {"id": "1.21.8", "data_version": 4440, "type": "release"},
]


class MinecraftDataVersionsTests(unittest.IsolatedAsyncioTestCase):
    async def test_refresh_persists_exact_matches_and_survives_restart_and_bad_refresh(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "catalog.json"
        self.enterContext(patch.object(catalog, "CACHE_PATH", path))
        baseline = catalog._catalog
        self.enterContext(patch.object(catalog, "_catalog", baseline))

        def client(response):
            return httpx.AsyncClient(transport=httpx.MockTransport(lambda _: response))

        with patch.object(catalog.net, "client", side_effect=lambda **_: client(httpx.Response(200, json=ROWS))):
            await catalog.refresh()
        self.assertEqual(json.loads(path.read_bytes()), ROWS)
        self.assertEqual(catalog.version_for_data_version(5023), "26.3")
        self.assertEqual(catalog.version_for_data_version(5135), "26.4-rc-2")
        self.assertEqual(catalog.version_for_data_version(1519), "1.13")
        self.assertIsNone(catalog.version_for_data_version(5024))
        self.assertEqual(superflat.data_version_for("26.3"), 4440)

        catalog._catalog = baseline
        catalog.load_cached()
        self.assertEqual(catalog.data_version_for("26.2"), 4903)
        with patch.object(catalog.net, "client", side_effect=lambda **_: client(httpx.Response(200, json=[]))):
            with self.assertRaises(ValueError):
                await catalog.refresh()
        self.assertEqual(json.loads(path.read_bytes()), ROWS)
        self.assertEqual(catalog.data_version_for("26.2"), 4903)
