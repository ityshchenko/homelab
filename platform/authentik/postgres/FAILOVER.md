# Authentik Postgres: rpi5 primary, NUC standby

Cutover to rpi5 completed 2026-11-29. The legacy Bitnami primary's PVC
(`data-authentik-postgresql-0`) was deleted afterwards, so the legacy primary can't be
restored as a rollback. Async streaming replication: a failover can lose the last
few seconds of writes (Authentik session/state, not user data).

## Layout
- Primary: `authentik-pg-rpi5` (rpi5, 192.168.88.42, hostPort 5432)
- Standby: `authentik-pg-nuc` (nuc-01, 192.168.88.7, hostPort 5432)
- Clients use `authentik-postgresql` (selectorless Service, see service.yaml). Its
  Endpoints object names the active primary. The Endpoints object is NOT in git.
- Argo app `authentik-postgres` is manual sync (bootstrap/apps/platform-authentik-postgres.yaml).
  Argo never reverts an Endpoints patch.
- Entrypoint (entrypoint.yaml) fences a node that has data and no `ALLOW_PRIMARY`
  marker, so an old primary can't rejoin as a second writer.

## Staging (before cutover, no downtime)
Prerequisite: the legacy Bitnami primary needs a `replication` pg_hba rule, or the
standby can't connect. Add `pgHbaConfiguration` for replication to the Bitnami values
in bootstrap/apps/platform-authentik.yaml. That needs a restart of the legacy primary (short outage).
1. Sync `authentik-postgres`. `authentik-pg-rpi5` starts as standby of the legacy primary
   (PRIMARY_HOST = ClusterIP, see statefulsets.yaml).
2. Check lag: on the legacy primary, `select client_addr, state, replay_lag from pg_stat_replication;`

## Cutover (legacy NUC primary -> rpi5 primary), short outage
1. Scale Authentik server and worker to 0 to freeze writes.
2. Promote rpi5: `kubectl -n authentik exec authentik-pg-rpi5-0 -- gosu postgres pg_ctl promote -D /var/lib/postgresql/data/pgdata`
   then `kubectl -n authentik exec authentik-pg-rpi5-0 -- touch /var/lib/postgresql/data/ALLOW_PRIMARY`
3. Point the Service at rpi5 (create the Service with service.yaml, and the Endpoints):
   `kubectl -n authentik apply -f platform/authentik/postgres/service.yaml`
   `kubectl -n authentik patch endpoints authentik-postgresql --type merge -p '{"subsets":[{"addresses":[{"ip":"192.168.88.42"}],"ports":[{"name":"postgres","port":5432,"protocol":"TCP"}]}]}'`
   If the Bitnami Service still exists, remove it first, in the same change.
4. Scale Authentik back up. Check login at auth-homelab.gooddev.space.
5. Set `DB_ROLE` on rpi5 to primary and on nuc-01 to standby in statefulsets.yaml, commit, and sync.
6. Rebuild NUC as standby of rpi5: scale `authentik-pg-nuc` to 0, wipe its PVC data
   (`/var/lib/postgresql/data/pgdata`), scale back up. It runs pg_basebackup from 192.168.88.42.

## Failover (rpi5 lost, e.g. PoE switch reboot)
Automatic failover is not used. Two nodes can't tell "rpi5 dead" from "link down", so
an automatic promote risks two writers.
1. Confirm rpi5 is really down, not just a network split (ping 192.168.88.42 from the NUC).
2. On the NUC: `kubectl -n authentik exec authentik-pg-nuc-0 -- gosu postgres pg_ctl promote -D /var/lib/postgresql/data/pgdata`
   then `touch /var/lib/postgresql/data/ALLOW_PRIMARY`.
3. Repoint the Endpoints to 192.168.88.7 with the patch command above.
4. Scale Authentik up if it was scaled down. Check login.
5. When rpi5 returns, its stale data dir still has ALLOW_PRIMARY. The entrypoint peer check
   sees nuc-01 as a writable primary and fences rpi5. Then rebuild rpi5 as a standby of the
   NUC: wipe its PVC data and start it, so it runs pg_basebackup from 192.168.88.7.
   Partition caveat: if rpi5 is cut off from nuc-01 but the NUC is still up, the peer check
   can't see the NUC. In that case scale `authentik-pg-rpi5` to 0 before reconnecting it.

## Notes
- Two writable primaries at once is split-brain. Only one Endpoints target is active.
- Replication uses the `authentik` superuser with the existing password. A dedicated
  replication role is cleaner later.
- The standby keeps 1GB of WAL (`wal_keep_size`) so a short standby outage can catch up without a slot.
- Restic backups are still needed. Replication copies bad writes too.
