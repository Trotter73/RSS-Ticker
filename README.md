# RSS-Ticker
An RSS ticker for use with a Pi & PiFace CAD HAT.

It scrolls headlines from a list of RSS/Atom feeds across the 16x2 LCD.

## Install
The `feedparser` module is required. On current Raspberry Pi OS, `pip` refuses to install into the system Python, so use apt:

    sudo apt install python3-feedparser

(or `pip install feedparser` inside a virtual environment). The PiFace CAD software (`pifacecad`) must also be installed.

The original PiFace packages no longer install or run reliably on current Raspberry Pi OS (the buttons need a newer GPIO numbering scheme, `distutils` is gone, and `lirc` is a hard requirement). Fixed forks work with this ticker; install them, with `feedparser`, in one virtual environment (and enable SPI with `sudo raspi-config`):

    python3 -m venv --system-site-packages ~/piface-venv
    ~/piface-venv/bin/pip install git+https://github.com/Trotter73/pifacecad feedparser
    ~/piface-venv/bin/python RSSFeed-Multi.py

The forks are https://github.com/Trotter73/pifacecad and https://github.com/Trotter73/pifacecommon (the infra-red remote support is optional and not needed here).

## Run

    python3 RSSFeed-Multi.py

Options:

| Option | Meaning |
| --- | --- |
| `--feeds FILE` | use this feeds file instead of the default locations |
| `--scroll-delay SECONDS` | pause between scroll steps (default 0.15) |
| `--spi-speed HZ` | SPI clock for the display (library default 100000). With the fixed `pifacecad` fork, try `1000000` for faster, smoother updates |
| `--backlight-timeout MINUTES` | turn the backlight off after this many minutes without a button press (default 0, meaning never). Any rocker press turns it back on |
| `--no-shutdown` | the shutdown button just exits instead of shutting the Pi down |

`RSSFeed-Multi-Ext.py` is kept so existing start-up scripts keep working; it just runs `RSSFeed-Multi.py`.

## Buttons
* Rocker switch (left / right): previous / next feed. If the backlight is off, the first press only turns it back on (so is the press in the middle of the rocker); the next one changes feed.
* Button 0 (the one furthest from button 4): backlight on / off. With `--backlight-timeout`, the backlight also goes off by itself after that many minutes without a button press.
* Button 4 (the one on its own): shut the Pi down (or just exit with `--no-shutdown`). Ctrl-C and `systemctl stop` also clear the display and exit cleanly.

## Feeds file
The feeds are read from the first of these that exists, so you can edit them on any computer by putting the SD card in a reader:

1. `/boot/firmware/rss-feeds.txt` (Raspberry Pi OS Bookworm and later - this is the FAT partition)
2. `/boot/rss-feeds.txt` (older Raspberry Pi OS)
3. `rss-feeds.txt` next to the script

If there is no file, or it can't be read, a built-in list is used and a broken file is reported on the LCD and in the log. The file is checked again each time you switch feed, so changes appear without restarting.

Either of these formats works (see `rss-feeds.txt` in this repo for the second):

    # one feed per line: Name | URL
    BBC News - UK | https://feeds.bbci.co.uk/news/rss.xml?edition=uk
    Pi Blog | https://www.raspberrypi.org/blog/feed/

    [{"feed_name": "BBC News - UK", "url": "https://feeds.bbci.co.uk/news/rss.xml?edition=uk"},
     {"feed_name": "Pi Blog", "url": "https://www.raspberrypi.org/blog/feed/"}]

Notepad's UTF-8 BOM and Windows line endings are fine.

## How it behaves
* Each feed is downloaded in the background (10 second timeout) and refreshed every 15 minutes. If the network is down the last headlines keep scrolling, or "No data" is shown until it comes back.
* Headlines are converted to plain ASCII (curly quotes, dashes, accents, the pound sign...) because the LCD can't show them.
* A headline that fits on the display is held for a few seconds. A longer one scrolls twice, then the next one is shown.
* Problems are written to the log (`journalctl -u rss-ticker` if you run it as a service).

## Running at boot
An example systemd service, saved as `/etc/systemd/system/rss-ticker.service` (adjust the path to wherever you put the files):

    [Unit]
    Description=RSS ticker
    After=network-online.target
    Wants=network-online.target

    [Service]
    ExecStart=/home/pi/piface-venv/bin/python /home/pi/RSS-Ticker/RSSFeed-Multi.py --scroll-delay 0.25 --spi-speed 1000000
    Restart=on-failure

    [Install]
    WantedBy=multi-user.target

then `sudo systemctl enable --now rss-ticker`. (Use `/usr/bin/python3` instead if you installed the PiFace software system-wide.)

The two options on the `ExecStart` line are a good starting point with the fixed `pifacecad` fork on an original Pi B: a scroll step every 0.25 s and the SPI clock at 1 MHz look smooth and leave most of the CPU free. Leave them off to get the plain defaults, and see the options table above to tune them. After editing the service file run `sudo systemctl daemon-reload && sudo systemctl restart rss-ticker`.

## Credits
`lcdScroll.py` is originally by Eric Pavey, 2014-02-08, http://www.akeric.com/blog . Some mods by Martin Coleman to get it to run on Python 3.
`RSSFeed-Multi.py` is by Martin Coleman, with major contributions by Raspberry Pi forum user ghp.
`old/lcdScroll-RSS.py` is the original single-feed prototype.
