#!/usr/bin/env python3
"""Prometheus exporter for the Intel iGPU on nuc-01 (i915), built on intel_gpu_top -J.

intel_gpu_top runs as a child process and prints a stream of JSON samples. This script
keeps the newest sample and serves it at :9111/metrics. Standard library only. The
container installs intel-gpu-tools before starting this (see deployment.yaml).

Metrics:
  intel_gpu_exporter_up                 1 while samples arrive, else 0
  intel_gpu_sample_age_seconds          seconds since the last sample
  intel_gpu_engine_busy_percent{engine} busy % per engine (Render/3D, Blitter, Video, ...)
  intel_gpu_frequency_mhz{type}         actual / requested clock
  intel_gpu_power_watts{domain}         GPU / Package power
  intel_gpu_rc6_percent                 RC6 residency (idle time, higher = more idle)
"""
import json
import os
import re
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(os.environ.get("PORT", "9111"))
SAMPLE_MS = os.environ.get("SAMPLE_MS", "1000")
MAX_BUFFER = 1_000_000  # bytes; drop a runaway partial object rather than grow forever

_lock = threading.Lock()
_latest = {}
_last_sample = 0.0
_up = 0


def _consume(stream):
    """Yield each complete top-level JSON object in a text stream of intel_gpu_top output."""
    decoder = json.JSONDecoder()
    buf = ""
    for line in stream:
        buf += line
        while True:
            start = buf.find("{")
            if start < 0:
                buf = ""
                break
            try:
                obj, end = decoder.raw_decode(buf, start)
            except json.JSONDecodeError:
                buf = buf[start:]
                if len(buf) > MAX_BUFFER:
                    buf = ""
                break
            buf = buf[end:]
            yield obj


def _reader():
    global _latest, _last_sample, _up
    while True:
        try:
            with open("/tmp/intel_gpu_top.err", "w") as err:
                proc = subprocess.Popen(
                    ["intel_gpu_top", "-J", "-s", SAMPLE_MS],
                    stdout=subprocess.PIPE,
                    stderr=err,
                    text=True,
                )
                for sample in _consume(proc.stdout):
                    with _lock:
                        _latest = sample
                        _last_sample = time.time()
                        _up = 1
                code = proc.wait()
            with _lock:
                _up = 0
            print(f"intel_gpu_top exited with {code}; see /tmp/intel_gpu_top.err", flush=True)
        except Exception as exc:  # keep retrying; the metrics show up=0 meanwhile
            with _lock:
                _up = 0
            print(f"reader error: {exc}", flush=True)
        time.sleep(5)


def _num(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _escape(value):
    return re.sub(r'[\\"\n]', "_", str(value))


def _metrics():
    with _lock:
        sample = dict(_latest)
        up = _up
        age = time.time() - _last_sample if _last_sample else -1.0

    lines = []

    def add(name, help_text, samples):
        lines.append(f"# HELP {name} {help_text}")
        lines.append(f"# TYPE {name} gauge")
        for labels, value in samples:
            if value is None:
                continue
            if labels:
                label_text = ",".join(f'{k}="{_escape(v)}"' for k, v in labels)
                lines.append(f"{name}{{{label_text}}} {value}")
            else:
                lines.append(f"{name} {value}")

    add("intel_gpu_exporter_up", "1 while intel_gpu_top is producing samples", [((), up)])
    add("intel_gpu_sample_age_seconds", "Seconds since the last intel_gpu_top sample", [((), round(age, 3))])

    engines = sample.get("engines") or {}
    add(
        "intel_gpu_engine_busy_percent",
        "Busy time of each GPU engine, percent",
        [((("engine", name),), _num(e.get("busy"))) for name, e in engines.items() if isinstance(e, dict)],
    )

    freq = sample.get("frequency") or {}
    add(
        "intel_gpu_frequency_mhz",
        "GPU clock in MHz",
        [((("type", t),), _num(freq.get(t))) for t in ("actual", "requested") if t in freq],
    )

    power = sample.get("power") or {}
    add(
        "intel_gpu_power_watts",
        "GPU power draw in watts",
        [((("domain", d),), _num(v)) for d, v in power.items()],
    )

    rc6 = (sample.get("rc6") or {}).get("value")
    add("intel_gpu_rc6_percent", "RC6 idle residency, percent", [((), _num(rc6))])

    return "\n".join(lines) + "\n"


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path.split("?")[0] != "/metrics":
            self.send_response(404)
            self.end_headers()
            return
        body = _metrics().encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; version=0.0.4")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        return


if __name__ == "__main__":
    threading.Thread(target=_reader, daemon=True).start()
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
