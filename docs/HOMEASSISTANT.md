# Home Assistant, Zigbee2MQTT & Mosquitto on Kubernetes

This setup provides a complete smart home stack running on Kubernetes in namespace `home-apps`:

- **Home Assistant**: Container deployment with `hostNetwork: true` for mDNS/SSDP device discovery, reverse proxy trusted headers for Traefik/Cloudflare, and persistent storage on `local-path`.
- **Eclipse Mosquitto**: In-cluster MQTT broker listening on port `1883` internally and exposed via `hostPort: 1883` for LAN clients.
- **Zigbee2MQTT**: Connected to the network Zigbee coordinator **SLZB-06MU** (`192.168.3.9:6638`) and Mosquitto, with Web UI ingress on Traefik.
- **Offsite OneDrive Backup**: Ready for native Home Assistant OneDrive integration or automated Kubernetes CronJob with Rclone.

---

## Access & Endpoints

| Service | Internal Cluster URL | Ingress / LAN URL | Ports |
|---|---|---|---|
| **Home Assistant** | `homeassistant.home-apps:8123` | `https://homeassistant-homelab.gooddev.space`<br>`http://192.168.88.7:8123` | 8123 TCP |
| **Zigbee2MQTT UI** | `zigbee2mqtt.home-apps:8080` | `https://z2m-homelab.gooddev.space` | 8080 TCP |
| **Mosquitto MQTT** | `mosquitto.home-apps:1883` | `192.168.88.42:1883` (runs on rpi5 since 2026-11-29) | 1883 TCP |

> **Cloudflare Tunnel Reminder:**
> In your Cloudflare Zero Trust Dashboard -> Networks -> Tunnels -> Public Hostnames, add:
> - `homeassistant-homelab.gooddev.space` -> `HTTP -> traefik.traefik:80`
> - `z2m-homelab.gooddev.space` -> `HTTP -> traefik.traefik:80`

---

## SSO (Authentik only)

Login is **Authentik only**. Local HA username/password logins are disabled
(`homeassistant: auth_providers: []`). The `init-config` init container installs
`hass-oidc-auth` and writes the `# BEGIN sso` … `# END sso` block in
`configuration.yaml` on every pod start. Groups, roles and members are covered in
`docs/AUTH.md` → "Home Assistant SSO configuration".

The companion app works too: it opens the Authentik login in its webview.

**Follow-up:** once `tihon` has logged in through Authentik once (and landed in the
existing admin account), set `automatic_user_linking: false` in
`apps/home-assistant/app.yaml` and push.

**Break-glass (Authentik down):** temporarily re-enable local login without
touching git:
```bash
kubectl -n home-apps exec deploy/homeassistant -c homeassistant -- \
  sed -i -e '/^homeassistant:$/d' -e '/^  auth_providers: \[\]$/d' /config/configuration.yaml
kubectl -n home-apps exec deploy/homeassistant -c homeassistant -- kill 1
```
`kill 1` restarts only the container, not the pod, and init containers don't re-run,
so local login (HA user `tihon`) works until the next pod restart. That restart
re-applies the managed block. Keep the `tihon` HA password in KeePassXC.

---

## 1. Initial Home Assistant Setup

1. Open `http://192.168.88.7:8123` or `https://homeassistant-homelab.gooddev.space`.
2. Follow the onboarding wizard to create your admin account.
3. The MQTT integration is **managed, not clicked**. Mosquitto has `allow_anonymous false`, and HA 2026.x
   no longer imports broker settings from YAML. The `init-config` container therefore writes the MQTT
   config entry to `/config/.storage/core.config_entries` on every pod start:
   - **Broker:** `mosquitto:1883` (ClusterIP in `home-apps`)
   - **Username:** `homeassistant`
   - **Password:** env `MQTT_PASSWORD` from secret `mosquitto-users`, key `homeassistant-password`
   - Created if missing, refreshed if present. UI edits to this entry are overwritten on the next pod start.
4. Home Assistant discovers the Zigbee2MQTT bridge and all paired devices through MQTT discovery (prefix `homeassistant`).
   Verify: **Settings -> Devices & Services -> MQTT** shows the connection, and **Zigbee2MQTT Bridge** appears under Devices.
   To rotate the password, update `apps/mosquitto/secret.enc.yaml` and restart the HA pod. The init container
   re-applies it.

---

## 2. SLZB-06MU Coordinator & Zigbee2MQTT

- **Coordinator IP:** `192.168.3.9:6638`
- **Coordinator Firmware:** EmberZNet 8.0.2 (EZSP v14+)
- **Zigbee2MQTT Driver:** `adapter: ember`

> **Note on Coordinator Protocol:**
> The SLZB-06MU runs EmberZNet firmware (8.x+), which uses the high-performance Silicon Labs `ember` driver in Zigbee2MQTT.

---

## 3. Pairing Moes Floor Heating Thermostats (5x)

1. Open the Zigbee2MQTT Web UI at `https://z2m-homelab.gooddev.space`.
2. Click **Permit Join (All)** in the top right corner.
3. Put your Moes thermostat into pairing mode (typically power off, then hold the temperature up/down or mode button until the Zigbee/WiFi indicator flashes rapidly).
4. Zigbee2MQTT will pair the device and configure the Tuya climate schema.
5. In Zigbee2MQTT, click the device name to give it a friendly name (e.g. `floor_heating_living_room`, `floor_heating_bedroom`, etc.) and enable **Update Home Assistant entity ID**.
6. In Home Assistant, a `climate.floor_heating_...` entity will appear automatically with full target temperature control, floor sensor readings, and presets.

---

## 4. Bluetti AC200PL Integration Guide

### Network Behavior Explained (UniFi MQTT & HTTP Port 80)
- **Why UniFi reports "MQTT traffic":**
  The Bluetti's built-in Wi-Fi micro-controller acts as an **outbound IoT client** connecting to Bluetti Cloud servers (AWS IoT Core) over encrypted MQTTS (TCP port 8883 / 1883). UniFi Gateways (UDM/USG) classify this outbound telemetry stream via Deep Packet Inspection (DPI) as "MQTT".
- **Why there is no HTTP interface on `192.168.3.221`:**
  Bluetti portable power stations do not run an inbound HTTP server or web portal on their LAN interface (all inbound TCP ports including 80 and 443 are closed for security).

---

### Integration Approaches

#### Approach 1: Official BLUETTI Integration (Pre-installed in Cluster)
The official BLUETTI integration (`bluetti-official/bluetti-home-assistant`) and **HACS** (Home Assistant Community Store) are now pre-installed in `/config/custom_components/`.

To add BLUETTI:
1. Open `https://homeassistant-homelab.gooddev.space/`.
2. Hard-refresh the page (`Ctrl + F5` or `Cmd + Shift + R`) so your browser loads newly registered custom components.
3. Go to **Settings -> Devices & Services -> Add Integration**.
4. Type **BLUETTI** in the search bar and click it.
5. Enter your Bluetti mobile app credentials (or select your local Bluetooth/Proxy connection) to automatically ingest all sensors (battery %, solar/grid input wattage, output wattage) and output switches.

---

#### Approach 2: Bluetooth Proxy via SLZB-06MU (Direct Local LAN — 100% Cloudless)
For 100% local, zero-cloud control, the SLZB-06MU's BLE radio can act as a Bluetooth adapter for Home Assistant. The official BLUETTI integration then talks to the AC200PL over BLE through it.
1. In Home Assistant, go to **Settings -> Devices & Services -> Add Integration** and add **SMLIGHT SLZB** with host `192.168.3.9`. Discovery does not cross VLANs (HA runs on `192.168.88.x`, the SLZB is on `192.168.3.x`), so add it by IP.
2. On the device page, enable the Bluetooth adapter option if offered. Confirm **Settings -> Bluetooth** lists the SLZB as an adapter.
3. Close the Bluetti phone app first (the AC200PL accepts one BLE client at a time), then add **BLUETTI** and pair over BLE.
4. Keep the AC200PL within a few metres of the SLZB. The antenna is shared with Zigbee, so watch Zigbee stability.

> **Caveat:** if the SMLIGHT integration offers no Bluetooth option on this model, this route is unavailable. The alternative is SMLIGHT's ESPHome BT-proxy firmware, but that replaces the stock firmware, removes the web UI, and can change the Zigbee coordinator that Zigbee2MQTT depends on at `192.168.3.9:6638`. Do not flash without a plan.

---

#### Approach 3: Modbus TCP via Device AP Activation (Direct LAN Modbus)
On specific firmware revisions (e.g. IoT v8026+), Modbus TCP can be unlocked via the unit's temporary standalone Wi-Fi AP:
1. Look for a temporary Wi-Fi SSID broadcast directly by the Bluetti unit (e.g., `Bluetti-XXXX` or `IOT-XXXX`).
2. Connect your phone or laptop directly to that SSID (default password is often `esp32s31` or open).
3. Browse to `http://192.168.8.1` (or `192.168.33.1`), log in as `admin` (blank password or your app password).
4. Under **Settings -> Modbus TCP**, set **Enable** to **On** on port `502` and save.
5. Reconnect to your home network. Once enabled, TCP port `502` remains listening on the LAN IP (`192.168.3.221:502`).
6. In Home Assistant `/config/configuration.yaml`, configure the native Modbus TCP block:

```yaml
modbus:
  - name: bluetti_ac200pl
    type: tcp
    host: <BLUETTI_IP>
    port: 502
    timeout: 5
    delay: 1
    message_wait_milliseconds: 200

    sensors:
      - name: "Bluetti AC Input Power"
        address: 37
        input_type: holding
        slave: 1
        unit_of_measurement: "W"
        device_class: power
        state_class: measurement
        scan_interval: 15

      - name: "Bluetti AC Output Power"
        address: 38
        input_type: holding
        slave: 1
        unit_of_measurement: "W"
        device_class: power
        state_class: measurement
        scan_interval: 15

      - name: "Bluetti DC Input Power"
        address: 39
        input_type: holding
        slave: 1
        unit_of_measurement: "W"
        device_class: power
        state_class: measurement
        scan_interval: 15

      - name: "Bluetti DC Output Power"
        address: 40
        input_type: holding
        slave: 1
        unit_of_measurement: "W"
        device_class: power
        state_class: measurement
        scan_interval: 15

      - name: "Bluetti Battery SoC"
        address: 43
        input_type: holding
        slave: 1
        unit_of_measurement: "%"
        device_class: battery
        state_class: measurement
        scan_interval: 15

    switches:
      - name: "Bluetti AC Output Switch"
        address: 3007
        write_type: holding
        command_on: 1
        command_off: 0
        slave: 1
        verify:
          input_type: holding
          address: 3007
          state_on: 1
          state_off: 0

      - name: "Bluetti DC Output Switch"
        address: 3008
        write_type: holding
        command_on: 1
        command_off: 0
        slave: 1
        verify:
          input_type: holding
          address: 3008
          state_on: 1
          state_off: 0
```

#### Option B: `bluetti_modbus` Custom Component (Auto-Discovery of All Registers)
If you prefer complete entity auto-mapping (30+ diagnostic metrics including inverter status, temperatures, and voltages):
1. Install HACS (Home Assistant Community Store) or clone [`bluetti-community/hassio-bluetti-modbus`](https://github.com/bluetti-community/hassio-bluetti-modbus) into `/config/custom_components/bluetti_modbus`.
2. Restart Home Assistant.
3. In Home Assistant, go to **Settings -> Devices & Services -> Add Integration -> BLUETTI Modbus**.
4. Enter the device IP (`<BLUETTI_IP>`), Port `502`, and select model `AC200L / AC200PL`. All entities and switches are generated automatically.

---

## 5. Offsite Auto-Backup to OneDrive

### Method A: Home Assistant Native OneDrive Integration (Simplest)
Home Assistant includes a native **OneDrive** integration for backups:
1. In Home Assistant, go to **Settings -> Devices & Services -> Add Integration -> OneDrive**.
2. Sign in with your Microsoft account and approve access to OneDrive.
3. Go to **Settings -> System -> Backups**:
   - Set up an automated schedule (e.g. daily at 03:00).
   - Backups will automatically upload offsite to `OneDrive/Apps/Home Assistant/backups`.

### Method B: Disaster Recovery Kubernetes CronJob (`backup-onedrive.yaml`)
For cluster-level PVC backups of Home Assistant and Zigbee2MQTT:
1. Authorize Rclone locally, writing the config to a private file outside the repo:
   ```bash
   mkdir -m 700 -p ~/rclone-ha && rclone config --config ~/rclone-ha/rclone.conf
   ```
   Answers used on 2026-11-29: new remote `onedrive`, storage `onedrive`, blank
   client ID and secret, region `global`, blank tenant, browser sign-in, drive
   option 1 (the default personal drive). Test with:
   ```bash
   rclone --config ~/rclone-ha/rclone.conf lsd onedrive:
   ```
2. Store the configuration in Kubernetes, then delete the local copy:
   ```bash
   kubectl -n home-apps create secret generic rclone-onedrive-config \
     --from-file=rclone.conf=$HOME/rclone-ha/rclone.conf
   rm -rf ~/rclone-ha
   ```
   The secret must use the key `rclone.conf`, because the job mounts it at
   `/root/.config/rclone`.
3. Deploy the backup CronJob:
   ```bash
   kubectl apply -f backup-onedrive.yaml
   ```
The job runs daily at `03:00 UTC` and runs `rclone sync` into
`onedrive:HomeAssistant/Backups`. Sync mirrors the source, so files deleted from
`/config/backups` are also deleted from OneDrive on the next run.

---

## Manifest Summary

- `homeassistant.yaml`: PVC (15Gi), Deployment (`hostNetwork: true`, proxy initContainer), Service, Ingress.
- `mosquitto.yaml`: ConfigMap, PVC (2Gi), Deployment (`hostPort: 1883`), Service.
- `zigbee2mqtt.yaml`: PVC (2Gi), Deployment (auto-seeding configuration), Service, Ingress.
- `backup-onedrive.yaml`: Daily Rclone CronJob for offsite syncing.
