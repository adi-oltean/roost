#!/usr/bin/env python3
"""Serve a folder the way GitHub Pages does, for checking the demo site before
it is published: /t is t.html, a folder is its index.html, the query is
ignored, and nothing else is done.   demo_serve.py <folder> <port>"""
import sys
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


class Pages(SimpleHTTPRequestHandler):
    def translate_path(self, path):
        f = Path(super().translate_path(path))
        if not f.exists() and f.with_suffix(".html").exists() and not f.suffix:
            return str(f.with_suffix(".html"))
        return str(f)

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", int(sys.argv[2])), partial(Pages, directory=sys.argv[1])).serve_forever()
