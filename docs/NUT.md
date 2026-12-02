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

`nut`, `nut-exporter` and `homeassistant` all prefer rpi5 with soft affinity.
They fall back to nuc-01. Pod-network egress can't reach VLAN 3, so `nut` and
HA run on the host network. The exporter only talks to the cluster Service, so it
uses the pod network.
