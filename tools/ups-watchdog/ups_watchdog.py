#!/usr/bin/env python3
"""Shut this host down when the BLUETTI is on battery and its charge is low.

Runs as root from systemd on each node (see ups-watchdog.service). It polls the
NUT server with plain `LIST VAR` (reads need no login) and powers the host off
when all of these hold for --confirm polls in a row:

  - ups.status contains OB (on battery, no grid)
  - battery.charge <= --threshold

Order is set by thresholds, not timers: rpi5 uses 10, nuc-01 uses 7, so rpi5 goes
first. The NUC also waits for rpi5 to stop answering on SSH before it powers off,
so it is the last node down. The NUC stops k3s first to flush SQLite cleanly.

Safety: no action when the NUT server is unreachable or ups.status is OFF (the
poller's "no data" state). Only an OB reading can trigger a shutdown.

Usage (see docs/NUT.md, "Host shutdown watchdog"):
  ups_watchdog.py --nut-host 192.168.88.7 --threshold 10 --k3s-unit k3s-agent
  ups_watchdog.py --nut-host 127.0.0.1 --threshold 7 --k3s-unit k3s --wait-down 192.168.88.42
  add --dry-run to log the decision without powering off.
"""
import argparse
import logging
import socket
import subprocess
import sys
import time

log = logging.getLogger("ups_watchdog")


def read_ups(host, port, ups, timeout=5.0):
    """Return the UPS variables as a dict. Raises on any NUT error or timeout."""
    with socket.create_connection((host, port), timeout=timeout) as sock:
        f = sock.makefile("rw", newline="\n")
        f.write(f"LIST VAR {ups}\n")
        f.flush()
        first = f.readline().strip()
        if not first.startswith("BEGIN"):
            raise RuntimeError(f"unexpected NUT reply: {first!r}")
        values = {}
        while True:
            line = f.readline()
            if not line:
                raise RuntimeError("connection closed mid-response")
            line = line.strip()
            if line.startswith("END"):
                return values
            # VAR <ups> <name> "<value>"
            head, _, rest = line.partition('"')
            parts = head.split()
            if len(parts) >= 3 and parts[0] == "VAR":
                values[parts[2]] = rest.rstrip('"')


def evaluate(values):
    """Return (on_battery, charge). on_battery is None when the data is not usable."""
    status = values.get("ups.status")
    if status is None or "OFF" in status.split():
        return None, None
    try:
        charge = float(values["battery.charge"])
    except (KeyError, ValueError):
        return None, None
    return "OB" in status.split(), charge


def wait_for_host_down(host, port, timeout):
    """Wait until host stops accepting TCP on port (or timeout). Returns True if it went down."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with socket.create_connection((host, port), timeout=3):
                pass
        except OSError:
            return True
        time.sleep(10)
    return False


def shut_down(args):
    log.warning("SHUTDOWN: on battery at %.0f%% (threshold %s%%)", args.last_charge, args.threshold)
    if args.dry_run:
        log.warning("dry-run: would stop %s and power off", args.k3s_unit)
        return
    subprocess.run(["systemctl", "stop", args.k3s_unit], timeout=300, check=False)
    if args.wait_down:
        if wait_for_host_down(args.wait_down, 22, timeout=300):
            log.warning("%s is down; powering off last", args.wait_down)
        else:
            log.error("%s still up after 300s; powering off anyway", args.wait_down)
    subprocess.run(["systemctl", "poweroff"], check=False)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--nut-host", required=True)
    p.add_argument("--nut-port", type=int, default=3493)
    p.add_argument("--ups", default="bluetti")
    p.add_argument("--threshold", type=float, required=True, help="shut down at or below this charge %%")
    p.add_argument("--confirm", type=int, default=3, help="consecutive low-battery polls required")
    p.add_argument("--poll", type=int, default=10, help="seconds between polls")
    p.add_argument("--k3s-unit", required=True, help="k3s or k3s-agent: stopped before poweroff")
    p.add_argument("--wait-down", default=None, help="host to wait for before powering off (NUC waits for rpi5)")
    p.add_argument("--dry-run", action="store_true")
    args = p.parse_args()
    args.last_charge = 0.0

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    log.info("watching %s@%s:%s threshold=%s%% confirm=%s dry_run=%s",
             args.ups, args.nut_host, args.nut_port, args.threshold, args.confirm, args.dry_run)

    low_polls = 0
    last_state = None
    while True:
        try:
            values = read_ups(args.nut_host, args.nut_port, args.ups)
            on_battery, charge = evaluate(values)
        except (OSError, RuntimeError) as exc:
            log.warning("NUT read failed, no action: %s", exc)
            low_polls = 0
            time.sleep(args.poll)
            continue

        if on_battery is None:
            log.warning("UPS data not usable (status=%r), no action", values.get("ups.status"))
            low_polls = 0
        else:
            state = ("OB" if on_battery else "OL", charge <= args.threshold)
            if state != last_state:
                log.info("ups.status=%s battery=%.0f%%", values.get("ups.status"), charge)
                last_state = state
            if on_battery and charge <= args.threshold:
                low_polls += 1
                args.last_charge = charge
                log.info("low battery poll %d/%d (%.0f%%)", low_polls, args.confirm, charge)
                if low_polls >= args.confirm:
                    shut_down(args)
                    if args.dry_run:
                        return 0
                    # Only reached if poweroff returned without stopping the host.
                    return 1
            else:
                low_polls = 0
        time.sleep(args.poll)


if __name__ == "__main__":
    sys.exit(main())
