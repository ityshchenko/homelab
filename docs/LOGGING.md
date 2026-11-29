# Logging: UniFi → Alloy → Loki → Grafana

UniFi (UDM, 192.168.88.1) sends its logs over remote syslog to Alloy on nuc-01.
Alloy pushes them into Loki, and Grafana reads them through the Loki datasource.

| Piece | Where | Argo app |
|---|---|---|
| Loki (single binary, 14d retention, 10Gi PVC on nuc-01) | `bootstrap/apps/platform-loki.yaml` | `loki` (wave 1) |
| Alloy syslog receiver (UDP+TCP 5514, hostNetwork on nuc-01) | `bootstrap/apps/platform-alloy.yaml` | `alloy` (wave 2) |
| Grafana datasource `Loki` | `grafana.additionalDataSources` in `bootstrap/apps/platform-monitoring.yaml` | `monitoring` |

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
