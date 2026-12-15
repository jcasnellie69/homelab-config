<!-- D121526T0830 | CHG-FLEET-UNIT-HEALTH-001 | fleet unit health + event-driven repair runbook | JC | alpha + all guests -->
<!-- D121526T1000 | CHG-FLEET-UNIT-HEALTH-001 | all three cluster nodes; restart-loop check; hourly debounce | JC | alpha, charlie, pve -->
# Fleet unit health and event-driven repair

Covers all three cluster nodes and every guest on them:
- `alpha` (192.168.4.10)
- `charlie` (.30): Pi-hole CT 115, Home Assistant VM 102
- `pve` (.249): Scrypted CT 10443

When guests or nodes are added, re-check with `pvecm nodes` and
`pvesh get /cluster/resources`; the audit covers only what
`inventory/pve-guests.yml` lists.

Any systemd service or mount that fails anywhere is reported to Semaphore within seconds. A bounded,
allowlisted repair is attempted at most once per hour per unit, and every
outcome is logged. Anything the catalog doesn't cover goes to a human, never a
guess.

## Flow

```mermaid
flowchart LR
  F[unit enters failed state<br/>any service or mount, any host] -->|OnFailure=| N[unit-failure-notify@unit<br/>debounce 3600 s, never fails]
  N -->|POST /api/project/2/tasks<br/>task_runner token| S[Semaphore CT 409<br/>template remediate-unit]
  S --> R[remediate-unit.yml]
  R --> Q{still failed?}
  Q -- no --> E1[self-recovered]
  Q -- yes --> C[classify_unit_failure.py<br/>+ unit-remediation-catalog.yml]
  C -->|report signature / unmatched| H[NEEDS HUMAN<br/>red task]
  C -->|repair signature| L{rate limit<br/>1/host/unit/h}
  L -- exceeded --> H
  L -- ok --> A[bounded action] --> V{verify active}
  V -- yes --> OK[repaired]
  V -- no --> H
  E1 & OK & H --> J[/srv/artifacts/hc/unit-events.jsonl/]
  AU[unit-health-audit hourly :17] --> AJ[/srv/artifacts/hc/unit-health-latest.json/]
```

The hook is the fast path. The hourly audit is the safety net: it catches
anything the hook missed (a broken notifier, Semaphore down, failures from
before the hook existed) and the structural problems a unit failure only hints
at.

## Pieces

| Piece | Where |
|---|---|
| Guest-class swimlanes (`pve_host`, `lxc_unpriv`, `lxc_priv`, `vm_ssh`, `vm_agent`) | `deploy/ansible/inventory/pve-guests.yml` |
| One command abstraction over all guest classes | `deploy/ansible/playbooks/tasks/guest_cmd.yml` |
| Hook (notifier, units, drop-ins, env) | `deploy/ansible/playbooks/unit-failure-hook.yml`, `deploy/ansible/files/unit-failure-hook/` |
| Remediation | `deploy/ansible/playbooks/remediate-unit.yml` |
| Signature catalog / classifier | `configs/unit-remediation-catalog.yml`, `scripts/hc/classify_unit_failure.py --selftest` |
| Audit | `deploy/ansible/playbooks/unit-health-audit.yml` |
| Known-anomaly converge | `deploy/ansible/playbooks/fleet-unit-health.yml` |
| Toolchain currency (weekly) | `deploy/ansible/playbooks/toolchain-update.yml`, `deploy/ansible/collections/requirements.yml` |
| Semaphore setup (idempotent) | `scripts/hc/semaphore_fleet_bootstrap.py` |
| Semaphore SSH trust | `deploy/ansible/playbooks/semaphore-ssh-trust.yml` |
| CT UID-shift repair (manual, human gate) | `scripts/hc/ct_uid_shift_repair.py`, `deploy/ansible/playbooks/ct-uid-shift-repair.yml` |
| Host NFS boot ordering | `deploy/ansible/playbooks/fileserver-mount-hardening.yml` |

Containers are reached with `community.proxmox.proxmox_pct_remote` (SSH to
their own node, then `pct exec`). VMs 101 and 102 are reached through their QEMU
guest agent from their node. No guest needs an SSH key of its own. Home
Assistant OS (VM 102) is audited but gets no hook: its root filesystem is a
read-only image (group `hook_unsupported`).

## Semaphore (CT 409, project `fleet-remediation`)

| Template | Trigger |
|---|---|
| `remediate-unit` | OnFailure hook (extra vars `target_host`, `unit`, `unit_result`) |
| `unit-health-audit` | schedule `17 * * * *` |
| `toolchain-update` | schedule `30 4 * * 0` |
| `fleet-unit-health` | manual |

- The repository is a git clone of branch `wip/CHG-FLEET-UNIT-HEALTH-001`
  from `/mnt/repos/homelab-config`, so only **committed** code runs. After
  the PR merges, repoint it to `main`:
  `scripts/hc/semaphore_fleet_bootstrap.py --git-branch main`.
- Users: `fleet-bot` (admin; bootstrap only) and `unit-notify` (task_runner on
  this project only; its token is the one guests hold).
- Root-only secrets in `/etc/semaphore/`:
  - `fleet-bootstrap.json`: logins
  - `fleet-notify.token`: notifier token
  - `keys/fleet-remediation`: SSH key (owned by semaphore)

  `fleet-ids.json` holds the project and template ids. It contains no
  secrets.
- The SSH key is accepted on alpha, charlie, pve and vm109, only `from="192.168.4.52"`.

## Audit checks

| Check | What it flags |
|---|---|
| failed units | `systemctl --failed` on every node and guest |
| restart loops | services stuck in `auto-restart`. They never reach "failed", so OnFailure fires but the failed-unit check misses them. On 2026-12-15, pve netifyd had restarted 74,995 times and CT 200 loki 108,117 times. |
| unmapped owners | unowned core system paths: the UID-shift signature |
| disk / inodes | writable local filesystems at or above 85%, or above a per-mount `disk_threshold_overrides` value (the Scrypted NVR mounts use 95%) |
| thin pools | LVM thin-pool data or metadata at or above 85%, on every node |
| CT privilege / bind mounts | privilege flag vs rootfs owner; `/mnt/fileserver` bind sources not on NFS |
| blind spots | a reachable host returning no disk data, or a node returning no host-side results |

## Catalog: what is auto-repaired

| Signature | Action | Notes |
|---|---|---|
| `uid-shift` | report | Human gate. The repair is `ct-uid-shift-repair.yml`, after a vzdump |
| `start-limit-hit` | reset-failed + one start | Also matches the journal line `Start request repeated too quickly`, because systemd 257 keeps `Result=exit-code` |
| `permission-denied-runtime-dir` | `systemd-tmpfiles --create` + restart | |
| `dependency-down` | restart the dependencies, then the unit | Only for units with a `dependencies` entry |
| `nfs-mount-timeout` | retrigger the mount/automount | |
| `transient-exit` | one restart | Only for `restartable_units` |
| anything else | report | |

Auto-repair never deletes files, flips privileges, restores backups, reboots,
or edits configuration.

To add a signature:
1. Add the entry to the catalog.
2. Add a case to `selftest()`.
3. Run `classify_unit_failure.py --catalog configs/unit-remediation-catalog.yml --selftest`.
4. Commit. Semaphore picks up the change on its next run.

## Operating

```bash
cd /mnt/repos/homelab-config/deploy/ansible
# audit now (writes unit-health-latest.{json,md}; fails if anomalies > 0)
ansible-playbook -i inventory/pve-guests.yml playbooks/unit-health-audit.yml
# (re)deploy the hook; must run as root on CT 409 (reads /etc/semaphore/*)
ansible-playbook -i inventory/pve-guests.yml playbooks/unit-failure-hook.yml
# remove the hook from one host
ansible-playbook -i inventory/pve-guests.yml playbooks/unit-failure-hook.yml -l ct103-scanopy -e hook_state=absent
# manual remediation attempt
ansible-playbook -i inventory/pve-guests.yml playbooks/remediate-unit.yml -e target_host=ct200-netbox -e unit=netbox.service
```

`pve-guests.yml` is deliberately **not** in `ansible.cfg`'s default inventory.
It names `alpha` with different connection variables than
`inventory/generated.yml`, so always pass `-i` explicitly.

Things to look at:
- On a guest: `journalctl -t unit-failure-notify`
- The event log: `/srv/artifacts/hc/unit-events.jsonl`
- The audit report: `/srv/artifacts/hc/unit-health-latest.md`
- The toolchain report: `/srv/artifacts/hc/toolchain-latest.json`
- Rate-limit state: `ct409:/var/lib/unit-repair/state.json`
- Semaphore's red tasks are the NEEDS HUMAN queue.

To clear a rate limit early, delete that host+unit key from `state.json`.
Back up the file first.

## Toolchain currency

The `toolchain-update` template runs weekly:
1. Stages the newest collections allowed by `requirements.yml` (majors are
   pinned), plus `ansible-core` within 2.19.x and `ansible-lint`.
2. Applies them only if something changed, after taking snapshots in
   `/var/backups/toolchain-update/` (kept, never deleted).
3. Smoke-tests with syntax-check of every playbook and a `pct_remote` ping.
4. Rolls back automatically on failure and turns red.

Semaphore's own version is reported, not upgraded. A major collection bump is
a deliberate edit to `requirements.yml`.

## History (CHG-FLEET-UNIT-HEALTH-001, 2026-12-15)

Root causes found and fixed:

- **CT 409:** it was created unprivileged and later flipped privileged. About
  550k files kept uid 100000, which broke mariadb, so Semaphore crash-looped
  and postfix failed. Fixed by shifting ownership offline and returning the CT
  to unprivileged.
- **alpha:** NFS mounts from VM 101 (a guest on the same host) timed out at
  boot. CT 409's bind mounts then wrote to the empty local directories
  (split-brain). Fixed with automount, start order and a CT 409 pre-start
  hookscript. The stranded files were reconciled.
- **VM 101:** postfix failed. Fixed with `nsswitch` `files dns` and
  loopback-only postfix.
- **CT 200:** `ip6=dhcp` hung DHCPv6 and took IPv4 down with it.
- **CTs 100/104/106/203:** units that are meaningless in LXC (zfs-*,
  nvmf-autoconnect, openipmi) are masked, and only where they were failing.

Supersedes `wip/CHG-NFS-PERSIST-001`. Its `pve-guests` ordering was circular.
That branch was left untouched.
