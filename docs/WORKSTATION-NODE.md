# rockmachine: intermittent k3s worker (Ubuntu desktop)

**Status (2026-12-04):** joined to the cluster as a tainted worker. The GPU works in
pods. NFD and the NVIDIA device plugin are live through Argo. Open items: the NUT
go-live (waiting on the upsmon password), the sops key re-encryption (`sops updatekeys`),
and Secure Boot (needs BIOS access).

rockmachine is a desktop PC used for browsing and gaming. It is often off because of
power outages. It runs `k3s-agent` at boot as a **tainted** worker. The taint keeps the
normal workloads off it. Only interruptible batch work that tolerates the taint runs here.

## Hardware (measured 2026-12-04)

| Item | Value |
|---|---|
| Board / BIOS | ASRock X570 Phantom Gaming 4, BIOS P5.60 |
| CPU | AMD Ryzen 7 3700X, 8 cores / 16 threads, amd64 |
| RAM | 62 GiB, 8 GiB swapfile |
| GPU | NVIDIA GeForce RTX 3060 Ti (GA104), driver 595.112.07 (open modules) |
| Disk | Samsung 990 PRO 2 TB NVMe, ext4 root, no spare disk |
| 10GbE | `enp36s0`, Aquantia AQC113 (driver `atlantic`), 10000 Mb/s, DHCP `192.168.88.137/24` on the management VLAN |
| 1GbE | `enp10s0`, Intel I211, no link |
| MAC (10G) | `3c:6a:d2:7a:6c:79` (a static DHCP lease on the router is still recommended) |
| OS | Ubuntu 26.04.1 LTS, kernel `7.0.0-44-generic` |
| Desktop | GNOME on Wayland |
| Secure Boot | Disabled. Firmware in Setup Mode. Shim and signed GRUB installed. See below. |

The 10GbE link is on the same VLAN as the nodes. The NUC and rpi5 are on 1GbE, so
the 10G NIC doesn't speed up cluster traffic. It isn't on `eno2` and has no
`/mnt/storage`, so NUC-pinned services must stay on nuc-01.

## Power, shutdown and wake

- **Wake-on-LAN: done.** The `netplan-enp36s0` NetworkManager connection has
  `802-3-ethernet.wake-on-lan magic`, and the NIC reports `Wake-on: g`. It survived the
  reboot. Send a magic packet to `3c:6a:d2:7a:6c:79` to boot it. The BIOS "PCIe devices
  power on" option is still needed for a cold boot from off.
- **Outage shutdown: installed, `DRY_RUN=1`.** `nut-client` is installed and
  `/usr/local/sbin/nut-shutdown` is in place with `NODE_ROLE=rockmachine`. `upsc
  bluetti@192.168.88.7` returns live data from the host. `/etc/nut/upsmon.conf` is not
  written yet because it needs the `upsmon` password. Go-live is pending that password and
  a simulated outage test. `nut-monitor` shows failed until then.
- **Power profile: installed.** On `ONBATT`, `nut-power-profile` saves the active profile
  and switches to `power-saver`. On `ONLINE` it restores the saved profile. Both were
  exercised in dry-run. Still to check live: which user upsmon runs `NOTIFYCMD` as, since
  the sysfs fallback needs root.
- **Tray: installed.** `~/.local/bin/ups_tray.py` runs from GNOME autostart, and its
  process is running. The on-screen check after login is still to do.

## NVIDIA driver and GPU runtime

- **Driver: working.** `nvidia-smi` lists the RTX 3060 Ti with driver 595.112.07. The
  cause of the earlier failure was that the prebuilt module package was for kernel `-31`,
  not `-44`. Fixed by installing `linux-modules-nvidia-595-open-7.0.0-44-generic` and
  `linux-modules-nvidia-595-open-generic-hwe-26.04`, then a reboot.
- **Use Canonical's prebuilt modules** (`linux-modules-nvidia-*`), not `nvidia-dkms-*`.
  They are signed by Canonical, so they load under Secure Boot with no MOK enrolment.
- **Container runtime: done.** `nvidia-container-toolkit` 1.20.2 comes from NVIDIA's apt
  repo (Ubuntu's archive only has the libraries). After a `k3s-agent` restart, k3s wrote
  the `nvidia` runtime into its containerd config.
- **End-to-end test: passed.** A throwaway pod with `runtimeClassName: nvidia`, the
  toleration and `nvidia.com/gpu: 1` ran `nvidia-smi` and printed the RTX 3060 Ti. The pod
  was deleted afterwards.

## Cluster join (done 2026-12-04)

Joined as `rockmachine`, `Ready`, with taint `node-role.homelab/intermittent=true:NoSchedule`,
allocatable CPU 10 and memory ~44 GiB (16 GiB and 6 CPU reserved). The `k3s-agent`
registration, as run:

```bash
curl -sfL https://get.k3s.io | INSTALL_K3S_VERSION=v1.36.5+k3s1 \
  K3S_URL=https://192.168.88.7:6443 K3S_TOKEN=<token> sh -s - agent \
  --node-name rockmachine \
  --node-label node-role.homelab/worker=true \
  --node-label node-role.homelab/intermittent=true \
  --node-label homelab/gpu=nvidia-3060ti \
  --node-taint node-role.homelab/intermittent=true:NoSchedule \
  --kubelet-arg=system-reserved=memory=16Gi,cpu=6 \
  --kubelet-arg=eviction-hard=memory.available<2Gi
```

Pods on the node today: `node-exporter` (its chart tolerates all taints), the NFD worker
and the NVIDIA device plugin. Nothing else is scheduled there.

- Gaming: `sudo systemctl stop k3s-agent` on the host, or `kubectl cordon rockmachine`.
- Batch pods opt in with the toleration `node-role.homelab/intermittent` (`NoSchedule`).
  They must not use PVCs or local-path volumes, because they would be tied to a machine
  that is often off.

## GitOps changes (pushed to `main`)

- `bootstrap/apps/infra-node-feature-discovery.yaml`: NFD chart 0.20.1, with a worker
  toleration for the intermittent taint. Sync-wave 11. Its post-delete finalizers are
  declared in git, the same as the Longhorn Application.
- `bootstrap/apps/infra-nvidia-device-plugin.yaml`: device plugin chart 0.20.2, with
  `runtimeClassName: nvidia`, the NFD subchart disabled, and the intermittent toleration.
  Sync-wave 11, so a GPU add-on can't block the core waves.
- **Affinity:** NFD labels a VGA device by class and vendor, as
  `feature.node.kubernetes.io/pci-0300_10de.present`. The chart default expects
  `pci-10de.present`, which NFD doesn't emit. The first push therefore matched zero nodes.
  The Application still showed Healthy, because zero desired pods is healthy. The fix
  (`eeb49c4`) matches the label NFD emits and keeps `nvidia.com/gpu.present` as a fallback.
- Result: `nvidia.com/gpu: 1` on the node, the device plugin running on rockmachine, and
  `root` in sync.

## NVRAM check: can Secure Boot be turned on from the OS?

Read-only check on 2026-12-04:

- `SetupMode` = 1. No PK, KEK or db is enrolled.
- `SecureBoot` = 0, and its efivar has the immutable flag (`chattr +i`). The firmware
  owns that value, so it can't be written from Linux.
- Turning Secure Boot on from the OS would mean enrolling PK/KEK/db through efivarfs
  while the firmware is in Setup Mode. That is possible in principle, but it is not
  verified on this board, and a wrong write is only undone by clearing keys in the BIOS.
  It isn't done.

**Conclusion:** use the BIOS path below. It is the supported one and keeps the Microsoft
keys shim needs.

## Secure Boot (planned, last step)

Secure Boot is off, and the firmware is in Setup Mode. Enable it only after the GPU,
the cluster join and the NUT setup are verified. They are, apart from NUT go-live.

1. Pre-check over SSH: `mokutil --sb-state` (disabled), `sudo apt full-upgrade` for current
   shim and GRUB, and the 595 module matching the running kernel.
2. BIOS (Security tab): Secure Boot, mode **Standard**, **Install default Secure Boot keys**,
   then enable Secure Boot, save and exit. Don't choose "Custom" or clear the keys.
3. Verify after boot: `mokutil --sb-state` (enabled), `/sys/kernel/security/lockdown`
   (`integrity`), `nvidia-smi`, `systemctl is-active k3s-agent`.
4. Rollback: BIOS, Secure Boot disabled. No disk changes are involved.

## Secrets (sops)

- rockmachine has its own software age key. Public key
  `age1c4ku4z7dfw77uucpgl9tkn2gnmj4r3x3xcsnjrs9pcxdfa50eenq9tvn8m`. The private key stays
  on rockmachine.
- **At rest, the key is sealed to the TPM.** The plaintext `keys.txt` was removed. The
  sealed copy is `~/.config/sops/age/keys.txt.cred`, made with
  `systemd-creds encrypt --with-key=tpm2 --tpm2-pcrs= --name=sops-age`. Empty PCRs mean
  no PCR binding, so enabling Secure Boot later doesn't break unsealing. Only this
  machine's TPM can unseal it.
- Use it with `SOPS_AGE_KEY="$(sops-age-key)" sops -d FILE`. `~/.local/bin/sops-age-key`
  runs `sudo systemd-creds decrypt`, because `/dev/tpmrm0` is owned by `tss` and the user
  isn't in that group. Decryption was verified with `age`. The key is not a recipient of
  any `*.enc.yaml` yet.
- **Recovery:** if the TPM is cleared or the board is replaced, the key is lost. Only
  rockmachine's recipient is affected, since the Mac and YubiKey stay as recipients.
- It is added to `.sops.yaml` as the fourth recipient. Existing `*.enc.yaml` files don't
  have it until `sops updatekeys -y <file>` runs on each one, which needs Touch ID or the
  YubiKey. Until then rockmachine can't decrypt them. See `docs/SECRETS.md`.
- `sops` 3.13.3 is installed in `/usr/local/bin`, from the upstream release. The checksum was
  verified against the release's checksums file. Ubuntu's archive doesn't package sops.
  `age` is installed from apt.
- Verified: `SOPS_AGE_KEY="$(sops-age-key)" sops -d apps/nut/secret.enc.yaml` decrypts on
  rockmachine. The output went to /dev/null and wasn't printed.

## Monitoring

- **Host metrics:** node-exporter and the kubelet are scraped at `192.168.88.137`.
- **GPU metrics:** the DCGM exporter (`bootstrap/apps/platform-dcgm-exporter.yaml`, chart
  4.10.0) runs on rockmachine with the nvidia runtime. It doesn't request `nvidia.com/gpu`,
  so batch pods keep the single GPU. It exports `DCGM_FI_DEV_GPU_UTIL_RATIO`,
  `DCGM_FI_DEV_GPU_TEMP_CELSIUS`, `DCGM_FI_DEV_BOARD_POWER_WATTS`, `DCGM_FI_DEV_FB_USED_BYTES`
  and others. Profiling counters (`DCGM_FI_PROF_*`) are skipped because the consumer card
  doesn't support them.
- **Availability alerts:** the chart's `TargetDown`, `KubeNodeNotReady` and
  `KubeNodeUnreachable` are disabled in `platform-monitoring.yaml`. The rewrites in
  `platform/monitoring/prometheusrule-rockmachine.yaml` exclude rockmachine, so the other
  nodes still alert. **Trade-off:** rockmachine's own outages aren't alerted on. Its
  metrics and the other alerts still apply.

## Verification checklist

- `nvidia-smi` lists the RTX 3060 Ti: **done**.
- `ethtool enp36s0 | grep Wake-on` shows `g`: **done** (after reboot).
- `kubectl get node rockmachine` is `Ready`, with the taint: **done**.
- GPU pod test with the toleration and `nvidia.com/gpu: 1`: **done**.
- `nut-monitor` shows `bluetti@192.168.88.7 (secondary)` with no login errors: **open**
  (needs the upsmon password).
- Tray icon in the top bar shows the charge: **open** (visual check after login).
- Secure Boot enabled, with lockdown `integrity` and the GPU still working: **open**.

## Known issues (outside rockmachine)

On rpi5, `longhorn-manager`, `longhorn-csi-plugin`, `engine-image-ei` and the monitoring
node-exporter pods have been in `CreateContainerError` for 3–4 days. That predates the
rockmachine join. The containerd error is "failed to reserve container name" (a stuck
name reservation). It makes the `longhorn` and `monitoring` Applications show Progressing.
Not investigated or fixed here.
