#!/usr/bin/env python3
"""GNOME tray indicator for the BLUETTI UPS: charge, status and runtime.

Runs as the desktop user from ~/.config/autostart (see ups-tray.desktop), not as root.
Polls the NUT server with plain `LIST VAR` (reads need no login), the same request
tools/ups-watchdog/ups_watchdog.py uses. The function is copied rather than imported
because the watchdog lives in /usr/local/sbin and runs as root.

Config (optional) in ~/.config/ups-tray.conf:
  [ups]
  host = 192.168.88.7
  port = 3493
  name = bluetti
  poll = 10

Notifications: mains lost, mains back, and charge at or below 20% on battery (once per
battery episode). Uses notify-send (package libnotify-bin).
"""
import configparser
import os
import socket
import subprocess
import sys
import time

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("AyatanaAppIndicator3", "0.1")
from gi.repository import AyatanaAppIndicator3 as AppIndicator3  # noqa: E402
from gi.repository import GLib, Gtk  # noqa: E402

DEFAULTS = {"host": "192.168.88.7", "port": "3493", "name": "bluetti", "poll": "10"}
LOW_PERCENT = 20.0
ICON_MISSING = "battery-missing-symbolic"


def load_config():
    cfg = configparser.ConfigParser()
    cfg.read_dict({"ups": DEFAULTS})
    path = os.path.expanduser("~/.config/ups-tray.conf")
    if os.path.exists(path):
        cfg.read(path)
    return cfg["ups"]


def read_ups(host, port, name, timeout=5.0):
    """Return the UPS variables as a dict. Raises on any NUT error or timeout."""
    with socket.create_connection((host, port), timeout=timeout) as sock:
        f = sock.makefile("rw", newline="\n")
        f.write(f"LIST VAR {name}\n")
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
            head, _, rest = line.partition('"')
            parts = head.split()
            if len(parts) >= 3 and parts[0] == "VAR":
                values[parts[2]] = rest.rstrip('"')


def notify(title, body=""):
    try:
        subprocess.run(["notify-send", "-i", "battery-caution-symbolic", title, body], timeout=5, check=False)
    except (OSError, subprocess.TimeoutExpired):
        pass


class UpsTray:
    def __init__(self, cfg):
        self.host = cfg["host"]
        self.port = int(cfg["port"])
        self.name = cfg["name"]
        self.poll = int(cfg["poll"])
        self.last_on_battery = None
        self.low_notified = False

        self.indicator = AppIndicator3.Indicator.new(
            "ups-tray", ICON_MISSING, AppIndicator3.IndicatorCategory.HARDWARE
        )
        self.indicator.set_status(AppIndicator3.IndicatorStatus.ACTIVE)

        self.menu = Gtk.Menu()
        self.items = {}
        for key in ("status", "charge", "runtime", "load", "updated"):
            item = Gtk.MenuItem(label="…")
            item.set_sensitive(False)
            self.menu.append(item)
            self.items[key] = item
        self.menu.append(Gtk.SeparatorMenuItem())
        quit_item = Gtk.MenuItem(label="Quit")
        quit_item.connect("activate", lambda _w: Gtk.main_quit())
        self.menu.append(quit_item)
        self.menu.show_all()
        self.indicator.set_menu(self.menu)

        self.update()
        GLib.timeout_add_seconds(self.poll, self.update)

    def update(self):
        try:
            v = read_ups(self.host, self.port, self.name)
        except (OSError, RuntimeError) as exc:
            self.show_unreachable(str(exc))
            return True

        status = v.get("ups.status", "")
        flags = status.split()
        if "OFF" in flags or "battery.charge" not in v:
            self.show_unreachable(f"no usable data (status={status!r})")
            return True

        charge = float(v["battery.charge"])
        on_battery = "OB" in flags
        charging = "CHRG" in flags
        level = min(100, max(0, int(round(charge / 10.0)) * 10))
        suffix = "-charging" if charging and not on_battery else ""
        self.indicator.set_icon_full(f"battery-level-{level}{suffix}-symbolic", f"{charge:.0f}% UPS")
        self.indicator.set_label(f"{charge:.0f}%", "100%")

        if on_battery:
            state = "On battery"
        elif charging:
            state = "Mains, charging"
        else:
            state = "Mains, battery full" if charge >= 99.5 else "Mains"
        runtime = v.get("battery.runtime")
        runtime_txt = f"{int(float(runtime)) // 60} min" if runtime and runtime.replace(".", "", 1).isdigit() else "?"
        load = v.get("ups.load", "?")
        self.items["status"].set_label(f"Status: {state} ({status})")
        self.items["charge"].set_label(f"Charge: {charge:.0f}%")
        self.items["runtime"].set_label(f"Estimated runtime: {runtime_txt}")
        self.items["load"].set_label(f"Load: {load}%")
        self.items["updated"].set_label(f"Last update: {time.strftime('%H:%M:%S')}")

        self.handle_events(on_battery, charge)
        return True

    def handle_events(self, on_battery, charge):
        if self.last_on_battery is not None and on_battery != self.last_on_battery:
            if on_battery:
                notify("Mains power lost", "BLUETTI is running on battery")
            else:
                notify("Mains power back", "BLUETTI is charging again")
        self.last_on_battery = on_battery
        if not on_battery:
            self.low_notified = False
        elif charge <= LOW_PERCENT and not self.low_notified:
            notify("UPS battery low", f"{charge:.0f}% left on battery")
            self.low_notified = True

    def show_unreachable(self, reason):
        self.indicator.set_icon_full(ICON_MISSING, "UPS unreachable")
        self.indicator.set_label("n/a", "100%")
        self.items["status"].set_label("UPS unreachable")
        self.items["charge"].set_label(f"NUT: {reason}"[:120])
        self.items["runtime"].set_label("")
        self.items["load"].set_label("")


def main():
    cfg = load_config()
    UpsTray(cfg)
    Gtk.main()
    return 0


if __name__ == "__main__":
    sys.exit(main())
