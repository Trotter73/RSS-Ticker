#!/usr/bin/python3
"""
RSSFeed-Multi.py
Author             :  Martin Coleman with major contributions by Raspberry Pi forum user ghp
Creation Date      :  22/02/2022

Free and open for all to use.  But put credit where credit is due.

Use the rocker switch to flip between feeds, button 4 (the one on it's own) will shutdown.

OVERVIEW:-----------------------------------------------------------------------
Obtain data from RSS feeds and display it on a PiFace CAD LCD.

The list of feeds is read from rss-feeds.txt, so it can be edited on any machine
by putting the SD card in a reader.  The first of these that exists is used:

    /boot/firmware/rss-feeds.txt   (Raspberry Pi OS Bookworm and later)
    /boot/rss-feeds.txt            (older Raspberry Pi OS)
    rss-feeds.txt next to this script

or pass --feeds /path/to/file.  If there is no file (or it is broken) the
built-in DEFAULT_FEEDS are used, and a broken file is reported on the LCD.
The file is checked again whenever you switch feed, so edits show up without a restart.

Two file formats are understood:

    * one feed per line:        Feed name | https://example.com/feed.xml
      (blank lines and lines starting with # are ignored)
    * the original list format: [{"feed_name": "...", "url": "..."}, ...]
      (a trailing comma is fine)
"""

import argparse
import ast
import html
import http.client
import json
import logging
import os
import signal
import subprocess
import sys
import threading
import time
import unicodedata
import urllib.request
from collections import namedtuple

try:
    from lcdScroll import Scroller
except ImportError:
    sys.exit("Please ensure lcdScroll.py is in the same directory as this script.")
try:
    import feedparser
except ImportError:
    sys.exit("The feedparser module is missing! Please run: sudo apt install python3-feedparser "
             "(or pip install feedparser inside a virtual environment) and try again.")

log = logging.getLogger("rss-ticker")

# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------
LCD_WIDTH = 16
LCD_HEIGHT = 2

SCROLL_DELAY = 0.15      # seconds per character step (~7 characters a second)
START_PAUSE = 1.5        # seconds to show a long headline before it starts scrolling
SCROLL_CYCLES = 2        # how many times a long headline scrolls before moving on
HOLD_SECONDS = 6         # how long a headline that fits on one line stays up
REFRESH_SECONDS = 15 * 60  # re-download the current feed this often
RETRY_SECONDS = 60       # retry this often when a download fails
FETCH_TIMEOUT = 10       # seconds before giving up on a download
MAX_FEED_BYTES = 2 * 1024 * 1024
USER_AGENT = "RSS-Ticker/2.0 (+https://github.com/Trotter73/RSS-Ticker)"

SCROLL_SPACE = " :: "    # shown between the end of a scrolling line and its start again
DDRAM_COLUMNS = 40       # the LCD controller remembers 40 characters per row (16 are visible)
ROW_ADDRESS = (0x00, 0x40)   # where each row starts in the LCD controller's memory

SHUTDOWN_DELAY = 5       # seconds the "Shutdown In 5" message is shown
BUTTON_SHUTDOWN = 4      # the button on its own
BUTTON_PREVIOUS = 6      # rocker switch, left
BUTTON_NEXT = 7          # rocker switch, right

CONFIG_PATHS = [
    "/boot/firmware/rss-feeds.txt",
    "/boot/rss-feeds.txt",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "rss-feeds.txt"),
]

DEFAULT_FEEDS = [
    {"feed_name": "BBC News - UK", "url": "https://feeds.bbci.co.uk/news/rss.xml?edition=uk"},
    {"feed_name": "BBC News - US", "url": "https://feeds.bbci.co.uk/news/rss.xml?edition=us"},
    {"feed_name": "BBC News - Intl", "url": "https://feeds.bbci.co.uk/news/rss.xml?edition=int"},
    {"feed_name": "Toms Hardware", "url": "https://www.tomshardware.com/uk/feeds/all"},
    {"feed_name": "BBC Weather", "url": "https://weather-broker-cdn.api.bbci.co.uk/en/forecast/rss/3day/3209928"},
    {"feed_name": "Pi Blog", "url": "https://www.raspberrypi.org/blog/feed/"},
    {"feed_name": "Adafruit", "url": "https://blog.adafruit.com/category/raspberry-pi/feed"},
    {"feed_name": "The PiHut", "url": "https://thepihut.com/blogs/raspberry-pi-roundup.atom"},
    {"feed_name": "Pimoroni", "url": "https://blog.pimoroni.com/rss/"},
]

RSSFeed = namedtuple("RSSFeed", ["feed_name", "feed_url"])


# ---------------------------------------------------------------------------
# Text clean-up: the LCD only has a basic (roughly ASCII) character set
# ---------------------------------------------------------------------------
_REPLACEMENTS = str.maketrans({
    "\u2018": "'", "\u2019": "'", "\u201a": "'", "\u201b": "'", "\u2032": "'",
    "\u201c": '"', "\u201d": '"', "\u201e": '"', "\u2033": '"',
    "\u2010": "-", "\u2011": "-", "\u2012": "-", "\u2013": "-", "\u2014": "-",
    "\u2015": "-", "\u2212": "-",
    "\u2026": "...", "\u2022": "-", "\u00b7": "-",
    "\u00a0": " ", "\u2009": " ", "\u200b": "",
    "\u00a3": "GBP ", "\u20ac": "EUR ", "\u00d7": "x",
})


def to_lcd_text(text):
    """Turn a headline into plain ASCII that the LCD can show."""
    text = html.unescape(text or "").translate(_REPLACEMENTS)
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    return " ".join(text.split())


# ---------------------------------------------------------------------------
# Feed list (external file with built-in fallback)
# ---------------------------------------------------------------------------
_SMART_QUOTES = str.maketrans({"\u201c": '"', "\u201d": '"', "\u2018": "'", "\u2019": "'"})


def parse_feed_text(text):
    """Turn the contents of a feeds file into a list of RSSFeed. Raises ValueError."""
    text = text.lstrip("\ufeff").strip()   # a BOM is added by some Windows editors
    if not text:
        raise ValueError("file is empty")

    items = []
    if text.startswith("["):
        text = text.translate(_SMART_QUOTES)
        try:
            data = json.loads(text)
        except ValueError:
            try:
                data = ast.literal_eval(text)   # the original format, which allowed a trailing comma
            except (ValueError, SyntaxError) as e:
                raise ValueError("can't read the feed list (%s)" % e)
        if not isinstance(data, list):
            raise ValueError("expected a list of feeds")
        for number, item in enumerate(data, 1):
            if not isinstance(item, dict) or "feed_name" not in item or "url" not in item:
                raise ValueError('feed %d needs "feed_name" and "url"' % number)
            items.append((str(item["feed_name"]).strip(), str(item["url"]).strip()))
    else:
        for number, line in enumerate(text.splitlines(), 1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if "|" not in line:
                raise ValueError("line %d: expected 'Name | URL'" % number)
            name, url = line.rsplit("|", 1)
            items.append((name.strip(), url.strip()))

    feeds = []
    for name, url in items:
        if not name or not url.lower().startswith(("http://", "https://")):
            raise ValueError("bad feed entry: %r %r" % (name, url))
        feeds.append(RSSFeed(name, url))
    if not feeds:
        raise ValueError("no feeds found")
    return feeds


class FeedSource(object):
    """The list of feeds, re-read from disk when the file changes."""

    def __init__(self, paths, defaults):
        self.paths = paths
        self.defaults = [RSSFeed(d["feed_name"], d["url"]) for d in defaults]
        self.feeds = list(self.defaults)
        self.path = None        # file the feeds came from (None = built-in list)
        self.error = None       # why the file could not be used, if it couldn't
        self._mtime = None
        self.reload()

    def _find(self):
        for path in self.paths:
            if os.path.isfile(path):
                return path
        return None

    def reload(self):
        """Re-read the file if it is new or has changed. Returns True if the list changed."""
        path = self._find()
        if path is None:
            changed = self.path is not None or self.error is not None
            self.path, self._mtime, self.error = None, None, None
            if changed:
                self.feeds = list(self.defaults)
            return changed
        try:
            mtime = os.path.getmtime(path)
            if path == self.path and mtime == self._mtime:
                return False
            self.path, self._mtime = path, mtime
            with open(path, "r", encoding="utf-8-sig") as handle:
                feeds = parse_feed_text(handle.read())
        except (OSError, ValueError) as e:     # UnicodeDecodeError is a ValueError
            self.error = "%s: %s" % (path, e)
            log.error("Feeds file not used - %s", self.error)
            return False                       # keep whatever list we already had
        self.error = None
        self.feeds = feeds
        log.info("Loaded %d feeds from %s", len(feeds), path)
        return True


# ---------------------------------------------------------------------------
# Downloading
# ---------------------------------------------------------------------------
def fetch_titles(url):
    """Download a feed and return a list of cleaned-up headlines ([] on any failure)."""
    try:
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(request, timeout=FETCH_TIMEOUT) as response:
            data = response.read(MAX_FEED_BYTES)
    except (OSError, ValueError, http.client.HTTPException) as e:
        log.warning("Could not fetch %s: %s", url, e)
        return []
    try:
        parsed = feedparser.parse(data)
        titles = [to_lcd_text(entry.get("title", "")) for entry in parsed.entries]
    except Exception as e:      # feedparser can choke on really broken feeds
        log.warning("Could not parse %s: %s", url, e)
        return []
    return [title for title in titles if title]


# ---------------------------------------------------------------------------
# LCD
# ---------------------------------------------------------------------------
class FeedViewer(object):
    def __init__(self, cad, scroll_delay=SCROLL_DELAY, hardware_scroll=False):
        self.cad = cad
        self.scroll_delay = scroll_delay
        self.hardware_scroll = hardware_scroll
        self.lcd_lock = threading.Lock()    # only one thread may touch the LCD at a time
        self._stop_event = None
        self._thread = None
        self.cad.lcd.backlight_on()
        self.cad.lcd.blink_off()
        self.cad.lcd.cursor_off()

    def start(self, feed):
        """Show a feed. Whatever was showing before is stopped (without waiting for it)."""
        self.stop()
        stop = threading.Event()
        thread = threading.Thread(target=self._update, args=(feed, stop), name="update")
        thread.daemon = True    # never keep the program alive on exit
        self._stop_event, self._thread = stop, thread
        thread.start()

    def stop(self, wait=False):
        if self._stop_event is not None:
            self._stop_event.set()
        if wait and self._thread is not None:
            self._thread.join(FETCH_TIMEOUT + 2)

    def terminate(self):
        self.stop(wait=True)
        with self.lcd_lock:
            self.cad.lcd.blink_off()
            self.cad.lcd.cursor_off()
            self.cad.lcd.backlight_off()
            self.cad.lcd.clear()

    def show(self, lines, stop=None, clear=False):
        """Write lines to the LCD. Returns False (and writes nothing) if `stop` has been set."""
        rows = Scroller(lines=lines, width=LCD_WIDTH, height=LCD_HEIGHT).rows()
        return self._write_rows(rows, stop, clear=clear)

    def _write_rows(self, rows, stop=None, shown=None, clear=False):
        """
        Write rows to the LCD, skipping any row that is the same as the one in `shown`
        (what is on the display already). Every character written is several SPI
        transfers, so redrawing only what changed keeps the scrolling steady.
        Returns False (and writes nothing) if `stop` has been set.
        """
        with self.lcd_lock:
            if stop is not None and stop.is_set():
                return False
            if clear:
                self.cad.lcd.clear()
                shown = None
            for number, row in enumerate(rows):
                if shown is None or shown[number] != row:
                    # Always set the position first: write() carries on from wherever
                    # the library thinks the cursor is, not from the top-left.
                    self.cad.lcd.set_cursor(0, number)
                    self.cad.lcd.write(row)
            return True

    def _update(self, feed, stop):
        """ running in a thread; rolling feeds to lcd"""
        name = to_lcd_text(feed.feed_name)
        titles = []
        position = 0
        next_fetch = 0.0

        if not self.show([name, "Loading..."], stop, clear=True):
            return
        while not stop.is_set():
            if time.monotonic() >= next_fetch:
                fresh = fetch_titles(feed.feed_url)
                if stop.is_set():
                    return
                if fresh:
                    titles, position = fresh, 0
                    next_fetch = time.monotonic() + REFRESH_SECONDS
                else:   # keep showing the old headlines, if there are any, and try again soon
                    next_fetch = time.monotonic() + RETRY_SECONDS

            if not titles:
                self.show([name, "No data"], stop)
                stop.wait(max(0.0, next_fetch - time.monotonic()))
                continue

            if position >= len(titles):
                position = 0
            self._scroll_headline(stop, name, titles[position])
            position += 1

    def _scroll_headline(self, stop, name, title):
        if self.hardware_scroll and len(title) > LCD_WIDTH:
            return self._scroll_headline_hardware(stop, name, title)
        scroller = Scroller(lines=[name, title], width=LCD_WIDTH, height=LCD_HEIGHT, space=SCROLL_SPACE)
        cycle = scroller.scroll_cycle()
        if not cycle:           # it all fits, so just hold it
            if self._write_rows(scroller.rows(), stop):
                stop.wait(HOLD_SECONDS)
            return
        shown = None
        next_tick = time.monotonic()
        for step in range(cycle * SCROLL_CYCLES):
            rows = scroller.rows()
            if not self._write_rows(rows, stop, shown):
                return
            shown = rows
            # Aim for a steady rate: time spent writing to the LCD is not added on top
            # of the delay (but if we fall behind we don't rush to catch up either).
            now = time.monotonic()
            if step == 0:
                next_tick = now + START_PAUSE
            else:
                next_tick = max(next_tick + self.scroll_delay, now)
            if stop.wait(max(0.0, next_tick - time.monotonic())):
                return
            scroller.advance()


    def _scroll_headline_hardware(self, stop, name, title):
        """
        Scroll using the LCD's own display-shift command (one command moves the whole
        display), instead of rewriting the characters, so there is no visible redraw.

        The controller remembers 40 characters per row and the display is a 16
        character window onto them. To scroll we write the character that is about to
        come into view (it is off-screen, so nobody sees it) and then shift the window
        by one. The shift moves *both* rows, so the feed name can't stay put: it
        scrolls along with the headline, repeating.
        """
        texts = [name + SCROLL_SPACE, title + SCROLL_SPACE]
        lcd = self.cad.lcd
        with self.lcd_lock:
            if stop.is_set():
                return
            lcd.clear()         # also puts the window back at the start
            for row, text in enumerate(texts):
                lcd.set_ddram_address(ROW_ADDRESS[row])
                for index in range(LCD_WIDTH):
                    lcd.send_data(ord(text[index % len(text)]))
        if stop.wait(START_PAUSE):
            return

        next_tick = time.monotonic()
        for step in range(len(texts[1]) * SCROLL_CYCLES):
            index = step + LCD_WIDTH            # the position about to scroll into view
            with self.lcd_lock:
                if stop.is_set():
                    return
                for row, text in enumerate(texts):
                    lcd.set_ddram_address(ROW_ADDRESS[row] + index % DDRAM_COLUMNS)
                    lcd.send_data(ord(text[index % len(text)]))
                lcd.move_left()
            next_tick = max(next_tick + self.scroll_delay, time.monotonic())
            if stop.wait(max(0.0, next_tick - time.monotonic())):
                return
        with self.lcd_lock:     # put the window back, ready for ordinary writes
            if not stop.is_set():
                lcd.clear()


class RSSController(object):
    def __init__(self, cad, source, scroll_delay=SCROLL_DELAY, hardware_scroll=False):
        self.source = source
        self.feed_index = 0
        self.lock = threading.Lock()
        self.viewer = FeedViewer(cad, scroll_delay, hardware_scroll)
        with self.lock:
            self._show_current()

    def _show_current(self):
        feeds = self.source.feeds
        self.feed_index %= len(feeds)
        self.viewer.start(feeds[self.feed_index])

    def _step(self, delta):
        with self.lock:
            self.source.reload()
            self.feed_index += delta
            self._show_current()

    def restart(self):
        """Show the current feed again from the start."""
        self._step(0)

    def next_feed(self, event=None):
        self._step(1)

    def previous_feed(self, event=None):
        self._step(-1)

    def message(self, text):
        """Stop the ticker and show a message."""
        with self.lock:
            self.viewer.stop(wait=True)
            self.viewer.show(text.split("\n"), clear=True)

    def stop(self):
        with self.lock:
            self.viewer.terminate()


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------
def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="RSS ticker for a Raspberry Pi with a PiFace CAD")
    parser.add_argument("--feeds", metavar="FILE",
                        help="feeds file to use instead of the default locations")
    parser.add_argument("--scroll-delay", type=float, default=SCROLL_DELAY, metavar="SECONDS",
                        help="pause between scroll steps (default %(default)s)")
    parser.add_argument("--smooth", action="store_true",
                        help="scroll with the LCD's own shift command: no visible redraw, but "
                             "the feed name scrolls along with the headline")
    parser.add_argument("--no-shutdown", action="store_true",
                        help="the shutdown button just exits instead of shutting the Pi down")
    return parser.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        import pifacecad
    except ImportError:
        sys.exit("The pifacecad module is missing! Please install the PiFace CAD software.")

    source = FeedSource([args.feeds] if args.feeds else CONFIG_PATHS, DEFAULT_FEEDS)
    cad = pifacecad.PiFaceCAD()

    exit_event = threading.Event()
    shutdown_requested = threading.Event()

    def request_exit(signum=None, frame=None):
        if exit_event.is_set():     # a second Ctrl-C / SIGTERM: don't wait for a tidy exit
            os._exit(130)
        exit_event.set()

    def request_shutdown(event=None):
        log.info("Button %d: shutdown", BUTTON_SHUTDOWN)
        shutdown_requested.set()
        exit_event.set()

    def logged(name, action):
        def handler(event=None):
            log.info("Button: %s", name)
            action()
        return handler

    controller = None
    listener = None
    listener_active = False
    do_shutdown = False
    try:
        controller = RSSController(cad, source, args.scroll_delay, args.smooth)
        listener = pifacecad.SwitchEventListener(chip=cad)

        if source.error:    # tell the user, then carry on with the built-in feeds
            controller.message("Feeds file error\nUsing defaults")
            exit_event.wait(3)
            controller.restart()

        listener.register(BUTTON_SHUTDOWN, pifacecad.IODIR_ON, request_shutdown)
        listener.register(BUTTON_PREVIOUS, pifacecad.IODIR_ON, logged("previous feed", controller.previous_feed))
        listener.register(BUTTON_NEXT, pifacecad.IODIR_ON, logged("next feed", controller.next_feed))
        listener.activate()
        listener_active = True

        # These handlers must only be installed *after* activate(): it starts the
        # button-detector as a separate (forked) process, and listener.deactivate()
        # stops that with SIGTERM. A child that inherited our handlers would ignore
        # SIGTERM, and deactivate() (so Ctrl-C and the shutdown button) would hang.
        signal.signal(signal.SIGINT, request_exit)
        signal.signal(signal.SIGTERM, request_exit)

        while not exit_event.wait(1):   # wait until exit
            pass
    finally:
        if listener_active:
            listener.deactivate()
        if controller is not None:
            do_shutdown = shutdown_requested.is_set() and not args.no_shutdown
            if do_shutdown:
                controller.message("Shutdown In %d" % SHUTDOWN_DELAY)
                time.sleep(SHUTDOWN_DELAY)
            controller.stop()

    if do_shutdown:
        subprocess.call(["sudo", "shutdown", "-h", "now"])


if __name__ == "__main__":
    main()
