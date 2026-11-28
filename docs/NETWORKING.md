# Macvlan & Multi-NIC Setup (eno1 & eno2)

This homelab cluster uses **Multus CNI** to split workloads across two physical network adapters on `nuc-01`:

- **`eno1` (1GbE - Management Network)**:
  - Subnet: `192.168.88.0/24` (Host IP: `192.168.88.7`, Gateway: `192.168.88.1`)
  - Primary network adapter used by k3s Flannel overlay (`10.42.0.0/16`), Traefik ingress controller, Cloudflared tunnel, and internal inter-pod communication (`eth0`).
  - Available for secondary direct attachment via `macvlan-eno1` (IP range `192.168.88.200 - 192.168.88.240`).

- **`eno2` (2.5GbE - Workload Network)**:
  - Subnet: `192.168.2.0/24` (Host IP: `192.168.2.65`, Gateway: `192.168.2.1`)
  - Dedicated for bandwidth-intensive workloads (Samba from host, qBittorrent, Jellyfin, etc.) to prevent NIC throttling on management services.
  - Available via `macvlan-eno2` and `macvlan-eno2-routed` (IP range `192.168.2.200 - 192.168.2.240`).

---

## Network Attachment Definitions (`macvlan-networks.yaml`)

The following NetworkAttachmentDefinitions are configured in namespaces `default` and `home-apps`:

| Name | Interface | Subnet / Range | Routes | Use Case |
|---|---|---|---|---|
| `macvlan-eno1` | `eno1` | `192.168.88.200-240` | Local subnet | Direct LAN IP on management network |
| `macvlan-eno2` | `eno2` | `192.168.2.200-240` | Local subnet | 2.5GbE LAN access (e.g., local storage/NAS) |
| `macvlan-eno2-routed` | `eno2` | `192.168.2.200-240` | Public (non-bogon) IPv4 prefixes + `192.168.2.0/24` via `192.168.2.1`; no default route | Heavy internet traffic (torrents, high throughput) |

---

## How to Attach Pods

To attach any Pod, Deployment, or StatefulSet to the 2.5GbE adapter:

### Example: Heavy Outbound Traffic (e.g., qBittorrent, Jellyfin)
Set the pod template annotation to `macvlan-eno2-routed`. `macvlan-eno2-routed` installs routes only for public (non-bogon) destinations and the local subnet, so the pod's default route stays on `eth0` and cluster traffic (e.g., Service CIDR `10.43.0.0/16`) keeps working. The `initContainer` below is therefore usually not needed; keep it only if you need to force a route:

```yaml
spec:
  template:
    metadata:
      annotations:
        k8s.v1.cni.cncf.io/networks: macvlan-eno2-routed
    spec:
      initContainers:
        - name: init-routes
          image: busybox:latest
          command:
            - sh
            - -c
            - |
              set -e
              ETH0_GW=$(ip route show 10.42.0.0/16 | awk '{print $3}')
              if [ -z "$ETH0_GW" ]; then
                ETH0_GW=$(ip route show dev eth0 | awk '/default via/ {print $3}')
              fi
              if [ -n "$ETH0_GW" ]; then
                ip route add 10.43.0.0/16 via "$ETH0_GW" dev eth0 || true
              fi
          securityContext:
            capabilities:
              add:
                - NET_ADMIN
```

### Example: Direct IP on 1GbE Management Network
```yaml
spec:
  template:
    metadata:
      annotations:
        k8s.v1.cni.cncf.io/networks: macvlan-eno1
```

---

## Files

- `multus.yaml`: Multus CNI CRDs, ServiceAccount, RBAC, and DaemonSet with automated CNI plugin provisioning for k3s.
- `macvlan-networks.yaml`: NetworkAttachmentDefinitions for `eno1` and `eno2`.
- `qbittorrent.yaml`: Deployment updated with `macvlan-eno2-routed`.
- `jellyfin.yaml`: Jellyfin deployment with `macvlan-eno2-routed`, Intel i915 QuickSync hw-acceleration, and `/mnt/storage/downloads` media mounts.
