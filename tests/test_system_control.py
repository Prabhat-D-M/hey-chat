"""System controls with simulated hardware, settings and review decisions."""
import threading
import unittest
from unittest.mock import Mock, patch

from heychat import system_control as sc


class Commands(unittest.TestCase):
    def test_strict_phrases(self):
        for phrase, name, args in [
            ("Hey Chat, please turn off Wi-Fi.", "desktop_setting", {"setting":"wifi", "action":"off"}),
            ("Switch my Bluetooth on", "desktop_setting", {"setting":"bluetooth", "action":"on"}),
            ("Can you enable DND?", "desktop_setting", {"setting":"do_not_disturb", "action":"on"}),
            ("Is my Bluetooth off?", "desktop_setting", {"setting":"bluetooth", "action":"get"}),
            ("Are my headphones connected?", "bluetooth_device", {"action":"get", "device":"headphones"}),
            ("Disconnect my Bluetooth earbuds", "bluetooth_device", {"action":"disconnect", "device":"earbuds"}),
            ("Switch to light mode", "desktop_setting", {"setting":"dark_mode", "action":"off"}),
            ("Turn on the night light", "desktop_setting", {"setting":"night_light", "action":"on"}),
            ("Open sound settings", "open_settings", {"panel":"sound"}),
            ("Use power saver mode", "power_profile", {"action":"power-saver"}),
            ("What's my GPU temperature?", "system_status", {"topic":"gpu"}),
            ("Check memory usage", "system_status", {"topic":"memory"}),
        ]:
            with self.subTest(phrase=phrase):
                self.assertEqual(sc.parse(phrase), (name, args))

    def test_background_or_unsupported(self):
        for phrase in ("I said turn off Wi-Fi", "Don't turn on Wi-Fi", "Can you turn Wi-Fi on later?",
                       "Disconnect my Bluetooth earbuds and reset Wi-Fi", "Connect to my phone",
                       "Enable microphone access", "Open security settings", "Pair Bluetooth headphones",
                       "Remove the device", "How do I disable Bluetooth?", "Enable remote login"):
            self.assertIsNone(sc.parse(phrase), phrase)

    def test_charge_and_panel_display_are_distinct(self):
        self.assertIsNone(sc.parse("What is my battery percentage?"))
        self.assertEqual(sc.parse("Show battery percentage on the top bar"),
                         ("desktop_setting", {"setting":"battery_percentage", "action":"on"}))

    @patch.object(sc.Gio, "bus_get_sync")
    def test_properties_are_typed_and_noninteractive(self, get_bus):
        cancelled = threading.Event()
        sc._write(sc.NM, "WirelessEnabled", False, cancelled)
        get_bus.assert_called_once_with(sc.Gio.BusType.SYSTEM, None)
        call = get_bus.return_value.call_sync.call_args.args
        self.assertEqual(call[:4], (sc.NM, "/org/freedesktop/NetworkManager", sc.PROPERTIES, "Set"))
        self.assertEqual(call[4].unpack(), (sc.NM, "WirelessEnabled", False))
        self.assertEqual(call[6], sc.Gio.DBusCallFlags.NO_AUTO_START)


class Controls(unittest.TestCase):
    def setUp(self):
        self.cancelled = threading.Event()
        self.review = Mock()
        # No system bus calls, launches or actual preference writes from these tests.
        for name in ("_call", "_read", "_write"):
            replacement = patch.object(sc, name)
            setattr(self, name[1:], replacement.start())
            self.addCleanup(replacement.stop)

    def execute(self, phrase):
        return sc.perform(*sc.parse(phrase), self.review, self.cancelled)

    def test_bad_parameters_and_cancellation(self):
        for name, args in [
            ("desktop_setting", {"setting":"camera", "action":"on"}),
            ("desktop_setting", {"setting":"wifi", "action":True}),
            ("desktop_setting", {"setting":"wifi", "action":"on", "command":"anything"}),
            ("bluetooth_device", {"device":"Speaker", "action":"pair"}),
            ("power_profile", {"action":"custom"}),
            ("open_settings", {"panel":"../../terminal"}),
            ("other", {}),
        ]:
            self.assertTrue(sc.perform(name, args, self.review, self.cancelled).startswith(("Invalid", "Unsupported")))
        self.cancelled.set()
        with self.assertRaises(sc.Cancelled):
            self.execute("Turn on Wi-Fi")
        self.review.assert_not_called()
        self.read.assert_not_called()
        self.write.assert_not_called()
        self.call.assert_not_called()

    def test_wifi_off_requires_existing_authorization_and_review(self):
        radio = dict(WirelessEnabled=True, WirelessHardwareEnabled=True, NetworkingEnabled=True, RadioFlags=1)
        self.read.return_value = radio
        self.call.return_value = ({sc.NM + ".enable-disable-wifi":"auth"},)
        self.assertIn("account", self.execute("Turn off Wi-Fi"))
        self.review.assert_not_called()
        self.call.return_value = ({sc.NM + ".enable-disable-wifi":"yes"},)
        self.review.side_effect = sc.Cancelled()
        with self.assertRaises(sc.Cancelled):
            self.execute("Turn off Wi-Fi")
        self.write.assert_not_called()
        self.review.side_effect = None
        self.read.side_effect = [radio, dict(radio, WirelessEnabled=False)]
        self.assertEqual(self.execute("Turn off Wi-Fi"), "Wi-Fi is off.")
        self.assertIn("disconnect", self.review.call_args.args[0])
        self.write.assert_called_once_with(sc.NM, "WirelessEnabled", False, self.cancelled)

    def test_hardware_block_and_existing_state(self):
        self.read.return_value = dict(WirelessEnabled=False, WirelessHardwareEnabled=False)
        self.assertIn("hardware", self.execute("Turn on Wi-Fi"))
        self.read.return_value = dict(WirelessEnabled=True, WirelessHardwareEnabled=True,
                                      NetworkingEnabled=True)
        self.assertIn("Wi-Fi is on", self.execute("Enable Wi-Fi"))
        self.review.assert_not_called()
        self.write.assert_not_called()

    @patch.object(sc, "_bluez")
    def test_bluetooth_unblock_and_verify(self, graph):
        graph.return_value = {"/adapter": {sc.ADAPTER: {"Powered":False}}}
        self.read.side_effect = [
            {"BluetoothHasAirplaneMode":True, "BluetoothAirplaneMode":True},
            {"BluetoothAirplaneMode":False}, {"Powered":False}, {"Powered":True},
        ]
        self.assertEqual(self.execute("Enable Bluetooth"), "Bluetooth is on.")
        self.review.assert_called_once()
        self.assertEqual([c.args[1] for c in self.write.call_args_list], ["BluetoothAirplaneMode", "Powered"])
        self.assertEqual(self.write.call_args.kwargs["path"], "/adapter")

    @patch.object(sc, "_bluez")
    def test_device_must_be_paired_trusted_unique(self, graph):
        info = dict(Alias="Test Device", Icon="audio-headset", Connected=False, Paired=False, Trusted=True)
        graph.return_value = {"/one": {sc.DEVICE:info}}
        self.assertIn("couldn't find", self.execute("Connect my headphones"))
        info.update(Paired=True, Trusted=False)
        self.assertIn("Settings", self.execute("Connect my headphones"))
        info.update(Trusted=True)
        graph.return_value["/two"] = {sc.DEVICE:dict(info, Alias="Second Headset")}
        self.assertIn("More than one", self.execute("Connect my headphones"))
        self.review.assert_not_called()
        self.call.assert_not_called()
        self.read.side_effect = [info, dict(info, Connected=True)]
        result = self.execute("Connect to Bluetooth Test Device")
        self.assertIn("Test Device", self.review.call_args.args[0])
        self.assertNotIn("Test Device", result)
        self.assertIn("connected", result)
        self.call.assert_called_once_with(sc.BLUEZ, "Connect", path="/one", interface=sc.DEVICE, timeout=8000)

    @patch.object(sc, "_bluez")
    def test_device_changed_during_confirmation(self, graph):
        info = dict(Alias="Headset", Icon="audio-headset", Connected=True, Paired=True, Trusted=True)
        graph.return_value = {"/one": {sc.DEVICE:info}}
        self.read.return_value = dict(info, Paired=False)
        self.assertIn("changed", self.execute("Disconnect my headset"))
        self.call.assert_not_called()

    @patch.object(sc.Gio, "SettingsSchemaSource")
    @patch.object(sc.Gio, "Settings")
    def test_do_not_disturb_inverts_show_banners(self, settings, source):
        prefs = settings.new_full.return_value
        prefs.get_value.side_effect = [sc.GLib.Variant("b", True), sc.GLib.Variant("b", False)]
        self.assertIn("on", self.execute("Turn on Do Not Disturb"))
        self.review.assert_called_once()
        key, variant = prefs.set_value.call_args.args
        self.assertEqual((key, variant.unpack()), ("show-banners", False))
        settings.sync.assert_called_once()
        source.get_default.return_value.lookup.return_value = None
        self.assertIn("doesn't provide", self.execute("Turn on Night Light"))

    @patch.object(sc.Gio, "SettingsSchemaSource")
    @patch.object(sc.Gio, "Settings")
    def test_dark_mode_change_checks_actual_result(self, settings, source):
        prefs = settings.new_full.return_value
        prefs.get_value.return_value = sc.GLib.Variant("s", "default")
        self.assertIn("couldn't verify", self.execute("Switch to dark mode"))
        key, value = prefs.set_value.call_args.args
        self.assertEqual((key, value.unpack()), ("color-scheme", "prefer-dark"))

    def test_power_profile_and_cancel_after_approval(self):
        self.read.return_value = {"ActiveProfile":"balanced", "Profiles":[{"Profile":"power-saver"}]}
        self.assertIn("doesn't offer", self.execute("Use performance mode"))
        self.review.assert_not_called()
        self.review.side_effect = lambda _: self.cancelled.set()
        with self.assertRaises(sc.Cancelled):
            self.execute("Switch to power saver")
        self.write.assert_not_called()

    def test_older_power_daemon_and_readback(self):
        missing = sc.Gio.DBusError.new_for_dbus_error("org.freedesktop.DBus.Error.ServiceUnknown", "Test")
        self.read.side_effect = [
            missing, {"ActiveProfile":"performance", "Profiles":[{"Profile":"balanced"}]},
            {"ActiveProfile":"balanced"},
        ]
        self.assertEqual(self.execute("Switch to balanced mode"), "Power profile is balanced.")
        self.review.assert_called_once()
        self.write.assert_called_once_with("net.hadess.PowerProfiles", "ActiveProfile", "balanced", self.cancelled)

    @patch.object(sc.Gio.DesktopAppInfo, "new")
    def test_fixed_settings_panels(self, new):
        self.execute("Open Wi-Fi settings")
        new.assert_called_once_with("gnome-wifi-panel.desktop")
        new.return_value.launch.assert_called_once_with([], None)

    @patch.object(sc, "_text", return_value="MemTotal: 8388608 kB\nMemAvailable: 2097152 kB")
    def test_diagnostics(self, read):
        self.assertIn("6.0 of 8.0", self.execute("Check memory usage"))
        self.read.return_value = {"Connectivity":2}
        self.assertIn("sign-in page", self.execute("Am I online?"))
        self.review.assert_not_called()
        self.write.assert_not_called()
