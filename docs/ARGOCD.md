# Argo CD: how applications sync

Day-to-day guide to how a change in git becomes a change in the cluster. For the
one-time install see [BOOTSTRAP.md](BOOTSTRAP.md) §5; for secrets see
[SECRETS.md](SECRETS.md).

## Overview: app-of-apps

```
git (main)
  └─ bootstrap/root-app.yaml        applied by hand ONCE
       └─ bootstrap/apps/           17 child Application manifests
            ├─ infra-*.yaml     → infrastructure/<name>
            ├─ platform-*.yaml  → platform/<name>
            └─ app-*.yaml       → apps/<name>
                                    └─ Kustomize leaf → Deployments, Services, …
```

- The **root app** (`root`) watches `bootstrap/apps/` on `main`. Each file there is
  an Argo CD `Application` that points at one leaf directory.
- Every leaf is a plain Kustomize base. `authentik` and `monitoring` are
  multi-source: a Helm chart plus a git path for extra manifests and secrets.
  `loki`, `alloy` and `smartctl-exporter` are Helm-only, with no leaf directory.
  For all five, the Helm values are inline (`valuesObject`) in
  `bootstrap/apps/platform-*.yaml`, so changing them is a `bootstrap/apps` change
  (see the note on syncing `root` below).
- All apps use `project: default` and the in-cluster destination
  (`https://kubernetes.default.svc`). There are no ApplicationSets.
- The root app is the only thing applied with `kubectl`. Everything else comes
  from git. **Do not `kubectl apply` app manifests by hand.**

## Sync policy

Every Application uses the same policy:

```yaml
syncPolicy:
  automated:
    prune: true
    selfHeal: true
  syncOptions:
    - CreateNamespace=true
    - ServerSideApply=true
```

**The root app is the exception: it has no `automated` block** (live it only sets
`CreateNamespace=true`), so it syncs only when you trigger it. That makes changes to
the Application manifests themselves (new or removed apps, Helm values, sync
policies) a deliberate step:

```bash
argocd app sync root --core
# or, without the argocd CLI:
kubectl -n argocd patch application root --type merge \
  -p '{"operation":{"sync":{"prune":true}}}'
```

> `bootstrap/root-app.yaml` in git still declares `automated: {prune, selfHeal}`.
> It is applied by hand and not managed by itself, so the live object is what
> counts. Don't re-apply that file unless you want root auto-sync back.

| Setting | Effect here |
| --- | --- |
| `automated` | Argo syncs on its own when git changes. No manual "Sync" click. |
| `prune: true` | Resources removed from git are deleted from the cluster. |
| `selfHeal: true` | Manual changes in the cluster (`kubectl edit`, `scale`, …) are reverted to match git. |
| `CreateNamespace=true` | The destination namespace is created if missing, so leaves don't ship `Namespace` manifests. |
| `ServerSideApply=true` | Uses server-side apply. It copes with large manifests/CRDs and field-ownership conflicts. |
| finalizer `resources-finalizer.argocd.argoproj.io` | Deleting an Application also deletes everything it manages (cascade). |

Not used: `ignoreDifferences`, `retry`, `PruneLast`, `Replace`, and per-resource
sync-wave annotations.

## Sync waves

Order is set **per Application** with the annotation
`argocd.argoproj.io/sync-wave`. Lower waves sync first, and Argo waits for a wave
to be healthy before starting the next. Children sync in this order:

| Wave | Application | Why |
| --- | --- | --- |
| -10 | multus | CNI that other pods attach to |
| -9 | macvlan | NetworkAttachmentDefinitions, which need multus |
| -8 | cert-manager | ClusterIssuer and certificates |
| -7 | cloudflared | Tunnel, which needs networking |
| 0 | authentik, authentik-postgres | Identity provider (and its database) that apps authenticate against |
| 1 | monitoring, loki | Metrics, dashboards, log store. monitoring installs the ServiceMonitor CRDs |
| 2 | alloy, smartctl-exporter | Need Loki / the ServiceMonitor CRD from wave 1 |
| 10 | home-assistant, mosquitto, zigbee2mqtt, qbittorrent, jellyfin, samba, dashboard, backups | User workloads |

Not managed by Argo: the **Traefik** release and the **cert-manager controller**
are Helm installs done by hand (see [BOOTSTRAP.md](BOOTSTRAP.md) §2–3). The
`cert-manager` Application only syncs the ClusterIssuer and its secret. Upgrade
those two with `helm upgrade`, not by pushing to git.

A new app that depends on nothing special should use `"10"`. If a wave's
Application is unhealthy, later waves wait, so a broken `multus` blocks
everything after it.

## Day-to-day workflow

1. Edit manifests, run `kustomize build <leaf>` locally if you like.
2. Commit and push to `main`. CI (`.github/workflows/validate.yaml`) builds every
   leaf and `bootstrap/apps`, and fails on unencrypted `*.enc.yaml`.
3. Argo polls git about every 3 minutes, then syncs child apps automatically. If
   the change touched `bootstrap/apps/`, also sync `root` (see above).

To avoid waiting for the poll:

```bash
# CLI without a server login: talks to the cluster through kubectl
kubectl config set-context --current --namespace=argocd
argocd app list --core
argocd app get jellyfin --core
argocd app diff jellyfin --core          # what would change
argocd app sync jellyfin --core          # sync now
argocd app get jellyfin --refresh --core # re-read git

# no argocd CLI: force a hard refresh with kubectl
kubectl -n argocd annotate application jellyfin \
  argocd.argoproj.io/refresh=hard --overwrite

# status of everything
kubectl -n argocd get applications       # want: Synced / Healthy
```

UI: `kubectl -n argocd port-forward svc/argocd-server 8080:443`, then open
<https://localhost:8080>. The initial admin password is in the
`argocd-initial-admin-secret` secret. Use `argocd login localhost:8080` if you'd
rather use the CLI against the server.

## Add a new app

1. Create the leaf directory `apps/<name>/` with a `kustomization.yaml` and your
   manifests. Use `platform/<name>` or `infrastructure/<name>` for those tiers.
   For secrets, add `secret.enc.yaml` plus a KSOPS generator (see
   [SECRETS.md](SECRETS.md) and `apps/mosquitto/`). Name the generator
   `secret-generator.yaml`: CI uses that exact filename to know a leaf needs
   KSOPS and must not get a plain `kustomize build`.
2. Create `bootstrap/apps/app-<name>.yaml`. Copy
   `bootstrap/apps/app-jellyfin.yaml` and change:
   - `metadata.name`
   - `spec.source.path` (`apps/<name>`)
   - `spec.destination.namespace` (`home-apps` for user workloads)
   - the sync-wave (`"10"` for apps)
3. Add the file to `resources:` in `bootstrap/apps/kustomization.yaml`.
4. Push to `main`, then sync `root`. That creates the new Application, which
   then syncs the leaf on its own.
5. If it is a public service, add it to `SERVICES` in `apps/dashboard/index.html`.
6. Placement: if the app needs `eno2`, `/mnt/storage`, `/dev/dri` or an amd64-only
   image, add `nodeSelector: {kubernetes.io/hostname: nuc-01}`. Otherwise it may
   land on the arm64 `rpi5` (see [RPI-NODE.md](RPI-NODE.md)).

Name prefixes: `infra-`, `platform-`, `app-`.

## Remove an app

Delete its line from `bootstrap/apps/kustomization.yaml` and delete
`bootstrap/apps/app-<name>.yaml`, push, then sync `root` with prune. Because the
child has the resources finalizer, Argo deletes the Application and everything it
created. PVCs and data go with it, so check [BACKUPS.md](BACKUPS.md)
first.

## Secrets at sync time

Secrets are SOPS+age files (`*.enc.yaml`). When Argo's repo-server renders a leaf
whose `kustomization.yaml` lists a KSOPS generator, it decrypts them using the
`argocd/sops-age` secret (mounted into the repo-server, `SOPS_AGE_KEY_FILE`). That
secret is created by hand during bootstrap and is **not** in git. Kustomize
needs `--enable-alpha-plugins --enable-exec`, set in `argocd-cm`.

## Pause or change sync behaviour

- **`selfHeal` reverts manual edits.** To experiment on a live object, pause
  auto-sync first:
  ```bash
  argocd app set jellyfin --sync-policy none --core
  ```
  This holds until the next sync of `root`, which restores the child's
  `automated` block from git. Root doesn't auto-sync, so that only happens when
  someone syncs it. To make a pause permanent, edit the Application in git.
- **Scale to zero temporarily:** commit `replicas: 0`. A `kubectl scale` is
  reverted within seconds.
- **Adopting existing workloads (first sync):** see the non-destructive
  procedure in [BOOTSTRAP.md](BOOTSTRAP.md).

## Troubleshooting

| Symptom | Check / fix |
| --- | --- |
| App stuck `OutOfSync` and flips back | Something else mutates the object (a controller or webhook). Look at `argocd app diff <app> --core`, then fix the manifest or add `ignoreDifferences`. |
| `Unknown` / `ComparisonError` mentioning `ksops` or `age` | The repo-server can't decrypt. Check `kubectl -n argocd get secret sops-age`, that the key matches the recipient in `.sops.yaml`, and the repo-server logs. |
| `kustomize build` error in Argo but fine locally | Argo uses its own bundled kustomize with the plugin flags above. Run `kubectl -n argocd logs deploy/argocd-repo-server`. |
| New app doesn't appear | `root` is synced manually, so sync it. Also check the file is listed in `bootstrap/apps/kustomization.yaml`. |
| Pod `Pending` with a volume node-affinity conflict | local-path PVs are bound to one node. The pod's `nodeSelector` must match the node holding the PVC; moving it means a new PVC plus a data copy. |
| Later apps never start | An earlier wave isn't `Healthy`. Run `kubectl -n argocd get applications -o wide`. |
| Application won't delete (stuck `Terminating`) | The resources finalizer is still deleting children. Find the blocker with `kubectl -n <ns> get all`. As a last resort, patch out the finalizer: `kubectl -n argocd patch app <app> --type merge -p '{"metadata":{"finalizers":null}}'` (leaves the resources orphaned). |
| Change pushed but nothing happens | Wait for the poll or hard-refresh (see above). Confirm the commit is on `main`, since `targetRevision` is `main`. |
