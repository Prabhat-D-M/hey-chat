"""Exercise the common controller without user windows, network calls or settings changes."""
import threading
import unittest
from unittest.mock import Mock, patch

from heychat import control, app_control
from heychat.engine import Engine, Session
from heychat.providers import CATALOG
from heychat.realtime import Cancelled, VoiceError
from heychat.desktop import SCREEN_NAMES


class Routing(unittest.TestCase):
    def test_registered_for_all_providers(self):
        for model in (CATALOG[1], CATALOG[2], CATALOG[4]):
            for shared in (False, True):
                s = Session(Engine("fixture", model), Mock() if shared else None)
                names = {t["name"] for t in s.cloud.tools}
                self.assertEqual(names & SCREEN_NAMES, SCREEN_NAMES if shared else set())
                for name in ("move_item","control_window","power_profile","activate_control",
                             "play_youtube","open_app","web_search"):
                    self.assertIn(name, names)
                self.assertNotIn("run_shell", names)
                s.cloud.close()

    def test_arguments_are_checked(self):
        for name, args in [("activate_control", {"label":"Enter\n"}),
                          ("brightness",{"percent":False}), ("set_volume",{"percent":101}),
                          ("move_item", {"path":"Videos/1.pdf"}),
                          ("play_youtube",{"query":"hi","fullscreen":"yes","position":0}),
                          ("desktop_setting",{"setting":"wifi","action":"reset"}),
                          ("view_screen",{}),("click_at",{"x":5,"y":3}),
                          ("run_shell",{"command":"echo"}), ("local_time",{"x":1})]:
            self.assertFalse(control.valid(name,args))
        self.assertTrue(control.valid("click_at",{"x":5,"y":3},True))
        self.assertFalse(control.valid("click_at",{"x":5,"y":3,"extra":1},True))

    def test_example(self):
        expected = [("set_volume", {"percent":35}), ("play_youtube",
            {"query":"tutorial on machine learning", "position":1, "fullscreen":"yes"})]
        self.assertEqual(control.plan("Hey Chat, open Brave, find a YouTube tutorial on machine learning, "
                                      "play the most relevant one in fullscreen, and set the volume to 35%."), expected)
        for line, names in [
            ("Set the volume to thirty-five percent", ["set_volume"]),
            ("Turn on Bluetooth and connect my headphones", ["desktop_setting","bluetooth_device"]),
            ("Open YouTube in Brave", ["open_website"]),
            ("Show me the files in Downloads", ["list_files"]),
            ("Is my Wi-Fi on?", ["desktop_setting"]),
            ("Create a folder called Trips in Pictures", ["create_folder"]),
            ("Browse Wikipedia.org", ["browse_site"]),
            ("Move this window to workspace two", ["move_window"]),
            ("Click the Search button", ["activate_control"]),
            ("Switch to dark mode and enable Night Light", ["desktop_setting","desktop_setting"]),
            ("What is my battery percentage?", ["battery"]),
            ("Open Brave and then set brightness to 45 percent", ["open_app","brightness"]),
            ("I told him to turn off the Wi-Fi", []),
            ("Don't turn off Bluetooth", []),
            ("Open Brave and then create a spaceship", []),
        ]:
            with self.subTest(line=line):
                steps = control.plan(line)
                self.assertEqual([x[0] for x in steps], names)
                for step in steps:
                    self.assertTrue(control.valid(*step))
                    self.assertTrue(control.describe(*step))

    def test_dictation_variants_and_followups(self):
        for line in ("Open Bray, find a YouTube tutorial on machine learning, play the most relevant "
                     "one in full screen and set the volume to 35%",
                     "Play jazz on YouTube in Brave and Full Screen and set the volume to 35%."):
            self.assertEqual([n for n,a in control.plan(line)], ["set_volume","play_youtube"])
        self.assertEqual(control.plan("Search for jazz", "Open YouTube in Brave"),
                         [("video_results", {"query":"jazz"})])
        self.assertFalse(control.plan("Search for jazz"))

    def test_budget_and_repeat_suppression(self):
        s = Session(Engine())
        with patch.object(control.file_control, "perform", return_value="Created folder.") as make:
            for _ in range(2):
                s.action("create_folder", {"path":"Documents/X"})
            self.assertEqual(make.call_count, 1)
        s.controls.count = control.MAX_STEPS
        with self.assertRaises(VoiceError):
            s.action("local_time", {})
        s.stop()
        with self.assertRaises(Cancelled):
            s.action("open_app", {"app":"files"})

    def test_data_review(self):
        s = Session(Engine("fixture",CATALOG[4]))
        s.review = Mock(side_effect=Cancelled())
        with patch.object(control.file_control, "perform") as call:
            with self.assertRaises(Cancelled):
                s.action("list_files", {"folder":"Documents"})
            call.assert_not_called()
            s.action("list_files", {"folder":"Documents"}, local=True)
            call.assert_called_once()
        s.stop()


class Plans(unittest.TestCase):
    def setUp(self):
        self.e = Engine("fixture", CATALOG[4])
        self.s = Session(self.e)
        self.s.focus.check = Mock(return_value=("",None))
        self.s.focus.accept = Mock()
        self.e.transcribe = Mock()
        self.s.cloud.reply = Mock(return_value="Fallback.")
        self.addCleanup(self.s.stop)

    @patch("heychat.engine.speak")
    @patch("heychat.engine.run_action")
    @patch("heychat.browser_control.perform")
    def test_sequence(self, browser, action, speech):
        self.e.transcribe.return_value = "Play jazz on YouTube in Brave fullscreen and set volume to 35%"
        action.return_value = "Volume is 35 percent."
        browser.return_value = "Video playing. Fullscreen enabled."
        self.assertEqual(self.s.respond(b""),"")
        action.assert_called_once_with("set_volume",{"percent":35})
        browser.assert_called_once()
        self.assertIn("Fullscreen enabled",speech.call_args.args[0])
        self.s.cloud.reply.assert_not_called()

    @patch("heychat.engine.speak")
    @patch("heychat.engine.run_action")
    @patch("heychat.browser_control.perform")
    def test_stop_after_failure_or_invalid_request(self, browser, action, speech):
        self.e.transcribe.return_value = "Play jazz on YouTube in Brave fullscreen and set volume to 200%"
        self.s.respond(b"")
        action.assert_not_called()
        browser.assert_not_called()
        self.e.transcribe.return_value = "Play jazz on YouTube in Brave fullscreen and set volume to 35%"
        action.return_value = "Could not set volume."
        self.s.respond(b"")
        browser.assert_not_called()
        self.assertIn("stopped",speech.call_args.args[0])

    @patch("heychat.engine.speak")
    @patch("heychat.engine.run_action")
    @patch("heychat.browser_control.perform")
    def test_cancellation_mid_sequence(self, browser, action, speech):
        self.e.transcribe.return_value = "Play jazz on YouTube fullscreen and set volume to 35%"
        def first(*args):
            self.s.cancelled.set()
            return "Volume is 35 percent."
        action.side_effect = first
        with self.assertRaises(Cancelled):
            self.s.respond(b"")
        browser.assert_not_called()
        speech.assert_not_called()

    @patch("heychat.engine.speak")
    @patch("heychat.file_control.perform")
    def test_local_results_stay_local(self, files, speech):
        self.e.transcribe.return_value = "List files in Downloads."
        files.return_value = "Notes.txt."
        self.s.respond(b"")
        files.assert_called_once()
        self.assertEqual(self.s.cloud.turns, [])
        self.s.cloud.reply.assert_not_called()


class Accessibility(unittest.TestCase):
    @patch.object(app_control, "api")
    @patch.object(app_control, "foreground")
    @patch.object(app_control, "widgets")
    def test_unique_and_stable_target(self, widgets, foreground, api):
        node, other = Mock(), Mock()
        node.get_name.return_value = "Search"
        node.get_role_name.return_value = "push button"
        node.get_n_actions.return_value = 1
        node.get_action_name.return_value = "click"
        foreground.return_value = "Test",node
        cancelled = threading.Event()
        def ask():
            return app_control.perform("activate_control",{"label":"Search"},Mock(),cancelled)
        widgets.return_value = [("Search","push button",node),("Search","push button",other)]
        self.assertIn("unique", ask())
        node.do_action.assert_not_called()
        widgets.return_value.pop()
        foreground.side_effect = [("Test",node),("Test",other)]
        self.assertIn("changed", ask())
        node.do_action.assert_not_called()
        foreground.side_effect = None
        self.assertIn("Activated",ask())
        node.do_action.assert_called_once_with(0)

    def test_no_terminal_or_sensitive_actions(self):
        self.assertFalse(app_control.apps("Terminal"))
        for text in ("Send", "Confirm purchase","Enter password","Allow access"):
            self.assertTrue(app_control.BLOCK_LABEL.search(text))
