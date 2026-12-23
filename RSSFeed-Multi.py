#!/usr/bin/python3
"""
RSSFeed-Multi.py
Author             :  Martin Coleman with major contributions by Raspberry Pi forum user ghp
Creation Date      :  22/02/2022

Free and open for all to use.  But put credit where credit is due.

Use the rocker switch to flip between feeds, button 4 (the one on it's own) will shutdown,
and button 0 (the one furthest from it) turns the backlight on and off.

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
import contextlib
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

SHUTDOWN_DELAY = 5       # seconds the "Shutdown In 5" message is shown
BUTTON_BACKLIGHT = 0     # the button furthest from the shutdown button: backlight on/off
BUTTON_SHUTDOWN = 4      # the button on its own
BUTTON_ROCKER_PRESS = 5  # rocker switch, pressed in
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
    def __init__(self, cad, scroll_delay=SCROLL_DELAY):
        self.cad = cad
        self.scroll_delay = scroll_delay
        self.lcd_lock = threading.Lock()    # only one thread may touch the LCD at a time
        self._stop_event = None
        self._thread = None
        self.backlight = True
        self.last_activity = time.monotonic()    # the last button press (or start-up)
        self.cad.lcd.backlight_on()
        self.cad.lcd.blink_off()
        self.cad.lcd.cursor_off()

    def touch(self):
        """Note that a button was pressed, which restarts the backlight timeout."""
        self.last_activity = time.monotonic()

    def backlight_off_if_idle(self, seconds):
        """Turn the backlight off if no button has been pressed for `seconds`.
        Returns True if it did."""
        with self.lcd_lock:
            if self.backlight and time.monotonic() - self.last_activity >= seconds:
                self.backlight = False
                self.cad.lcd.backlight_off()
                return True
            return False

    def toggle_backlight(self):
        """Turn the backlight off if it is on, and on if it is off. Returns True if it is now on."""
        with self.lcd_lock:
            self.backlight = not self.backlight
            if self.backlight:
                self.cad.lcd.backlight_on()
            else:
                self.cad.lcd.backlight_off()
            return self.backlight

    def wake(self):
        """Turn the backlight on if it is off. Returns True if it had been off."""
        with self.lcd_lock:
            if self.backlight:
                return False
            self.backlight = True
            self.cad.lcd.backlight_on()
            return True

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
            # With the fixed pifacecad fork, everything inside batched() goes to the SPI
            # bus in a single system call, which matters a lot on a slow Pi.
            batched = getattr(self.cad.lcd, "batched", None)
            with (batched() if batched else contextlib.nullcontext()):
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
        scroller = Scroller(lines=[name, title], width=LCD_WIDTH, height=LCD_HEIGHT)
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


class RSSController(object):
    def __init__(self, cad, source, scroll_delay=SCROLL_DELAY):
        self.source = source
        self.feed_index = 0
        self.lock = threading.Lock()
        self.viewer = FeedViewer(cad, scroll_delay)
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
    parser.add_argument("--spi-speed", type=int, default=None, metavar="HZ",
                        help="SPI clock for the PiFace CAD (library default is 100000; "
                             "try 1000000 with the fixed pifacecad fork for faster display updates)")
    parser.add_argument("--backlight-timeout", type=float, default=0, metavar="MINUTES",
                        help="turn the backlight off after this many minutes without a button "
                             "press; any rocker press turns it back on (default 0 = never)")
    parser.add_argument("--no-shutdown", action="store_true",
                        help="the shutdown button just exits instead of shutting the Pi down")
    args = parser.parse_args(argv)
    if args.backlight_timeout < 0:
        parser.error("--backlight-timeout must not be negative")
    return args


def main(argv=None):
    args = parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        import pifacecad
    except ImportError:
        sys.exit("The pifacecad module is missing! Please install the PiFace CAD software.")

    source = FeedSource([args.feeds] if args.feeds else CONFIG_PATHS, DEFAULT_FEEDS)
    cad = pifacecad.PiFaceCAD()
    if args.spi_speed:
        cad.speed_hz = args.spi_speed  # read on every SPI transfer, so this works with any pifacecad version
        logging.info("SPI speed set to %d Hz", args.spi_speed)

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

    def toggle_backlight(event=None):
        controller.viewer.touch()
        on = controller.viewer.toggle_backlight()
        log.info("Button %d: backlight %s", BUTTON_BACKLIGHT, "on" if on else "off")

    def wakes_backlight(name, action=None):
        """A rocker press that lights a dark display does only that; once it is lit,
        the same press does its normal job."""
        def handler(event=None):
            controller.viewer.touch()
            if controller.viewer.wake():
                log.info("Button: %s (backlight on)", name)
            else:
                log.info("Button: %s", name)
                if action is not None:
                    action()
        return handler

    controller = None
    listener = None
    listener_active = False
    do_shutdown = False
    try:
        controller = RSSController(cad, source, args.scroll_delay)
        listener = pifacecad.SwitchEventListener(chip=cad)

        if source.error:    # tell the user, then carry on with the built-in feeds
            controller.message("Feeds file error\nUsing defaults")
            exit_event.wait(3)
            controller.restart()

        listener.register(BUTTON_SHUTDOWN, pifacecad.IODIR_ON, request_shutdown)
        listener.register(BUTTON_BACKLIGHT, pifacecad.IODIR_ON, toggle_backlight)
        listener.register(BUTTON_ROCKER_PRESS, pifacecad.IODIR_ON, wakes_backlight("rocker press"))
        listener.register(BUTTON_PREVIOUS, pifacecad.IODIR_ON, wakes_backlight("previous feed", controller.previous_feed))
        listener.register(BUTTON_NEXT, pifacecad.IODIR_ON, wakes_backlight("next feed", controller.next_feed))
        listener.activate()
        listener_active = True

        # These handlers must only be installed *after* activate(): it starts the
        # button-detector as a separate (forked) process, and listener.deactivate()
        # stops that with SIGTERM. A child that inherited our handlers would ignore
        # SIGTERM, and deactivate() (so Ctrl-C and the shutdown button) would hang.
        signal.signal(signal.SIGINT, request_exit)
        signal.signal(signal.SIGTERM, request_exit)

        idle_seconds = args.backlight_timeout * 60
        while not exit_event.wait(1):   # wait until exit
            if idle_seconds > 0 and controller.viewer.backlight_off_if_idle(idle_seconds):
                log.info("No button pressed for %g minutes: backlight off", args.backlight_timeout)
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
