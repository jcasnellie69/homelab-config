<!-- D121526T0830 | CHG-FLEET-UNIT-HEALTH-001 | create converge log (LANES.md §5 exit protocol) | JC | homelab-config -->
# Converge log

Append-only. Newest last. One entry per change-ID per session (LANES.md §5).

---

## 2026-12-15 — CHG-FLEET-UNIT-HEALTH-001 — fleet failed units + event-driven repair

**What moved**

- CT 409 (pve-ansible) is unprivileged again. The rootfs ownership was shifted
  offline:
  - 550,263 paths and 50 ACLs shifted, 0 errors.
  - vzdump taken first.
  - Config backups are in `alpha:/var/log/chg-fleet-unit-health/config-backups/`.
- CT 409 rootfs grown from 28G to 44G (`pct resize`). It was at 100% and
  blocked Semaphore's clone.
- alpha:
  - fstab entries for `/mnt/fileserver/*` now use `x-systemd.automount`.
  - Start order: VM 101 order=1 up=60, CT 409 order=2.
  - Hookscript `local:snippets/ct409-require-nfs.sh` added.
  - The old `pve-guests` drop-in was neutralised (backup kept).
  - 14 stranded artifact files were reconciled into the NFS export.
- VM 101:
  - `nsswitch` changed to `files dns`; postfix set to `loopback-only`.
  - ACLs on the exports for uid/gid 100000.
- CT 200: `ip6=dhcp` removed (DHCPv6 hang).
- CTs 100/104/106/203: LXC-irrelevant units masked where they were failing.
- CT 409:
  - Semaphore cookie keys rotated (they had been printed during discovery).
  - git `safe.directory` entries added.
  - The system-wide Ansible collections (`/usr/share/ansible/collections`)
    were upgraded: community.general 14.1.0, community.proxmox 2.1.0,
    ansible.posix 2.2.2. Backups are in `/root/artifacts/ansible/`.
- OnFailure hook deployed to alpha and all 12 guests.
- New Semaphore project `fleet-remediation` (id 2):
  - templates `remediate-unit`, `unit-health-audit` (hourly), `toolchain-update`
    (weekly) and `fleet-unit-health`
  - users `fleet-bot` and `unit-notify`
  - SSH key trusted on alpha and vm109, accepted only from 192.168.4.52.

**Verified**

- The audit reports 0 anomalies across all 13 hosts, both from the CLI and
  through Semaphore.
- The `fleet-unit-health` and `unit-failure-hook` playbooks are idempotent: a
  second run changes nothing.
- Live pipeline test on CT 103 (test units removed afterwards):
  - repair path: Semaphore task 26 repaired the unit and verified it active
  - unknown signature: NEEDS HUMAN
  - rate limit: NEEDS HUMAN
- Classifier selftest passes 8/8. ansible-lint passes at the production
  profile.

**In flight / next session must know**

- Branch `wip/CHG-FLEET-UNIT-HEALTH-001`, with a draft PR against main.
  Semaphore runs from that branch. After the merge, run
  `scripts/hc/semaphore_fleet_bootstrap.py --git-branch main`.
- Semaphore task 17 is stuck in `waiting`. It was left over from the v2.9
  `app=ansible` panic and is harmless; stop it from the UI if you like.
- Not done (proposed follow-up): a Prometheus exporter + Alertmanager rule on
  CT 203 as a second, independent trigger into `remediate-unit`.
- Unchanged by design: `gh` is not installed and `repository-curator-agent.timer`
  is still disabled.
- Supersedes `wip/CHG-NFS-PERSIST-001`, whose ordering was circular. That
  branch was not touched.
- Runbook: `docs/runbooks/fleet-unit-health.md`.
