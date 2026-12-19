from types import SimpleNamespace
from unittest.mock import patch, Mock
import threading
import time
import unittest

from heychat import desktop, actions
from heychat.audio import Keywords, FRAME, resample, Offline, confirmed
from heychat.engine import Engine, Status
from heychat.providers import Claude, Responses
from heychat.realtime import VoiceError
from heychat.speech import speak


class Browser(unittest.TestCase):
    @patch("heychat.actions.Gio.DesktopAppInfo.new")
    def test_browser(self, app):
        for command in ["Open YouTube in Brave", "Can you open You Tube in Brave browser?",
                        "open YouTube and Brave"]:
            actions.run_action(*actions.local_command(command))
            app.assert_called_with("brave-browser.desktop")
            app.return_value.launch_uris.assert_called_with(["https://www.youtube.com/"], None)
        actions.run_action("search_site", {"service":"youtube","browser":"firefox","query":"fun + music"})
        app.assert_called_with("firefox_firefox.desktop")
        app.return_value.launch_uris.assert_called_with(
            ["https://www.youtube.com/results?search_query=fun+%2B+music"],None)

    def test_url_guard(self):
        for url in ["file:///tmp/a", "javascript:alert(1)", "localhost", "127.0.0.1",
                    "http://bad.test", "example.com/page", "site.com@other.com", "example.com?key=value"]:
            self.assertIsNone(actions.website(url))
        self.assertEqual(actions.website("example.org"),"https://example.org/")

    @patch("heychat.engine.speak")
    @patch("heychat.actions.Gio.DesktopAppInfo.new")
    def test_combined_voice_command(self, app, say):
        pcm = []
        speak("Hey chat, open YouTube in Brave.", "heart", pcm.append, threading.Event())
        data = bytes(12800)+resample(b"".join(pcm),24000,16000)+bytes(48000)
        engine = Engine()
        engine.status = Status("standby")
        d = Keywords()
        for i in range(0,len(data)-FRAME,FRAME):
            f = data[i:i+FRAME]
            engine.frame(f, d.push(f), d.command)
        for _ in range(60):
            if say.called:
                break
            time.sleep(.05)
        engine.dismiss()
        app.assert_called_once_with("brave-browser.desktop")
        app.return_value.launch_uris.assert_called_once_with(["https://www.youtube.com/"],None)


class Screen(unittest.TestCase):
    def setUp(self):
        d = object.__new__(desktop.Desktop)
        d.closed = threading.Event()
        d.notify = Mock()
        d.node = 72
        d.width, d.height = 1280, 800
        d.logical = 1440,900
        d.seen = False
        self.d = d
        self.e = threading.Event()

    def test_position(self):
        self.d.point(640,400)
        self.d.notify.assert_called_once_with("PointerMotionAbsolute","udd",72,720,450)
        with self.assertRaises(VoiceError):
            self.d.point(1290,15)

    def test_no_blind_click_or_permission_bypass(self):
        d = self.d
        review = Mock(side_effect=desktop.Cancelled())
        d.perform("click_at",{"x":22,"y":72},review,self.e)
        d.notify.assert_not_called()
        d.seen = True
        with self.assertRaises(desktop.Cancelled):
            d.perform("click_at",{"x":22,"y":72},review,self.e)
        d.notify.assert_called_once()
        self.assertEqual(d.notify.call_args.args[0],"PointerMotionAbsolute")
        with self.assertRaises(desktop.Cancelled):
            d.perform("type_text",{"text":"example"},review,self.e)
        self.assertEqual(review.call_count,2)
        self.e.set()
        with self.assertRaises(desktop.Cancelled):
            d.perform("press_key",{"key":"enter"},review,self.e)

    def test_video_to_apis(self):
        d = self.d
        d.stream = desktop.pipeline("videotestsrc is-live=true pattern=ball",1280,800)
        from gi.repository import Gst
        try:
            frame = d.perform("view_screen",{},Mock(),self.e)
            self.assertTrue(frame.jpeg.startswith("/9j/"))
            approval = Mock()
            after = d.perform("click_at",{"x":20,"y":20},approval,self.e)
            approval.assert_called_once()
            self.assertNotEqual(frame.jpeg,after.jpeg)
            self.assertEqual(d.notify.call_count,3)
        finally:
            d.stream.set_state(Gst.State.NULL)
        pairs = [("t", frame)]
        messages = Claude(None,None,self.e).results(pairs)
        self.assertEqual(messages[0]["content"][0]["content"][1]["source"]["data"], frame.jpeg)
        output = Responses(None,None,self.e).results(pairs)
        self.assertEqual(output[-1]["content"][0]["image_url"], frame.data_url)
