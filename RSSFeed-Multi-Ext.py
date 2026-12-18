#!/usr/bin/python3
"""
RSSFeed-Multi-Ext.py

Kept so existing start-up scripts and services keep working.  The external
feeds file support from this version now lives in RSSFeed-Multi.py, which
does everything this script used to do.
"""
import os
import runpy

runpy.run_path(os.path.join(os.path.dirname(os.path.abspath(__file__)), "RSSFeed-Multi.py"),
               run_name="__main__")
