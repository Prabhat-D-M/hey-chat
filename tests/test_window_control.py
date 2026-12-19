"""All tests use synthetic desktop state and never touch the user's windows."""
from dataclasses import replace
from threading import Event
from unittest import TestCase
from unittest.mock import Mock, patch

from gi.repository import Gio

from heychat import window_control as wc
from heychat.realtime import Cancelled


class WindowTests(TestCase):
    def setUp(self):
        self.stop = Event()
        self.review = Mock(return_value=None)
        self.brave = wc._Window(37, "Brave", "brave-browser.desktop", 1, True, False, False, False)
        self.files = wc._Window(41, "Files", "org.gnome.Nautilus.desktop", 1, False, False, False, False)
        self.state = wc._State(1, (1, 2, 3), (self.brave, self.files))
        snapshot = patch.object(wc, "_snapshot", return_value=self.state)
        call = patch.object(wc, "_call", return_value=(True,))
        self.snapshot, self.call = snapshot.start(), call.start()
        self.addCleanup(call.stop)
        self.addCleanup(snapshot.stop)

    def run_command(self, command):
        return wc.perform(*wc.parse(command), self.review, self.stop)

    def test_requests(self):
        commands = [
            ("Hey chat, could you maximise Brave Browser?", "maximize", "brave"),
            ("Make the current window full screen", "fullscreen", "current"),
            ("Exit fullscreen", "exit_fullscreen", "current"),
            ("Close window number forty one", "close", "window 41"),
            ("Switch to the previous app", "focus", "previous"),
            ("Bring Files to the front", "focus", "files"),
            ("Restore this window", "restore", "current"),
            ("Minimize", "minimize", "current"),
        ]
        for words, action, target in commands:
            with self.subTest(words=words):
                self.assertEqual(wc.parse(words), ("control_window", {"action": action, "target": target}))
        for words in ("close the door", "close", "she said minimize", "close all windows",
                      "please close my eyes", "switch to workspace 1 and close Brave",
                      "close window -1 then delete my files", "run a shell command"):
            self.assertIsNone(wc.parse(words))

    def test_window_state_and_confirmation(self):
        self.assertIn("Window 37, Brave, workspace 1, focused.", self.run_command("list windows"))
        for words, operation, changes in (
            ("maximize this window", "maximize", dict(maximized=True)),
            ("minimize Brave", "minimize", dict(minimized=True)),
            ("enter full screen", "fullscreen", dict(fullscreen=True)),
        ):
            with self.subTest(operation=operation):
                self.snapshot.side_effect = [self.state, replace(
                    self.state, windows=(replace(self.brave, **changes), self.files))]
                self.assertIn("Brave", self.run_command(words))
                self.assertEqual(self.call.call_args.args[1].unpack(), (operation, 37, 0))
        self.review.assert_not_called()
        self.snapshot.side_effect = [self.state, self.state, replace(self.state, windows=(self.files,))]
        self.assertEqual(self.run_command("Close this window"), "Closed Brave.")
        self.assertEqual(self.call.call_args.args[1].unpack(), ("close", 37, 0))
        self.review.assert_called_once_with("Close Brave, window 37?")

    def test_close_denied_stale_or_cancelled(self):
        self.review.return_value = False
        with self.assertRaises(Cancelled):
            self.run_command("Close this window")
        self.review.return_value = None
        self.snapshot.side_effect = [self.state, replace(self.state, windows=(replace(self.files, focused=True),))]
        self.assertIn("changed", self.run_command("Close this window"))
        self.snapshot.side_effect = None
        self.review.side_effect = lambda prompt: self.stop.set()
        with self.assertRaises(Cancelled):
            self.run_command("Close Brave")
        self.call.assert_not_called()

    def test_ambiguous_targets_and_invalid_arguments(self):
        self.snapshot.return_value = replace(self.state, windows=(self.brave, replace(self.brave, number=72)))
        self.assertIn("37, 72", self.run_command("Close Brave"))
        self.assertIn("couldn't find", self.run_command("Close window 99"))
        for args in ({"action": "kill", "target": "current"}, {"action": "close"},
                     {"action": "close", "target": 8}, {"action": "focus", "target": "Brave\nFiles"}):
            self.assertIn("Invalid", wc.perform("control_window", args, self.review, self.stop))
        self.call.assert_not_called()
        self.review.assert_not_called()

    def test_workspace_numbers_and_bounds(self):
        self.assertIn("existing workspace", self.run_command("Go to the previous workspace"))
        self.assertIn("existing workspace", self.run_command("Move this window to workspace five"))
        self.call.assert_not_called()
        self.snapshot.side_effect = [self.state, replace(self.state, active=2)]
        self.assertIn("Switched to workspace 2", self.run_command("Switch to workspace two"))
        self.assertEqual(self.call.call_args.args[1].unpack(), ("switch", 0, 2))
        self.snapshot.side_effect = [self.state, replace(self.state, windows=(replace(self.brave, workspace=2),))]
        self.assertIn("Moved Brave", self.run_command("Move this window to the next workspace"))
        self.assertEqual(self.call.call_args.args[1].unpack(), ("move", 37, 2))

    def test_dynamic_workspaces_renumber_after_switch(self):
        # GNOME drops an empty source workspace as we leave it.
        self.snapshot.side_effect = [self.state, replace(self.state, active=1, workspaces=(2, 3))]
        self.assertIn("renumbered it to 1", self.run_command("Switch to workspace 2"))
        self.assertEqual(self.call.call_args.args[1].unpack(), ("switch", 0, 2))

    def test_no_false_success_and_no_repeated_mutations(self):
        with patch.object(self.stop, "wait", return_value=False):
            self.assertIn("save prompt", self.run_command("Close Brave"))
            self.call.assert_called_once()
            self.assertIn("couldn't verify", self.run_command("Switch to Files"))
            self.assertEqual(self.call.call_count, 2)

    @patch.object(wc, "_accessible", return_value="Fallback")
    def test_only_use_accessibility_when_extension_missing(self, accessible):
        self.snapshot.side_effect = Gio.DBusError.new_for_dbus_error(
            "org.freedesktop.DBus.Error.AccessDenied", "Locked")
        self.assertIn("unavailable", self.run_command("List windows"))
        accessible.assert_not_called()
        self.snapshot.side_effect = Gio.DBusError.new_for_dbus_error(
            "org.freedesktop.DBus.Error.UnknownMethod", "Unavailable")
        self.assertEqual(self.run_command("List windows"), "Fallback")

    @patch("heychat.app_control.api")
    def test_accessibility_focus_requires_verified_active_state(self, api):
        at = api.return_value
        root = at.get_desktop.return_value
        root.get_child_count.return_value = 1
        app = root.get_child_at_index.return_value
        app.get_child_count.return_value = 1
        app.get_name.return_value = "Brave"
        child = app.get_child_at_index.return_value
        child.get_role.return_value = at.Role.FRAME
        child.get_state_set.return_value.contains.side_effect = [False, False, True]
        self.snapshot.side_effect = Gio.DBusError.new_for_dbus_error(
            "org.freedesktop.DBus.Error.UnknownMethod", "Unavailable")
        self.assertIn("Focused Brave", self.run_command("Switch to Brave"))
        child.grab_focus.assert_called_once()
        self.assertIn("GNOME Extensions", self.run_command("Close Brave"))
        self.call.assert_not_called()
