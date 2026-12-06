# NUT: BLUETTI AC200PL in Home Assistant

The BLUETTI AC200PL power station is not a USB UPS. It has no NUT driver for
its hardware. `apps/nut` polls it over Modbus TCP (`192.168.3.221:502`, VLAN 3)
and serves the data through a NUT `dummy-ups` on port 3493. Clients then read
it the normal NUT way.

```
BLUETTI (Modbus TCP) → poller.py → dummy-ups → upsd :3493  (apps/nut)
                                       │
              ┌────────────────────────┴───────────────────────┐
     Home Assistant NUT integration         nut-exporter → Prometheus → alerts
     (init-config step 6, auto-created)     (apps/nut-exporter)  (platform/monitoring)
```

## Users

Both users are in the `nut-users` secret (`apps/nut/secret.enc.yaml`).

| Where | upsd user | Secret key | Rights |
|---|---|---|---|
| `upsmon` (existing) | `upsmon` | inside `upsd.users` | upsmon slave |
| Home Assistant + exporter | `homeassistant` | `ha-password` | upsmon slave, read-only (no `instcmds`) |

`apps/nut` mounts only the `upsd.users` item, so adding `ha-password` does not
change the NUT pod.

### One-time setup (needs Touch ID or YubiKey)

Until this is done, HA skips the NUT entry and the exporter pod waits in
`CreateContainerConfigError`. HA itself still starts.

```bash
export SOPS_AGE_KEY_FILE=~/.config/sops/age/keys.txt LANG=en_US.UTF-8
sops apps/nut/secret.enc.yaml
```

1. Add a block to the `upsd.users` value, in the same format as the existing `upsmon` user:
   ```
   [homeassistant]
       password = <new random password>
       upsmon slave
   ```
2. Add a sibling key `ha-password` with the same password (`stringData`).
3. Save. Argo syncs the Secret. Then restart the NUT pod (`upsd` reads the
   users file at start) and restart HA and the exporter so they pick up the key:
   ```bash
   kubectl --context homelab-cluster -n home-apps rollout restart deploy/nut deploy/homeassistant deploy/nut-exporter
   ```

Generate the password with `openssl rand -base64 24`. Don't paste it into chat.

**The value must not end with a newline.** upsd treats an empty line as a command and
answers `ERR UNKNOWN-COMMAND`. Clients (HA's aionut, the exporter's go.nut) then read
that error as the reply to their next command, so every later step fails. The symptoms
are an empty HA device list and `Failure instantiating the UPS: upsd doesn't recognize
the requested command` in the exporter log, while `upsc` works fine. In the sops editor,
write `ha-password: <value>` on one line. Don't use a `|` block scalar, which adds a
trailing newline. Check the length with
`kubectl ... get secret nut-users -o jsonpath='{.data.ha-password}' | base64 -d | wc -c`:
it should be the password length, not one more.

## Home Assistant

The `init-config` container in `apps/home-assistant/app.yaml` (step 6) reconciles
a `nut` config entry in `.storage/core.config_entries` on each start:

- host `nut.home-apps.svc.cluster.local`, port `3493`, user `homeassistant`,
  alias `bluetti`, title "BLUETTI AC200PL";
- password from env `NUT_PASSWORD` (`nut-users` / `ha-password`, optional).

Edits made in the HA UI to this entry are overwritten on the next start. The
entry is only **created** when `core.config_entries` already exists, so on a
brand-new HA install it appears after the second start, the same as the MQTT entry.

Entities (`sensor.bluetti_*`, including battery charge and status) show up
under Settings → Devices & services → NUT.

### Example automations (UI, not managed by git)

These are not in the repo because automations live in HA's storage.

- **Power cut:** trigger when a `sensor.bluetti_*` status entity contains `OB`;
  action: notify your phone.
- **Low battery:** trigger when `sensor.bluetti_battery_charge` is below `20`;
  action: notify.

## Metrics and alerts

`apps/nut-exporter` runs `druggeri/nut_exporter:3.3.0`. It is multi-arch and
scrapes `nut.home-apps:3493` as `homeassistant`. The ServiceMonitor passes
`?ups=bluetti` because the exporter takes the UPS name as a query parameter.

Rated: 2.4 kW AC output, 2.3 kWh battery. The dashboard hardcodes these: the load gauge
scales to 2400 W, the consumption graph draws a line at 2400 W, and "Stored energy" is
`battery.charge / 100 × 2.3`. If the hardware changes, update those in `ups-nut.json`.

Time estimates (top row of the dashboard, under the status stats). All three use the
net battery flow `N = grid_w + solar_w − ac_out_w` (5 min average, positive = charging):

- **Net battery power:** `N`.
- **Time to empty (on battery):** `(SoC − 10) % × 2.3 kWh ÷ (−N)`. It is shown only while
  `N < 0`, and it stops at 10% because that is the `LB` shutdown point.
- **Time to full (charging):** `(100 − SoC) % × 2.3 kWh ÷ N`. It is shown only while `N > 0`.

These are linear estimates. They ignore conversion losses, the battery's charge curve
(charging slows near 100%) and load changes, so treat them as rough guides.

Power metrics (dashboard "Homelab / UPS", rows at the bottom):

| Metric | Source | Meaning |
|---|---|---|
| `network_ups_tools_ups_realpower` | poller `ac_out_w` | AC output in W: what the house draws (consumption) |
| `network_ups_tools_input_grid_realpower` | poller `grid_w` | grid input in W: AC charging |
| `network_ups_tools_input_solar_realpower` | poller `solar_w` | PV input in W |
| `network_ups_tools_input_frequency` | poller `grid_hz` | mains frequency in Hz (0 = no grid); 0.1 Hz resolution |

The exporter only publishes variables in `--nut.vars_enable` (its default list has
none of these), so a new NUT variable needs adding there too. The "Consumed / Charged
in selected range" stats are average W × range hours. They are approximate, because the
scrape is every 60 s. Charging is power into the battery. It is not net battery
power, because the BLUETTI also powers the AC output.

Alerts in `platform/monitoring/prometheusrule-nut.yaml`:

| Alert | Expression | Severity |
|---|---|---|
| `UpsOnBattery` | `network_ups_tools_ups_status{flag="OB"} == 1` for 1m | warning |
| `UpsBatteryLow` | `network_ups_tools_battery_charge < 20` for 5m | critical |

## Troubleshooting

```bash
# Is upsd answering, and what does it report?
kubectl --context homelab-cluster -n home-apps exec deploy/nut -- upsc bluetti@localhost
# From another pod (the way HA and the exporter reach it):
kubectl --context homelab-cluster -n home-apps run upsc --rm -it --image=debian:trixie-slim --restart=Never -- \
  sh -c 'apt-get update -qq && apt-get install -qq -y nut-client >/dev/null && upsc bluetti@nut.home-apps.svc.cluster.local'

# Did HA write the entry?
kubectl --context homelab-cluster -n home-apps logs deploy/homeassistant -c init-config | grep -i nut

# Exporter metrics
kubectl --context homelab-cluster -n home-apps port-forward deploy/nut-exporter 9199:9199 &
curl -s 'localhost:9199/ups_metrics?ups=bluetti' | grep network_ups_tools_battery_charge
```

- **`NUT_PASSWORD not set; skipping`** in the init log: `ha-password` is missing, or
  the pod was started before the secret key existed (restart HA).
- **`Authentication failed` in HA:** the password in `ha-password` doesn't match
  the `[homeassistant]` block in `upsd.users`. Fix the secret, then restart `nut` and HA.
- **Exporter `CreateContainerConfigError`:** `ha-password` doesn't exist yet.
- **`upsc` shows `ups.status: OFF` or no data:** the poller can't reach the
  BLUETTI at `192.168.3.221:502`. The NUT pod is hostNetwork for this reason.

## Placement

`nut` is **required** on nuc-01. The shutdown order depends on it: the NUC must be
the last node down, and both watchdogs read the NUT server, so it can't live on the
node that goes first. Pod-network egress can't reach VLAN 3, so `nut` runs on the host
network. `nut-exporter` prefers rpi5 and `homeassistant` prefers rpi5, both with soft
affinity. They fall back to nuc-01. They reach NUT through the Service, so the pod
network is fine for them.

## Host shutdown

Two mechanisms, one per node:

| Node | Mechanism | Threshold | Shutdown sequence |
|---|---|---|---|
| rpi5 (worker) | NUT `upsmon` (`nut-client`), secondary, reads `bluetti@192.168.88.7` | `LB` flag (10%, set by the poller) | `k3s-agent` stop, `sync`, `poweroff` |
| rockmachine (intermittent worker) | same as rpi5, plus the power-profile handler | `LB` flag (10%) | `k3s-agent` stop, `sync`, `poweroff` |
| nuc-01 (control plane) | `tools/ups-watchdog` (systemd, polls `127.0.0.1:3493`) | 7% | `k3s` stop, wait for rpi5 SSH to close (max 5 min), `poweroff` |

rpi5 and rockmachine go first at 10%. The NUC follows at 7%, and it waits for rpi5 to be
gone. The NUC runs the NUT server itself, so it keeps its data source until the last moment.

### Power profile on outage (`tools/nut-upsmon/nut-power-profile`)

rockmachine's upsmon also runs `NOTIFYCMD`, with `NOTIFYTYPE=ONBATT` when mains is lost
and `ONLINE` when it returns. On `ONBATT` the handler saves the active
power-profiles-daemon profile to `/run/nut-power-profile.saved` (only if no save exists
yet) and sets `power-saver` (governor `powersave`, EPP `power`). On `ONLINE` it restores
the saved profile and deletes the file. `/run` is cleared on reboot, so a boot after an
outage starts in the normal profile. Without power-profiles-daemon the fallback sets the
governor only. Boost is not changed.

rpi5 keeps the plain `upsmon.conf.tmpl`, without `NOTIFYCMD`. rockmachine uses
`upsmon.rockmachine.conf.tmpl`, the same plus the handler lines.

### rpi5: upsmon (`tools/nut-upsmon/`)

upsmon runs `SHUTDOWNCMD "/usr/local/sbin/nut-shutdown"` when the UPS reports `OB LB`.
The `LB` flag comes from the poller at 10% on battery. upsmon can't use the NUC's 7%
threshold, so rpi5 shuts down at 10% and the NUC at 7%.

Files on rpi5 (none of them are in git except the templates):

| Path | Mode | Content |
|---|---|---|
| `/etc/nut/nut.conf` | package default | `MODE=netclient` (Debian default is `none`, so upsmon won't start) |
| `/etc/nut/upsmon.conf` | `root:nut` 640 | `MONITOR bluetti@192.168.88.7 1 upsmon <password> slave`, from `tools/nut-upsmon/upsmon.conf.tmpl`. The password is the `upsmon` user's in the `nut-users` secret; never commit a filled-in copy. |
| `/usr/local/sbin/nut-shutdown` | 755 | from `tools/nut-upsmon/nut-shutdown` |
| `/etc/default/nut-shutdown` | 644 | `NODE_ROLE=rpi5` and `DRY_RUN=1` (see below) |

Install (on rpi5):
```bash
sudo apt-get install -y nut-client
sudo install -m 755 tools/nut-upsmon/nut-shutdown /usr/local/sbin/nut-shutdown
printf 'NODE_ROLE=rpi5\nDRY_RUN=1\n' | sudo tee /etc/default/nut-shutdown
# /etc/nut/upsmon.conf: copy upsmon.conf.tmpl and fill in the password, then:
sudo chown root:nut /etc/nut/upsmon.conf && sudo chmod 640 /etc/nut/upsmon.conf
sudo sed -i 's/^MODE=none$/MODE=netclient/' /etc/nut/nut.conf
sudo systemctl enable --now nut-monitor
```

`DRY_RUN=1` logs the shutdown steps instead of running them. Set `DRY_RUN=0` to go live.
Live check: `journalctl -u nut-monitor -f` should show `UPS: bluetti@192.168.88.7
(secondary)` and no login errors.

**Status, 2026-12-02:** live. `DRY_RUN=0` on rpi5, upsmon is running, and the rpi5
`ups-watchdog` is stopped and disabled. rpi5 now powers off at `LB` (10%).

### nuc-01: ups-watchdog (`tools/ups-watchdog/ups_watchdog.py`)

The watchdog runs as a systemd service on nuc-01. It polls the NUT server with
`LIST VAR` (reads need no login). It powers its host off when the BLUETTI is on battery
(`OB`) and the charge is at or below the threshold for three polls in a row (30 s).

Safety rules in the script:
- No action when the NUT server is unreachable (`NUT read failed`) or `ups.status` is
  `OFF`, which is the poller's "no data" state. Only `OB` can trigger a shutdown.
- A single low reading doesn't trigger it. Three consecutive low polls are required.

Install (on nuc-01):
```bash
sudo install -m 755 tools/ups-watchdog/ups_watchdog.py /usr/local/sbin/ups_watchdog.py
sudo install -m 644 tools/ups-watchdog/ups-watchdog.service /etc/systemd/system/
sudo install -m 644 tools/ups-watchdog/nuc-01.conf /etc/default/ups-watchdog
sudo systemctl daemon-reload && sudo systemctl enable --now ups-watchdog
journalctl -u ups-watchdog -f
```

Test without touching power: add `--dry-run` to `/etc/default/ups-watchdog` and restart
the service. `--dry-run` logs `dry-run: would stop ... and power off` instead of acting.
A standalone check of the decision logic is in the script's docstring.

### rockmachine: upsmon, power profile, tray (`tools/nut-upsmon/`, `tools/ups-tray/`)

rockmachine (Ubuntu desktop, intermittent worker, see `docs/WORKSTATION-NODE.md`) uses
the same upsmon setup as rpi5, plus the power-profile handler.

**Status, 2026-12-04:** the packages, `nut-shutdown`, `nut-power-profile` and the tray
script are installed. `/etc/default/nut-shutdown` has `DRY_RUN=1`. `/etc/nut/upsmon.conf`
is **not written yet**, because it needs the upsmon password, so `nut-monitor` is not
running. Go-live needs the password, an `upsc` check, and a simulated outage test.

| Path | Mode | Content |
|---|---|---|
| `/etc/nut/nut.conf` | package default | `MODE=netclient` |
| `/etc/nut/upsmon.conf` | `root:nut` 640 | from `tools/nut-upsmon/upsmon.rockmachine.conf.tmpl`, with the upsmon password. Never commit a filled-in copy. |
| `/usr/local/sbin/nut-shutdown` | 755 | from `tools/nut-upsmon/nut-shutdown` (`rockmachine` role) |
| `/usr/local/sbin/nut-power-profile` | 755 | from `tools/nut-upsmon/nut-power-profile` |
| `/etc/default/nut-shutdown` | 644 | `NODE_ROLE=rockmachine` and `DRY_RUN=1` until tested |

Install (on rockmachine):
```bash
sudo apt-get install -y nut-client
sudo install -m 755 tools/nut-upsmon/nut-shutdown tools/nut-upsmon/nut-power-profile /usr/local/sbin/
printf 'NODE_ROLE=rockmachine\nDRY_RUN=1\n' | sudo tee /etc/default/nut-shutdown
# /etc/nut/upsmon.conf from upsmon.rockmachine.conf.tmpl, fill in the password, then:
sudo chown root:nut /etc/nut/upsmon.conf && sudo chmod 640 /etc/nut/upsmon.conf
sudo sed -i 's/^MODE=.*/MODE=netclient/' /etc/nut/nut.conf
sudo systemctl enable --now nut-monitor
```

Test the power-profile handler before going live (`DRY_RUN=1` logs and does not change anything):
```bash
sudo NOTIFYTYPE=ONBATT /usr/local/sbin/nut-power-profile   # expect: power-saver
powerprofilesctl get
sudo NOTIFYTYPE=ONLINE /usr/local/sbin/nut-power-profile   # expect: previous profile restored
```
The handler runs as whichever user upsmon uses for `NOTIFYCMD`. Check that user during the
live test: if it is not root, the sysfs fallback and `powerprofilesctl` need changing.

Tray indicator (GNOME, runs as `tihon` from autostart, not root):
```bash
sudo apt-get install -y gir1.2-ayatanaappindicator3-0.1 libnotify-bin
install -m 755 tools/ups-tray/ups_tray.py ~/.local/bin/ups_tray.py
install -m 644 tools/ups-tray/ups-tray.desktop ~/.config/autostart/ups-tray.desktop
```
The script polls `192.168.88.7:3493` every 10 s. Optional overrides go in `~/.config/ups-tray.conf`
(`[ups]` section: `host`, `port`, `name`, `poll`). It shows the charge percent in the top bar, and
the menu shows status, runtime and load. It notifies on mains loss, mains return and charge
at or below 20%. Requires upsd to accept reads from `192.168.88.137`; check with `nc -vz 192.168.88.7 3493`.
