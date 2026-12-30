"""Verify optional UI registration without a running Home Assistant."""
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

import test_coordinator_profile as support


class EntryStyleTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.add = Mock()
        self.register = AsyncMock()
        self.hass = SimpleNamespace(
            config=SimpleNamespace(components={"frontend"}),
            http=SimpleNamespace(async_register_static_paths=self.register),
        )
        self.enterContext(patch.dict(sys.modules, {
            "homeassistant.components.frontend": SimpleNamespace(add_extra_js_url=self.add),
            "homeassistant.components.http": SimpleNamespace(
                StaticPathConfig=lambda url, path, cache: (url, path, cache)
            ),
        }))

    async def test_only_one_public_file(self):
        self.assertTrue(await support.integration.async_setup(self.hass, {}))
        self.register.assert_awaited_once()
        (url, path, cache), = self.register.await_args.args[0]
        self.assertEqual(url, "/aqara_m1s_zigbee_router/m1s-entry-rows.js")
        self.assertEqual(Path(path), support.ROOT / "m1s-entry-rows.js")
        self.assertTrue(Path(path).is_file())
        self.assertFalse(cache)
        self.add.assert_called_once_with(self.hass, url + "?v=1")

    async def test_no_frontend(self):
        self.hass.config.components.clear()
        self.assertTrue(await support.integration.async_setup(self.hass, {}))
        self.register.assert_not_awaited()
        self.add.assert_not_called()

    async def test_failed_registration_does_not_block_hubs(self):
        self.register.side_effect = RuntimeError("unavailable")
        with self.assertLogs(support.integration._LOGGER, level="WARNING"):
            self.assertTrue(await support.integration.async_setup(self.hass, {}))
        self.add.assert_not_called()

    async def test_legacy_registration(self):
        self.hass.http = SimpleNamespace(register_static_path=Mock())
        self.assertTrue(await support.integration.async_setup(self.hass, {}))
        self.hass.http.register_static_path.assert_called_once()
        self.add.assert_called_once()
