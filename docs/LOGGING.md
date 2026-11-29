# Logging: UniFi and pod logs → Alloy → Loki → Grafana

Two sources feed Alloy, which pushes into Loki. Grafana reads Loki through its datasource:
- **UniFi** (UDM, 192.168.88.1) sends remote syslog to Alloy on nuc-01.
- **Pod logs**: Alloy reads every container's logs through the Kubernetes API, on both nodes.

| Piece | Where | Argo app |
|---|---|---|
| Loki (single binary, 14d retention, 10Gi PVC on nuc-01) | `bootstrap/apps/platform-loki.yaml` | `loki` (wave 1) |
| Alloy: syslog receiver (UDP+TCP 5514, hostNetwork on nuc-01) and pod log collector | `bootstrap/apps/platform-alloy.yaml` | `alloy` (wave 2) |
| Grafana datasource `Loki` | `grafana.additionalDataSources` in `bootstrap/apps/platform-monitoring.yaml` | `monitoring` |

Grafana: https://grafana-homelab.gooddev.space (Explore → Loki).

## Pod logs

Labels on every pod line: `namespace`, `pod`, `container`, `app` (from the `app` label, when set), `node`.

Starter queries (Grafana → Explore → Loki):

```logql
{namespace="home-apps", app="samba"}                                  # everything from samba
{namespace="home-apps", container="authentik-sync"} |= "accounts"    # SMB account sync results
{namespace="home-apps", app="jellyfin"} |= "Playback"                # playback start/stop
{namespace="home-apps", pod=~"samba-.*"} |~ "(?i)error|fail"         # errors across a pod
{node="rpi5"}                                                        # all logs from the worker
```

Alloy only ships lines from pods it has discovered. Lines a pod wrote before Alloy started tailing it may be missing. Loki keeps everything for 14 days.

Syslog receiver: `192.168.88.7:5514` (UDP or TCP).

## UDM setup (manual, in the UniFi UI)

1. Control Plane → Integrations → Activity Logging (SIEM Server). Turn it on.
2. Server: `192.168.88.7`, port `5514`, protocol UDP. TCP also works.
3. Pick the categories to send (firewall, system, clients, etc.).

## Checking it works

```sh
# Test line from a LAN host:
logger -n 192.168.88.7 -P 5514 -d "test-unifi"
```

In Grafana → Explore → Loki, run `{job="unifi"}`. The test line, and then the UDM
events, should show up within a few seconds.

Argo: `kubectl -n argocd get applications loki alloy` should show Synced / Healthy.

## Notes

- Alloy listens on the host network of nuc-01, so nuc-01's IP is the syslog target. If nuc-01 is replaced, update the UDM target.
- Retention is `retention_period: 336h` (14d). Change it in `platform-loki.yaml` under `loki.limits_config`.
- Loki data is on a local PVC on nuc-01. Add it to the restic backup in `apps/_backups` if you want it backed up (see `docs/BACKUPS.md`).
