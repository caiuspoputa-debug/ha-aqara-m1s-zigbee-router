"""Use the integration's real setup and availability code with fake HA and hubs."""
import types
import unittest
from unittest.mock import Mock, patch

import test_coordinator_profile as support


OFFLINE = " (🔴 Indisponibil)"
ORIGINAL = "Aqara M1S Zigbee Router"


class FriendlyTitleTests(unittest.IsolatedAsyncioTestCase):
    async def setup_with_name(self, title, host, role="router", offline=False):
        item = support.entry(role)
        item.data.update(name=ORIGINAL, host=host)
        item.title = title
        with patch.object(support, "entry", return_value=item):
            return await support.SetupTests.setup_integration(self, role, offline=offline)

    async def test_paul_restart(self):
        ctx = await self.setup_with_name("Paul", "192.168.0.207")
        self.assertEqual(ctx.entry.title, "192.168.0.207 - Paul")
        self.assertEqual(ctx.entry.data["name"], ORIGINAL)

    async def test_offline_living_restart_twice(self):
        title = "192.168.0.204 - Living" + OFFLINE
        for _ in range(2):
            ctx = await self.setup_with_name(title, "192.168.0.204", offline=True)
            self.assertEqual(ctx.entry.title, title)
            self.assertFalse(any("title" in c.kwargs for c in ctx.hass.config_entries.async_update_entry.call_args_list))

    async def test_coordinator_title_and_role(self):
        ctx = await self.setup_with_name("Coordonator casă", "192.168.0.220", "coordinator")
        self.assertEqual(ctx.entry.title, "192.168.0.220 - Coordonator casă")
        self.assertEqual(ctx.entry.data["zigbee_role"], "coordinator")

    async def test_default_and_empty_title(self):
        for title in ("", "192.168.0.204 - " + ORIGINAL):
            ctx = await self.setup_with_name(title, "192.168.0.204")
            self.assertEqual(ctx.entry.title, "192.168.0.204 - " + ORIGINAL)

    async def test_address_change(self):
        flow, client = support.OptionsTests.make_flow(self, "router")
        flow.config_entry.title = "192.168.0.220 - Bucătărie" + OFFLINE
        flow.hass.config_entries = Mock()
        client.set_static_ipv4.return_value = ("192.168.0.204", {"wifi_mac": "00:11:22:33:44:55"})
        await flow._async_apply_network("static", 204)
        update = flow.hass.config_entries.async_update_entry.call_args.kwargs
        self.assertEqual(update["title"], "192.168.0.204 - Bucătărie" + OFFLINE)

    def make_coordinator(self):
        entry = support.entry("router")
        entry.title = "192.168.0.204 - Living"
        def update(item, **values):
            vars(item).update(values)
        hass = types.SimpleNamespace(config_entries=types.SimpleNamespace(async_update_entry=Mock(side_effect=update)))
        coord = support.coordinator_module.AqaraM1SRouterCoordinator(hass, Mock(host="192.168.0.204"), entry)
        self.enterContext(patch.object(support.coordinator_module, "async_get_entry_device", return_value=None))
        return coord, entry

    def test_disconnect_and_reconnect(self):
        coord, entry = self.make_coordinator()
        base = entry.title
        for online in [True, False, False, True, True]:
            coord._set_visual_availability(online)
            self.assertEqual(entry.title, base if online else base + OFFLINE)
        self.assertEqual(coord.hass.config_entries.async_update_entry.call_count, 2)

    def test_rename_during_outage(self):
        coord, entry = self.make_coordinator()
        coord._set_visual_availability(False)
        entry.title = "192.168.0.204 - Living nou"
        coord._set_visual_availability(False)
        self.assertEqual(entry.title, "192.168.0.204 - Living nou" + OFFLINE)
        coord._set_visual_availability(True)
        self.assertEqual(entry.title, "192.168.0.204 - Living nou")

    def test_legacy_marker(self):
        coord, entry = self.make_coordinator()
        base = entry.title
        entry.title += " (Indisponibil)"
        coord._set_visual_availability(False)
        self.assertEqual(entry.title, base + OFFLINE)
        coord._set_visual_availability(True)
        self.assertEqual(entry.title, base)
