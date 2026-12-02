# Authentik Postgres: NUC primary, rpi5 standby

Since 2026-12-02 the primary is on nuc-01, so SSO keeps working when rpi5 is down. The
move was done from a `pg_dump` of the old rpi5 primary after writers were stopped. The
NUC standby had been stuck since 2026-11-30 and was not used. Async streaming replication:
a failover can lose the last few seconds of writes (Authentik session/state, not user data).

## Layout
- Primary: `authentik-pg-nuc` (nuc-01, 192.168.88.7, hostPort 5432, local-path PVC)
- Standby: `authentik-pg-rpi5` (rpi5, 192.168.88.42, hostPort 5432, local-path PVC)
- Clients use `authentik-postgresql` (selectorless Service, see service.yaml). Its
  Endpoints object names the active primary. The Endpoints object is NOT in git.
- Argo app `authentik-postgres` is manual sync (bootstrap/apps/platform-authentik-postgres.yaml).
  Argo never reverts an Endpoints patch.
- Entrypoint (entrypoint.yaml) fences a node that has data and no `ALLOW_PRIMARY`
  marker, so an old primary can't rejoin as a second writer.
- **AppArmor:** the nuc-01 container runs `appArmorProfile: Unconfined`. Ubuntu's containerd
  profile (`cri-containerd.apparmor.d`) denies the signals Postgres sends between its own
  processes. Without this, the checkpoint fails with `Permission denied`. Check with
  `dmesg | grep DENIED` on nuc-01. Only this container is unconfined.

## Check replication (normal operation)
```bash
kubectl --context homelab-cluster -n authentik exec authentik-pg-nuc-0 -c postgres -- \
  sh -c 'PGPASSWORD=$POSTGRES_PASSWORD psql -U authentik -d authentik -Atc \
  "select client_addr, state, replay_lag from pg_stat_replication;"'
# expect: 192.168.88.42|streaming|...
```

## Planned cutover (move the primary to a different node), short outage
1. Scale `authentik-server` and `authentik-worker` to 0 to freeze writes.
2. Take a dump from the current primary:
   `pg_dump -Fc -U authentik -d authentik` (keep it outside the repo).
3. Scale the old primary's StatefulSet to 0 (so the fence check can't fight the new primary).
4. Set the new primary's StatefulSet to `DB_ROLE=primary` and `PEER_HOST` to the old node, commit, and sync `authentik-postgres` (manual).
5. Wait for `initdb`, then restore the dump into the new primary (`pg_restore --no-owner --no-privileges`), and check row counts.
6. Patch the Endpoints to the new primary's IP (command below), scale Authentik up, and check login.
7. Archive the old primary's data dir (rename, don't delete), then make it a standby: `DB_ROLE=standby`, `PRIMARY_HOST` = new primary, and sync. `pg_basebackup` runs against the empty dir.

The base backup waits for the primary's spread checkpoint (`checkpoint_completion_target 0.9`,
`checkpoint_timeout 5min`), so a new standby takes up to about 5 minutes to start streaming.

## Point the Service at a primary
```bash
kubectl -n authentik patch endpoints authentik-postgresql --type merge -p '{"subsets":[{"addresses":[{"ip":"192.168.88.7"}],"ports":[{"name":"postgres","port":5432,"protocol":"TCP"}]}]}'
```
Use `192.168.88.42` for rpi5.

## Failover (nuc-01 lost, e.g. power cut to the NUC)
Automatic failover is not used. Two nodes can't tell "nuc-01 dead" from "link down", so
an automatic promote risks two writers.
1. Confirm nuc-01 is really down, not just a network split (ping 192.168.88.7 from rpi5).
2. On rpi5: `kubectl -n authentik exec authentik-pg-rpi5-0 -c postgres -- gosu postgres pg_ctl promote -D /var/lib/postgresql/data/pgdata`
   then `touch /var/lib/postgresql/data/ALLOW_PRIMARY`. (Requires the rpi5 StatefulSet to have `DB_ROLE` set to `primary` in git during the outage; change it in git and sync, or patch it live and revert before the next sync.)
3. Repoint the Endpoints to 192.168.88.42 with the patch command above.
4. Scale Authentik up if it was scaled down. Check login.
5. When nuc-01 returns, its data dir still has `ALLOW_PRIMARY`. The entrypoint peer check
   sees rpi5 as a writable primary and fences nuc-01. Archive nuc-01's data dir, then make it
   a standby of rpi5 (`DB_ROLE=standby`, `PRIMARY_HOST=192.168.88.42`), and sync.
   Partition caveat: if nuc-01 is cut off from rpi5 but rpi5 is still up, the peer check
   can't see rpi5. In that case scale `authentik-pg-nuc` to 0 before reconnecting it.

## Notes
- Two writable primaries at once is split-brain. Only one Endpoints target is active.
- Replication uses the `authentik` superuser with the existing password. A dedicated
  replication role is cleaner later.
- The standby keeps 1GB of WAL (`wal_keep_size`) so a short standby outage can catch up without a slot.
- Restic backups are still needed. Replication copies bad writes too.
- History: the rpi5-primary layout ran from 2026-11-29 to 2026-12-02. The move to the NUC
  is in PRs #26-#29.
