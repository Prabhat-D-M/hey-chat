"""Playwright smoke test uses a virtual display and fully intercepted pages."""
import os
import threading
import unittest

from heychat.browser_control import Browser, parse, video_id
from heychat.realtime import Cancelled


class Navigation(unittest.TestCase):
    def test_select_and_play(self):
        self.assertEqual(parse("Play the second video in full screen"),
                         ("play_result", {"position":2, "fullscreen":"yes"}))
        self.assertEqual(parse("Search YouTube for jazz in Brave"),("video_results",{"query":"jazz"}))
        self.assertEqual(parse("Play jazz on YouTube in Brave"),
                         ("play_youtube", {"query":"jazz", "position":1, "fullscreen":"no"}))
        self.assertIsNone(parse("Play jazz on YouTube in Firefox"))
        self.assertIsNone(parse("I want to watch a video"))

    def test_selection_limited_to_video_ids(self):
        self.assertEqual(video_id("https://www.youtube.com/watch?v=Z1234567_a-&list=a"),"Z1234567_a-")
        for url in ("http://youtube.com/watch?v=abcde123456", "https://youtube.com.invalid/watch?v=abcde123456",
                    "file:///watch?v=abcde123456","https://www.youtube.com/watch?v=invalid",
                    "https://example.org", "https://youtube.com/watch?v=abcde12345%2F"):
            self.assertIsNone(video_id(url))

    def test_cancel_before_browser_start(self):
        stopped = threading.Event()
        stopped.set()
        b = Browser()
        with self.assertRaises(Cancelled):
            b.run("play_youtube", {}, stopped)
        self.assertIsNone(b.pw)

    @unittest.skipUnless(os.environ.get("HEYCHAT_ISOLATED_BRAVE") == "1", "requires isolated Brave test display")
    def test_isolated_browser(self):
        b = Browser()
        self.addCleanup(b.close)
        b.open()
        self.assertTrue(b.browser.is_connected())
        results = """<ytd-video-renderer>
            <a id="video-title" href="https://bad.invalid/watch?v=12345678901">Fake</a>
            <a id="video-title" href="/watch?v=11111111111">First</a>
            <a id="video-title" href="/watch?v=11111111111">First</a>
            <a id="video-title" href="/watch?v=22222222222">Second</a></ytd-video-renderer>"""
        watch = """<div id="movie_player"><video muted></video>
            <button class="ytp-play-button" onclick="v.paused?v.play():v.pause()">Play</button>
            <button class="ytp-fullscreen-button" onclick="document.fullscreenElement ?
               document.exitFullscreen() : document.body.requestFullscreen()">Expand</button></div>
            <script>const v=document.querySelector('video'), c=document.createElement('canvas');
            v.srcObject=c.captureStream(10);
            setInterval(()=>c.getContext('2d').fillRect(0,0,40,40),75);</script>"""
        def route(r):
            if "fixture.example.org" in r.request.url:
                body = ('<p>Public headline</p><form>Keep private</form><input value="Secret">'
                        '<div style="display:none">Hidden text</div><a href="/details">Details</a>')
            else:
                body = results if "/results?" in r.request.url else watch
            r.fulfill(status=200, content_type="text/html", body=body)
        b.page.context.route("**/*", route)
        event = threading.Event()
        answer = b.run("play_youtube",{"query":"test & test", "position":2, "fullscreen":"yes"},event)
        self.assertEqual(answer, "Video playing. Fullscreen enabled.")
        self.assertEqual(video_id(b.page.url),"22222222222")
        self.assertEqual(b.run("browser_control", {"action":"exit fullscreen"},event),"Exited fullscreen.")
        self.assertEqual(b.run("browser_control", {"action":"pause"},event),"Video paused.")

        self.assertTrue(b.run("browse_site", {"site":"fixture.example.org"},event).startswith("Opened"))
        text = b.run("inspect_page", {"view":"text"},event,lambda prompt: True)
        self.assertIn("Public headline", text)
        self.assertNotIn("Keep private", text)
        self.assertNotIn("Hidden text", text)
        self.assertNotIn("Secret", text)
        with self.assertRaises(Cancelled):
            b.run("follow_link", {"label":"Details"},event,lambda prompt: False)
        self.assertEqual(b.page.url,"https://fixture.example.org/")
        b.run("follow_link", {"label":"Details"},event,lambda prompt: True)
        self.assertEqual(b.page.url,"https://fixture.example.org/details")
