#!/usr/bin/python3
"""
lcdScroll.py
Author             :  Eric Pavey. Updated for Python 3, Martin Coleman.
Creation Date      :  2014-02-08
Modified Date      :  18/12/2026
Blog               :  http://www.akeric.com/blog

Free and open for all to use.  But put credit where credit is due.

OVERVIEW:-----------------------------------------------------------------------
Create scrolling text on a LCD display.  Designed to work on the the
Adafruit LCD  + keypad, but it's not tied to any specific hardware, and should
work on a LCD of any size.

Every line is padded with spaces to the width of the display, so a short line
fully overwrites whatever was previously shown on that row.
"""


class Scroller(object):
    """
    Object designed to auto-scroll text on a LCD screen.  Every time the scroll()
    method is called to, it will scroll the text from right to left by one character
    on any line that is greater than the provided width.
    If the lines ever need to be reset \\ updated, call to the setLines() method.
    """
    def __init__(self, lines=None, space=" :: ", width=16, height=2):
        """
        Instance a LCD scroller object.

        Parameters:
        lines : list / string : Default empty : If a list is passed in, each
            entry in the list is a  string that should be displayed on the LCD,
            one line after the next.  If a string, it will be split by any embedded
            linefeed \\n characers into a list of multiple lines .
            Ultimately, the number of entries in this list must be equal to or
            less than the height argument.
        space : string : Default " :: " : If a given line is longer than the width
            argument, this string will be added to the end to help designate the
            end of the line has been hit during the scroll.
        width : int : Default 16 : The width of the LCD display, number of columns.
        height : int : Default 2 : the height of the LCD, number of rows.
        """
        self.width = width
        self.height = height
        self.space = space
        self.setLines(lines if lines is not None else [])

    def setLines(self, lines):
        """
        Set (for the first time) or reset (at any time) the lines to display.
        Sets self.lines.  The list that is passed in is not modified.

        Parameters:
        lines : list : Each entry in the list is a string
            that should be displayed on the LCD, one line after the next.  The
            number of entries in this list must be equal to or less than the
            height argument.  Missing lines are shown as blank rows.
        """
        # Just in case a string is passed in, turn it into a list, and split
        # by any linefeed chars:
        if isinstance(lines, str):
            lines = lines.split("\n")
        elif not isinstance(lines, (list, tuple)):
            raise TypeError("Argument passed to lines parameter must be list, instead got: %s" % type(lines))
        if len(lines) > self.height:
            raise ValueError("Have more lines to display (%s) than you have lcd rows (%s)" % (len(lines), self.height))
        padded = list(lines) + [""] * (self.height - len(lines))
        # If the line is over the width, add in the extra spaces to help separate
        # the scroll:
        self.lines = [ln + self.space if len(ln) > self.width else ln for ln in padded]

    def scroll_cycle(self):
        """
        Return : int : The number of scroll() calls needed for the longest
            scrolling line to get back to where it started.  0 if no line is
            wider than the display (i.e. nothing scrolls).
        """
        return max([len(ln) for ln in self.lines if len(ln) > self.width] or [0])

    def rows(self):
        """
        Return : list of strings : What to show on each row right now, without
            scrolling.  Every row is clipped *and padded* to self.width, so that
            it fully overwrites the previous contents.  Handy for only redrawing
            the rows that changed (writing to an LCD is slow).
        """
        return [ln[:self.width].ljust(self.width) for ln in self.lines]

    def current(self):
        """
        Return : string : The message to display right now, without scrolling.
            Each line is separated by the \\n (linefeed) character that the
            Adafruit LCD expects.  See rows().
        """
        return "\n".join(self.rows())

    def advance(self):
        """Scroll the text by one character, without returning anything."""
        self.lines = [ln[1:] + ln[0] if len(ln) > self.width else ln
                      for ln in self.lines]

    def scroll(self):
        """
        Scroll the text by one character from right to left each time this is
        called to.

        Return : string : The message to display to the LCD, see current().
        """
        self.advance()
        return self.current()
