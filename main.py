#!/usr/bin/env python3
"""copybot: поллер + веб-дашборд в одном процессе."""
import json, os, sys, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import os
from pathlib import Path


def _load_env():
    for p in (Path(__file__).resolve().parent / ".env",):
        if p.exists():
            for line in p.read_text().splitlines():
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_env()
import core
import live
from pathlib import Path

HERE = Path(__file__).resolve().parent

PORT = 3010

class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        try:
            path = self.path.split("?")[0]
            if path == "/api/stats":
                body, ct = json.dumps(core.compute_stats(), ensure_ascii=False).encode(), "application/json; charset=utf-8"
            elif path == "/api/events":
                rows = core.q("SELECT ts,level,msg FROM events ORDER BY rowid DESC LIMIT 300")
                body, ct = json.dumps([dict(r) for r in rows], ensure_ascii=False).encode(), "application/json; charset=utf-8"
            elif path == "/api/live":
                body, ct = json.dumps(live.api_state(), ensure_ascii=False).encode(), "application/json; charset=utf-8"
            elif path in ("/", "/index.html"):
                body, ct = (HERE / "dashboard.html").read_bytes(), "text/html; charset=utf-8"
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", ct)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except Exception as e:
            core.log("error", f"http: {e!r}")
            try:
                self.send_error(500)
            except Exception:
                pass


    def _json(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        try:
            path = self.path.split("?")[0]
            if path == "/api/live/stop":
                live.stop_manual()
                self._json(200, {"ok": True, "state": live.STATUS["state"]})
            elif path == "/api/live/start":
                tok = os.environ.get("COPYBOT_ADMIN_TOKEN")
                if not tok or self.headers.get("X-Token") != tok:
                    self._json(403, {"ok": False, "error": "forbidden"})
                    return
                live.start_manual()
                self._json(200, {"ok": True, "state": live.STATUS["state"]})
            else:
                self.send_error(404)
        except Exception as e:
            core.log("error", f"http post: {e!r}")
            try:
                self.send_error(500)
            except Exception:
                pass


def main():
    cfg = core.load_config()
    if cfg.get("mode") != "paper":
        print("live mode not implemented yet")
        sys.exit(1)
    core.db()
    live.init()
    stop = threading.Event()
    threading.Thread(target=core.poll_loop, args=(cfg, stop), daemon=True, name="poller").start()
    threading.Thread(target=core.maint_loop, args=(stop,), daemon=True, name="maint").start()
    srv = ThreadingHTTPServer(("0.0.0.0", PORT), H)
    core.log("info", f"copybot запущен (paper), дашборд http://0.0.0.0:{PORT}/")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()


if __name__ == "__main__":
    main()
