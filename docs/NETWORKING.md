# Networking: two NICs on nuc-01 (eno1 / eno2)

The NUC has two NICs. Bulk traffic goes over the 2.5G NIC, while management and
cluster traffic stay on the built-in 1G NIC. There's no Multus or macvlan: workloads
use the host's own addresses through `hostNetwork` or Traefik `hostPort`.

| NIC | Speed | VLAN / subnet | Host IP | Used for |
|---|---|---|---|---|
| `eno1` (built-in, e1000e) | 1 GbE | core, `192.168.88.0/24`, gw `.1` | `192.168.88.7` | k8s API, flannel ↔ rpi5, cloudflared (remote traffic incl. remote Jellyfin), Home Assistant, qBittorrent WebUI |
| `eno2` (USB, r8152) | 2.5 GbE | VLAN 2 (restricted, not visible to guests), `192.168.2.0/24`, gw `.1` | `192.168.2.65` | SMB, LAN Jellyfin through Traefik, all qBittorrent P2P in and out |

Both nodes keep their cluster IPs on the core VLAN (`nuc-01` `.7`, `rpi5` `.42`). The
heavy LAN clients (TV, PCs, Macs) are on VLAN 2, so traffic to `192.168.2.65` stays on
the switch and never goes through the gateway. WAN choice and multi-WAN balancing stay
on UniFi; the NUC only sends traffic to the gateway of the VLAN it leaves on.

## Host routing (netplan, not in git)

```
default via 192.168.88.1 dev eno1                    # main table
from 192.168.2.65 lookup 200                          # ip rule
table 200: default via 192.168.2.1 dev eno2
```

Anything that binds to `192.168.2.65` (smbd, libtorrent) leaves via eno2 and the VLAN 2
gateway, including to the internet. Everything else uses eno1.

Known limitation: a client on *another* VLAN that connects to Traefik on
`192.168.2.65` gets its replies via eno1. Pod-sourced replies use the main table, so
the path is asymmetric. Clients on VLAN 2 and the host-network services (SMB,
qBittorrent) aren't affected. If this matters, mark connections that arrive on eno2
(`iptables -t mangle ... CONNMARK`) and add `ip rule fwmark ... lookup 200`.

## Per service

### Traefik: both NICs (`infrastructure/traefik/traefik-values.yaml`, `helm upgrade`)
- Pinned to `nuc-01`. Exposed through `hostPort` 80/443, so it answers on `.7` and
  `.65`. The Service is `ClusterIP`; there's no ServiceLB/svclb, which would
  masquerade the client IP.
- hostPort only DNATs, so Traefik sees the real client IP. The Jellyfin password-login
  allow-list (`192.168.0.0/16`) depends on this.
- cloudflared reaches Traefik through the ClusterIP Service. Remote traffic enters on
  eno1.
- Upgrade:
  `helm --kube-context homelab-cluster -n traefik upgrade traefik traefik/traefik --version 42.1.3 -f infrastructure/traefik/traefik-values.yaml`.
  `maxSurge: 0` because a second pod could never get the hostPorts.

### Jellyfin (`apps/jellyfin`): plain pod network
- UniFi local DNS: `jellyfin-homelab.example.com` A → `192.168.2.65`. LAN clients go
  through Traefik on eno2 with the Let's Encrypt cert, at up to 2.5G. Off-LAN clients
  resolve to Cloudflare.
- DLNA and auto-discovery (UDP 1900/7359) don't cross the pod network. Clients use the
  hostname.

### qBittorrent (`apps/qbittorrent`): hostNetwork, P2P pinned to eno2
- The `qbittorrent-network` ConfigMap is written into `qBittorrent.conf` by the
  `init-network` init container on every start:
  `Session\Interface=eno2`, `Session\InterfaceAddress=192.168.2.65`,
  `Session\Port=6881`, and UPnP/NAT-PMP off.
- libtorrent binds its listen and outgoing sockets to eno2, so P2P never uses eno1. If
  eno2 is down, P2P stops.
- Boot ordering: the `wait-eno2` init container waits up to 300s for `192.168.2.65` to
  exist on the host before qBittorrent starts. The liveness probe
  (`nc -z 192.168.2.65 6881`, 60s initial delay) restarts the container if P2P stops
  listening, for example after an eno2 flap. While eno2 is down, expect probe warnings
  in pod events.
- UniFi port-forward: TCP+UDP `6881 → 192.168.2.65` (per WAN as needed).
- The WebUI (8080) listens on every host IP. Traefik + Authentik forward-auth go through
  the `qbittorrent-webui` Service.

### SMB (`apps/samba`): hostNetwork, eno2 only
- `smbd` binds `192.168.2.65` (and `127.0.0.1`) on port 445; NetBIOS is off.
- avahi (Finder / Time Machine discovery) is limited to eno2, and wsdd2 (Windows
  discovery) to `-i eno2`.
- smbd reads its `interfaces` list once at startup, so `start.sh` waits up to 300s for
  `192.168.2.65` to exist before it starts smbd and avahi. The liveness probe
  (`nc -z 192.168.2.65 445`, 120s initial delay) restarts the container if smbd is no
  longer listening on the LAN address. Without the wait, a NUC reboot where eno2 comes up
  late leaves smbd on `127.0.0.1` only, and Mac clients get "connection refused". That
  happened on 2026-12-02 and needed a manual pod delete.
- Shares: `downloads`, `media`, `general` and `timemachine`, all from `/mnt/storage`.
  Accounts come from Authentik: see [AUTH.md](AUTH.md#smb).

### Home Assistant, Mosquitto
Unchanged. Home Assistant is hostNetwork on the NUC (core VLAN); Mosquitto is described
in [HOMEASSISTANT.md](HOMEASSISTANT.md).

## History: Multus + macvlan (removed 2026-11-29)

qBittorrent and Jellyfin used to get a macvlan interface on eno2 through Multus. That
gave them a new IP and MAC on every restart, six near-duplicate NADs and a sync-wave
dependency for everything else, so it was replaced by the host-IP model above.

How it was removed, in case the same thing is ever needed again:
1. A privileged `hostNetwork` + `hostPID` pod on the NUC (so it needs no CNI) waits until
   the Multus process is gone, then deletes `00-multus.conflist` and `multus.d/` from
   `/var/lib/rancher/k3s/agent/etc/cni/net.d/` and checks that `10-flannel.conflist` is
   still there. This replaces ssh+sudo, which needs an interactive password on the NUC.
2. Delete the `multus` and `macvlan` Applications (git removal plus a pruning sync of
   `root`).

Order matters. The thin Multus plugin leaves `00-multus.conflist` and a kubeconfig with
its ServiceAccount token in the CNI dir. containerd uses the lowest-named config, so
once the DaemonSet and its token are gone, every new pod sandbox on nuc-01 fails until
that file is removed. Running pods are not affected.
