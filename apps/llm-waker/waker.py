#!/usr/bin/env python3
"""OpenAI-compatible front for the rockmachine LLM, with Wake-on-LAN.

Requests to /v1/* go to the llm Service when it is serving. When it is not:
  - UPS on battery (NUT ups.status has OB), or NUT unreachable: no packet, 503.
  - UPS on mains: send a Wake-on-LAN magic packet (at most once per WOL_MIN_INTERVAL), 503.
  - llm reachable but /health not 200 (model still loading): 503, no packet.

Stdlib only, so the stock python image runs it. Runs with hostNetwork on nuc-01 so
the broadcast reaches the LAN. Logs one line per decision to stdout.
"""
import http.client
import json
import os
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

UPSTREAM_HOST = os.environ.get("LLM_HOST", "llm.home-apps.svc.cluster.local")
UPSTREAM_PORT = int(os.environ.get("LLM_PORT", "8080"))
NUT_HOST = os.environ.get("NUT_HOST", "nut.home-apps.svc.cluster.local")
NUT_PORT = int(os.environ.get("NUT_PORT", "3493"))
NUT_UPS = os.environ.get("NUT_UPS", "bluetti")  # ups.conf name in apps/nut/app.yaml
WOL_MAC = os.environ.get("WOL_MAC", "3c:6a:d2:7a:6c:79")
WOL_BROADCAST = os.environ.get("WOL_BROADCAST", "192.168.88.255")
WOL_MIN_INTERVAL = int(os.environ.get("WOL_MIN_INTERVAL", "300"))
LISTEN_PORT = int(os.environ.get("PORT", "8090"))

HOP_BY_HOP = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailers", "transfer-encoding", "upgrade", "content-length", "host",
}

_wol_lock = threading.Lock()
_last_wol = 0.0
_last_state = {"state": "unknown", "ups": None, "last_wol_unix": None}


def log(msg):
    print(time.strftime("%Y-%m-%dT%H:%M:%S"), msg, file=sys.stdout, flush=True)


def llm_health():
    """'ready', 'loading' (TCP up, /health not 200) or 'down'."""
    try:
        c = http.client.HTTPConnection(UPSTREAM_HOST, UPSTREAM_PORT, timeout=2)
        c.request("GET", "/health")
        r = c.getresponse()
        r.read()
        c.close()
        return "ready" if r.status == 200 else "loading"
    except OSError:
        return "down"


def ups_status():
    """Returns the NUT ups.status flags (e.g. 'OL CHRG') or None if NUT can't be read."""
    try:
        with socket.create_connection((NUT_HOST, NUT_PORT), timeout=3) as s:
            s.sendall(f"GET VAR {NUT_UPS} ups.status\n".encode())
            reply = s.recv(1024).decode(errors="replace").strip()
    except OSError as e:
        log(f"nut unreachable: {e}")
        return None
    # Expected: VAR <ups> ups.status "OL CHRG"
    if not reply.startswith("VAR ") or '"' not in reply:
        log(f"nut unexpected reply: {reply!r}")
        return None
    return reply.split('"')[1]


def send_wol():
    mac = bytes.fromhex(WOL_MAC.replace(":", "").replace("-", ""))
    packet = b"\xff" * 6 + mac * 16
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        s.sendto(packet, (WOL_BROADCAST, 9))


def wake_if_allowed():
    """Called when the LLM is down. Returns the state name for the 503 body."""
    global _last_wol
    status = ups_status()
    _last_state["ups"] = status
    if status is None:
        return "blocked-nut-unreachable"
    if "OB" in status.split():
        return "blocked-on-battery"
    with _wol_lock:
        if time.time() - _last_wol < WOL_MIN_INTERVAL:
            return "waking"
        send_wol()
        _last_wol = time.time()
        _last_state["last_wol_unix"] = int(_last_wol)
    log(f"sent Wake-on-LAN to {WOL_MAC} via {WOL_BROADCAST}")
    return "waking"


def json_503(handler, state, detail):
    _last_state["state"] = state
    body = json.dumps({"error": "llm unavailable", "state": state, "detail": detail}).encode()
    handler.send_response(503)
    handler.send_header("Content-Type", "application/json")
    handler.send_header("Retry-After", "60")
    handler.send_header("Content-Length", str(len(body)))
    handler.send_header("Connection", "close")
    handler.end_headers()
    handler.wfile.write(body)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"
    server_version = "llm-waker/1"

    def log_message(self, fmt, *args):
        return  # decisions are logged explicitly

    def do_GET(self):
        if self.path == "/healthz":
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"ok")
            return
        if self.path == "/status":
            body = json.dumps(_last_state).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.route()

    def do_POST(self):
        self.route()

    def route(self):
        if not self.path.startswith("/v1/"):
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        health = llm_health()
        if health == "ready":
            _last_state["state"] = "up"
            self.proxy()
        elif health == "loading":
            json_503(self, "loading", "model is still loading")
        else:
            state = wake_if_allowed()
            json_503(self, state, f"llm down; ups={_last_state['ups']}")

    def proxy(self):
        length = int(self.headers.get("Content-Length", "0") or 0)
        body = self.rfile.read(length) if length else None
        headers = {k: v for k, v in self.headers.items() if k.lower() not in HOP_BY_HOP}
        try:
            c = http.client.HTTPConnection(UPSTREAM_HOST, UPSTREAM_PORT, timeout=600)
            c.request(self.command, self.path, body=body, headers=headers)
            r = c.getresponse()
        except OSError as e:
            json_503(self, "down", f"proxy failed: {e}")
            return
        self.send_response(r.status)
        for k, v in r.getheaders():
            if k.lower() not in HOP_BY_HOP:
                self.send_header(k, v)
        # No Content-Length and Connection: close, so streamed (SSE) replies pass through as they arrive.
        self.send_header("Connection", "close")
        self.end_headers()
        try:
            while True:
                chunk = r.read1(8192)
                if not chunk:
                    break
                self.wfile.write(chunk)
                self.wfile.flush()
        finally:
            c.close()


if __name__ == "__main__":
    log(f"llm-waker on :{LISTEN_PORT} -> {UPSTREAM_HOST}:{UPSTREAM_PORT}, NUT {NUT_HOST}:{NUT_PORT} ups={NUT_UPS}")
    ThreadingHTTPServer(("0.0.0.0", LISTEN_PORT), Handler).serve_forever()
