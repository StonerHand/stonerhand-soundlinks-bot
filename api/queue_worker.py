"""Retired endpoint. A former scheduler can never deliver a message."""

from http.server import BaseHTTPRequestHandler


class handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(410)
        self.end_headers()

    do_POST = do_GET
