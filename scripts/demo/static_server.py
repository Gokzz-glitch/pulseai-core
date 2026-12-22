#!/usr/bin/env python3
"""Tiny static file server for the built dashboard (frontend/dist) when Docker/nginx is not used.

    python scripts/demo/static_server.py --root frontend/dist --port 8080

Standard library only. Binds to 127.0.0.1 unless --bind says otherwise. It serves files, falls back to
index.html for paths without a file extension (single-page app), and sends the same kind of
security headers the nginx front door sends (no framing, no sniffing, no referrer) plus
Cache-Control: no-store for index.html. It is NOT a reverse proxy: the dashboard must be built with
VITE_BACKEND_URL pointing at the backend (scripts/run_local.sh does that) and the backend must allow
this origin in CORS_ALLOW_ORIGINS. Do not expose it beyond loopback.
"""
from __future__ import annotations

import argparse
import functools
import http.server
import os
import sys
from pathlib import Path


class Handler(http.server.SimpleHTTPRequestHandler):
    def end_headers(self) -> None:  # noqa: D401 - http.server hook
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        path = self.path.split("?", 1)[0]
        if path.startswith("/assets/"):
            self.send_header("Cache-Control", "public, max-age=31536000, immutable")
        else:
            self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def send_head(self):  # SPA fallback: unknown extension-less path -> index.html
        path = self.translate_path(self.path)
        if not os.path.exists(path) and "." not in os.path.basename(self.path.split("?", 1)[0]):
            self.path = "/index.html"
        return super().send_head()

    def log_message(self, fmt: str, *args) -> None:  # no query strings in logs (they can carry identifiers)
        sys.stderr.write("%s \"%s\" %s\n" % (self.address_string(), self.requestline.split("?", 1)[0], args[1] if len(args) > 1 else ""))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", default="frontend/dist")
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--bind", default="127.0.0.1")
    a = ap.parse_args()
    root = Path(a.root).resolve()
    if not (root / "index.html").is_file():
        print(f"static_server: {root}/index.html not found (build the dashboard first: cd frontend && npm ci && npm run build)",
              file=sys.stderr)
        return 2
    handler = functools.partial(Handler, directory=str(root))
    with http.server.ThreadingHTTPServer((a.bind, a.port), handler) as srv:
        print(f"serving {root} on http://{a.bind}:{a.port}", flush=True)
        try:
            srv.serve_forever()
        except KeyboardInterrupt:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
