# Logging: Loki + Grafana

Loki is the log store and Grafana reads it through its datasource. **No collector runs
right now.** Alloy was removed (UniFi syslog and pod log shipping both stopped). UniFi logs are
kept by the UDM's built-in SIEM server (UniFi UI), not forwarded into this cluster.

| Piece | Where | Argo app |
|---|---|---|
| Loki (single binary, 14d retention, 10Gi PVC on nuc-01) | `bootstrap/apps/platform-loki.yaml` | `loki` (wave 1) |
| Grafana datasource `Loki` | `grafana.additionalDataSources` in `bootstrap/apps/platform-monitoring.yaml` | `monitoring` |

Grafana: https://grafana-homelab.gooddev.space (Explore → Loki).

## Notes

- Loki holds no new data until a collector is added again. Lines from before the removal are still queryable until retention expires (14 days).
- Retention is `retention_period: 336h` (14d). Change it in `platform-loki.yaml` under `loki.limits_config`.
- Loki data is on a local PVC on nuc-01. Add it to the restic backup in `apps/_backups` if you want it backed up (see `docs/BACKUPS.md`).
- The Alloy removal dropped pod log collection too. If you want pod logs back, that's a separate collector decision.
- Earlier attempt: UDM remote syslog over TCP to Alloy failed with `invalid or unsupported framing. first byte: 'N'`. UniFi OS 6.x / Network 11.x only offers TCP for SIEM, so a future collector needs to accept the UDM's TCP framing (see the notes in git history of `platform-alloy.yaml`).
