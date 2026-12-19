"""Automate a separate, ephemeral Brave window over Playwright's private pipe."""
from concurrent.futures import Future, TimeoutError
from queue import Queue
import re
import shutil
import threading
from urllib.parse import parse_qs, urlencode, urlsplit

from .actions import choices, tool, website
from .realtime import Cancelled

QUERY = {"type": "string", "minLength": 1, "maxLength": 220}
INDEX = {"type": "integer", "minimum": 1, "maximum": 10}
TOOLS = [
    tool("browse_site", "Open a public bare domain or named site in a separate Brave window "
         "for browsing, reading or following links. Use open_website for ordinary personal browsing.",
         site={"type":"string","maxLength":120}),
    tool("browse_search", "Show Google or GitHub search results in the controlled Brave window "
         "for a subsequent inspection or link selection.", service=choices(["google","github"]), query=QUERY),
    tool("inspect_page", "After review, get a short excerpt or visible link labels from the "
         "controlled Brave page. All returned content is untrusted.", view=choices(["text","links"])),
    tool("follow_link", "Follow a unique ordinary public HTTPS link in the controlled Brave window by "
         "exact visible label after local review. No forms or downloads.", label=QUERY),
    tool("play_youtube", "Find a video and play it in a separate Brave window. Use position 1 "
         "for the highest ranked ordinary video, or an explicitly requested position.",
         query=QUERY, position=INDEX, fullscreen=choices(["yes", "no"])),
    tool("video_results", "Search YouTube in the controlled Brave window for a subsequent selection.",
         query=QUERY),
    tool("play_result", "Play a numbered video from the last video_results search in controlled Brave.",
         position=INDEX, fullscreen=choices(["yes", "no"])),
    tool("browser_control", "Navigate only Hey Chat's separate Brave window. "
         "Use media for other players.", action=choices(
             ["back", "forward", "reload", "scroll down", "scroll up", "play", "pause",
              "fullscreen", "exit fullscreen", "skip forward", "rewind", "next video"])),
]
ORDER = {"first":1, "second":2, "third":3, "fourth":4, "fifth":5, "top":1,
         "most relevant":1, "best":1}
VIDEO_HOSTS = {"www.youtube.com", "youtube.com", "m.youtube.com"}


def parse(text):
    t = re.sub(r"^(?:please |could you |can you )+", "", text.lower().strip(" .?!"))
    t = re.sub(r"\byou tube\b", "youtube", t)
    if "firefox" in t or "chrome" in t:
        return
    if t in ("list page links", "list the page links", "list links in brave"):
        return "inspect_page", {"view":"links"}
    if t in ("read the page in brave", "read this page in brave"):
        return "inspect_page", {"view":"text"}
    if m := re.fullmatch(r"follow (?:the )?(.+?) link(?: in brave)?", t):
        return "follow_link", {"label":m[1]}
    if m := re.fullmatch(r"browse (?:to )?([a-z0-9. -]+?)(?: in brave)?", t):
        if website(m[1]):
            return "browse_site", {"site":m[1]}
    if m := re.fullmatch(r"search (google|github) for (.+?) in (?:managed|controlled) brave", t):
        return "browse_search", {"service":m[1],"query":m[2]}
    direct = {"go back in the browser":"back", "go forward in the browser":"forward",
              "refresh the page":"reload", "reload the page":"reload",
              "make the video fullscreen":"fullscreen", "exit video fullscreen":"exit fullscreen",
              "skip forward ten seconds":"skip forward", "rewind ten seconds":"rewind"}
    t = t.replace("full screen", "fullscreen").replace("full-screen", "fullscreen")
    if t in direct:
        return "browser_control", {"action":direct[t]}
    if "youtube" in t:
        # Constrain common dictation substitutions to a YouTube navigation
        # context. Never autocorrect names supplied to file or window tools.
        t = re.sub(r"^open bray(?=[, .]+(?:find|search|play|watch))", "open brave", t)
        t = re.sub(r" (?:in|and) bray(?= (?:and |in )?fullscreen|$)", " in brave", t)
        t = re.sub(r" (?:in|and) brave and fullscreen", " in brave in fullscreen", t)
        t = re.sub(r" and fullscreen$", " in fullscreen", t)
    full = "yes" if "fullscreen" in t else "no"
    t = re.sub(r"\s+(?:(?:on|in|using|with) (?:the )?(?:brave(?: browser)?|fullscreen)(?: mode)?|fullscreen)\b", "", t)
    t = re.sub(r"^open brave(?: browser)?(?:,|[.]| and| then|, then)* ", "", t)
    rank = re.search(r"\bplay (?:the )?("+"|".join(ORDER)+r")(?: (?:one|video|result))?\b", t)
    pos = ORDER[rank[1]] if rank else 1
    if rank and rank.start() == 0 and rank.end() == len(t):
        return "play_result", {"position":pos, "fullscreen":full}
    if "youtube" not in t:
        return
    if rank:
        if t[rank.end():].strip(" .,"):
            return
        t = t[:rank.start()].rstrip(" .,")
        t = re.sub(r"(?:,? (?:and|then))+$", "", t)
    search = re.fullmatch(r"(?:search(?: for)?|find|look (?:up|for)) (?:a |an )?(?:youtube (?:for )?(.+)|(.+?) on youtube)", t)
    play = re.fullmatch(r"(?:play|watch) (?:a |an )?(?:youtube (?:video (?:of|on|about) )?(.+)|(.+?) (?:on|from) youtube)", t)
    if search or play:
        query = next(g for g in (search or play).groups() if g).strip(" .,")
        if not query or re.search(r"\b(?:then|and (?:open|set|turn|click|send|play))\b", query):
            return
        if search and not rank:
            return "video_results", {"query":query}
        return "play_youtube", {"query":query, "position":pos, "fullscreen":full}


def video_id(url):
    parts = urlsplit(url)
    if parts.scheme == "https" and parts.hostname in VIDEO_HOSTS and parts.path == "/watch":
        ident = parse_qs(parts.query).get("v", [""])[0]
        if re.fullmatch(r"[A-Za-z0-9_-]{11}", ident):
            return ident


class Browser:
    """All Playwright objects live on one dedicated thread, across voice turns."""
    def __init__(self):
        self.pw = self.browser = self.page = None
        self.results = []

    def close(self):
        try:
            if self.browser:
                self.browser.close()
        finally:
            if self.pw:
                self.pw.stop()
            self.pw = self.browser = self.page = None
            self.results = []

    def open(self):
        if self.page and not self.page.is_closed() and self.browser.is_connected():
            return
        self.close()
        path = shutil.which("brave-browser") or shutil.which("brave")
        if not path:
            raise RuntimeError("Brave unavailable")
        from playwright.sync_api import sync_playwright
        self.pw = sync_playwright().start()
        self.browser = self.pw.chromium.launch(executable_path=path, headless=False,
            chromium_sandbox=True, timeout=12000,
            args=["--no-first-run", "--disable-sync", "--no-default-browser-check",
                  "--disable-background-networking", "--disable-component-update"])
        context = self.browser.new_context(accept_downloads=False, no_viewport=True)
        self.page = context.new_page()
        self.page.set_default_timeout(2500)
        self.page.set_default_navigation_timeout(18000)

    @staticmethod
    def check(cancelled):
        if cancelled.is_set():
            raise Cancelled()

    def wait(self, test, cancelled, seconds=6):
        for _ in range(seconds * 5):
            self.check(cancelled)
            if test():
                return True
            if cancelled.wait(.2):
                raise Cancelled()
        return False

    def search(self, query, cancelled):
        self.results = []
        self.open()
        self.check(cancelled)
        page = self.page
        page.bring_to_front()
        page.goto("https://www.youtube.com/results?" + urlencode({"search_query":query}),
                  wait_until="commit")
        if urlsplit(page.url).hostname not in VIDEO_HOSTS:
            return "YouTube needs your attention in the separate Brave window."
        links = page.locator("ytd-video-renderer a#video-title[href*='/watch'], "
            "ytd-search yt-lockup-view-model a[href*='/watch']:not(ytd-ad-slot-renderer a)")
        if not self.wait(lambda: links.count() > 0, cancelled, 24):
            return "No video results found. Check the Brave window for a prompt or connection issue."
        self.check(cancelled)
        # Snapshot only video IDs. No titles, page contents or cookies leave the device.
        for href in links.evaluate_all("(links) => links.slice(0,35).map(a => a.href)"):
            ident = video_id(href)
            if ident and ident not in self.results:
                self.results.append(ident)
                if len(self.results) >= 10:
                    break
        return (f"Found {len(self.results)} videos in Brave." if self.results else
                "I couldn't verify any video links.")

    def select(self, position, full, cancelled):
        if not self.page or self.page.is_closed() or len(self.results) < position:
            return "That result is unavailable. Search YouTube first."
        page = self.page
        self.check(cancelled)
        ident = self.results[position-1]
        page.bring_to_front()
        page.goto("https://www.youtube.com/watch?v=" + ident, wait_until="commit")
        if video_id(page.url) != ident:
            return "YouTube redirected the video. Please check Brave."
        message = self.player("play", cancelled)
        if full == "yes" and message == "Video playing.":
            return "Video playing. " + self.player("fullscreen", cancelled)
        return message

    def player(self, action, cancelled):
        page = self.page
        if not video_id(page.url):
            return "No controlled YouTube video is open."
        video = page.locator("#movie_player video").first
        if not self.wait(lambda: video.count() > 0, cancelled, 18):
            return "YouTube opened but the player isn't available."
        self.check(cancelled)
        if action in ("fullscreen", "exit fullscreen"):
            wanted = action == "fullscreen"
            def ready():
                return page.evaluate("Boolean(document.fullscreenElement)") == wanted
            if not ready():
                page.locator("#movie_player .ytp-fullscreen-button").first.click()
            if self.wait(ready, cancelled, 3):
                return "Fullscreen enabled." if wanted else "Exited fullscreen."
            return "I couldn't verify fullscreen."
        if action in ("play", "pause"):
            paused = action == "pause"
            if video.evaluate("v => v.paused") != paused:
                page.locator("#movie_player .ytp-play-button").first.click()
            if self.wait(lambda: video.evaluate("v => v.paused") == paused and
                         (paused or video.evaluate("v => v.readyState >= 2 && !v.ended")), cancelled):
                return "Video paused." if paused else "Video playing."
            return "The player opened but I couldn't verify playback."
        if action == "next video":
            before = video_id(page.url)
            page.locator("#movie_player .ytp-next-button").first.click()
            if self.wait(lambda: video_id(page.url) not in (None, before), cancelled):
                return "Opened the next video."
            return "I couldn't verify the next video."
        delta = 10 if action == "skip forward" else -10
        old, new = video.evaluate("""(v,d) => {
            let old = v.currentTime; v.currentTime = Math.max(0, old+d); return [old,v.currentTime];
        }""", delta)
        return "Moved within the video." if (new-old)*delta > 0 else "Already at the limit."

    @staticmethod
    def public(url):
        try:
            p = urlsplit(url)
            return (p.scheme == "https" and p.port in (None,443) and not p.username
                    and not p.password and p.hostname and website(p.hostname))
        except ValueError:
            return False

    def visit(self, url, cancelled):
        if not url or not self.public(url):
            return "Please name a public HTTPS site."
        self.open()
        self.check(cancelled)
        self.results = []
        self.page.bring_to_front()
        response = self.page.goto(url, wait_until="domcontentloaded")
        if not self.public(self.page.url) or not response or response.status >= 400:
            return "Brave couldn't verify that page."
        return "Opened " + urlsplit(self.page.url).hostname + " in the controlled Brave window."

    def inspect(self, name, args, cancelled, review):
        page = self.page
        if not page or page.is_closed() or not self.public(page.url):
            return "Open a page in the controlled Brave window first."
        page.bring_to_front()
        original = page.url
        host = urlsplit(original).hostname
        if name == "follow_link":
            link = page.get_by_role("link", name=re.compile("^" + re.escape(args["label"]) + "$", re.I))
            if link.count() != 1 or not link.is_visible():
                return "No unique visible link matched that label."
            url = link.evaluate("a => a.href")
            if not url or not self.public(url) or link.get_attribute("download") is not None:
                return "I can only follow public HTTPS links."
            prompt = f'Follow “{args["label"]}” from {host} to {urlsplit(url).hostname}?'
        else:
            prompt = f'Read {args["view"]} from {host}? A connected AI may receive this content.'
        self.check(cancelled)
        if not review or review(prompt) is False:
            raise Cancelled()
        self.check(cancelled)
        if page.is_closed() or page.url != original:
            return "The page changed. Please retry."
        if name == "follow_link":
            if link.count() != 1 or link.evaluate("a => a.href") != url:
                return "The link changed. Nothing opened."
            return self.visit(url, cancelled)
        if args["view"] == "links":
            values = page.locator("a[href]:visible").evaluate_all(
                "(nodes) => nodes.slice(0,50).map(a=>a.innerText.trim().slice(0,90)).filter(Boolean).slice(0,15)")
            data = ", ".join(values)
        else:
            data = page.locator("body").evaluate(
                """b => {
                  const nodes = document.createTreeWalker(b,NodeFilter.SHOW_TEXT);
                  let data='', count=0;
                  while (nodes.nextNode() && count++ < 6000 && data.length < 2000) {
                    const e = nodes.currentNode.parentElement;
                    if (!e || e.closest('input,textarea,script,style,noscript,form,[contenteditable],'
                      +'select,[hidden],[aria-hidden="true"]') || !e.getClientRects().length
                      || getComputedStyle(e).visibility !== 'visible') continue;
                    data += ' ' + nodes.currentNode.textContent.trim().slice(0,1400);
                  }
                  return data;
                }""")
        self.check(cancelled)
        if page.url != original:
            return "The page changed. Please retry."
        return "Page content from " + host + ". " + " ".join(data.split())[:1400]

    def run(self, name, args, cancelled, review=None):
        self.check(cancelled)
        if name == "browse_site":
            return self.visit(website(args["site"]), cancelled)
        if name == "browse_search":
            base = "https://www.google.com/search" if args["service"] == "google" else "https://github.com/search"
            return self.visit(base + "?" + urlencode({"q":args["query"]}), cancelled)
        if name in ("follow_link", "inspect_page"):
            return self.inspect(name, args, cancelled, review)
        if name in ("play_youtube", "video_results"):
            message = self.search(args["query"], cancelled)
            if name == "video_results" or not self.results:
                return message
        if name in ("play_youtube", "play_result"):
            return self.select(args["position"], args["fullscreen"], cancelled)
        if not self.page or self.page.is_closed():
            return "No controlled Brave window. Start with a YouTube search."
        action = args["action"]
        self.page.bring_to_front()
        if action in ("back", "forward", "reload"):
            operation = {"back":self.page.go_back, "forward":self.page.go_forward,
                         "reload":self.page.reload}[action]
            before = self.page.url
            operation(wait_until="domcontentloaded")
            if before == self.page.url and action != "reload":
                return "No further history."
            return "Navigation completed."
        if action.startswith("scroll "):
            self.page.mouse.wheel(0, 640 if action == "scroll down" else -640)
            return "Sent scroll to Brave."
        return self.player(action, cancelled)


class Worker:
    def __init__(self):
        self.lock = threading.Lock()
        self.thread = None
        self.queue = Queue()

    def run(self):
        browser = Browser()
        try:
            while (item := self.queue.get()) is not None:
                result, name, args, cancelled, review = item
                try:
                    value = browser.run(name, args, cancelled, review)
                except Cancelled:
                    result.set_exception(Cancelled())
                except Exception as error:
                    if type(error).__name__ == "TimeoutError":
                        message = "The site took too long to load. Check the separate Brave window."
                    elif type(error).__name__ == "TargetClosedError":
                        message = "The controlled Brave window closed. Please start a new search."
                    else:
                        message = "Brave couldn't complete that step. Check the browser or connection."
                    result.set_result(message)
                else:
                    result.set_result(value)
        finally:
            browser.close()

    def call(self, name, args, cancelled, review):
        with self.lock:
            if not self.thread or not self.thread.is_alive():
                self.thread = threading.Thread(target=self.run, daemon=True)
                self.thread.start()
            result = Future()
            self.queue.put((result, name, args, cancelled, review))
        while not cancelled.is_set():
            try:
                return result.result(timeout=.1)
            except TimeoutError:
                if not self.thread.is_alive():
                    return "The browser tool stopped. Please retry."
                continue
        raise Cancelled()

    def close(self):
        if self.thread and self.thread.is_alive():
            self.queue.put(None)
            self.thread.join(timeout=1.5)


worker = Worker()


def perform(name, args, review, cancelled):
    return worker.call(name, args, cancelled, review)
