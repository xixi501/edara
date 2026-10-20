"""Explicit local-only test Subject service with durable reception/result facts.

The process reads one JSON control command per stdin line. A blocked response is
released by {"action":"release","request_id":N}; no sleep establishes ordering.
Every received request is inserted, including repeated identical wire bytes.
Start explicitly with python -m edara.framework.providers.subject_fixture.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--database", required=True)
    parser.add_argument("--mode", choices=("normal", "disconnect", "barrier", "exit", "malformed", "redirect"), default="normal")
    args = parser.parse_args()
    database = Path(args.database)
    database.parent.mkdir(parents=True, exist_ok=True)
    locks = threading.RLock()
    barriers = {}
    with sqlite3.connect(database) as db:
        db.executescript("""
            PRAGMA journal_mode=WAL;
            PRAGMA synchronous=FULL;
            CREATE TABLE IF NOT EXISTS receptions(
                request_id INTEGER PRIMARY KEY AUTOINCREMENT, body BLOB NOT NULL,
                path TEXT NOT NULL, headers TEXT NOT NULL, response BLOB,
                response_created INTEGER NOT NULL DEFAULT 0);
        """)

    def emit(value):
        with locks:
            print(json.dumps(value), flush=True)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            with sqlite3.connect(database) as db:
                cursor = db.execute("INSERT INTO receptions(body,path,headers) VALUES(?,?,?)",
                                    (body, self.path, json.dumps(dict(self.headers))))
                request_id = cursor.lastrowid
            barrier = threading.Event()
            with locks:
                barriers[request_id] = barrier
            emit({"received": request_id})
            if args.mode == "exit":
                os._exit(73)
            if args.mode == "disconnect":
                self.close_connection = True
                return
            if args.mode == "barrier":
                barrier.wait()
            if args.mode == "malformed":
                response = b"{broken response"
            else:
                # Depends only on actual visible request, never an expected answer or hidden truth.
                probability = (int(hashlib.sha256(body).hexdigest()[:8], 16) % 99 + 1) / 100
                response = json.dumps({"probability": probability,
                                       "metering": {"cost_microusd": 20, "input_tokens": len(body),
                                                    "output_tokens": 8}}, sort_keys=True).encode("utf-8")
            with sqlite3.connect(database) as db:
                db.execute("UPDATE receptions SET response=?,response_created=1 WHERE request_id=?",
                           (response, request_id))
            emit({"result": request_id})
            try:
                self.send_response(307 if args.mode == "redirect" else 200)
                if args.mode == "redirect":
                    self.send_header("Location", "/subject")
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(response)))
                self.end_headers()
                self.wfile.write(response)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    emit({"endpoint": f"http://127.0.0.1:{server.server_port}/subject"})
    for line in sys.stdin:
        command = json.loads(line)
        if command["action"] == "release":
            with locks:
                barriers[command["request_id"]].set()
        elif command["action"] == "stop":
            break
    server.shutdown()
    server.server_close()


if __name__ == "__main__":
    main()
