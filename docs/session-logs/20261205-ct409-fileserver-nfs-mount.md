D120526 | CHG-CT409-NFS-SRV-001 | record fileserver /srv NFS bind into CT409 | JC | alpha+ct409

# CT409: fileserver /srv NFS mount for a single VS Code workspace

## Goal
Make the repos on the fileserver (192.168.4.60, `/srv` on NFS) visible on CT409
(`pve-ansible`, 192.168.4.52). One VS Code Remote-SSH workspace on CT409 can then
open the repos and also manage Docker on VM 109 (192.168.4.76). The repos stay where
they are; only mounts change. The laptop stops using the mapped drive to .60 and
connects over SSH to CT409.

## Design
- CT409 is unprivileged, and NFS from inside it failed before (`mount.nfs: not
  installed setuid`, artifacts/hc/2026-05-28-opnsense-readiness.md). So:
  - alpha mounts `192.168.4.60:/srv` at `/mnt/fileserver/srv` (fstab,
    `nfs4 rw,hard,noatime,_netdev,x-systemd.automount`)
  - CT409 gets that path as a bind mount point (`pct set 409 -mpN ...`) at
    `/mnt/fileserver/srv`
- Playbook: `deploy/ansible/playbooks/ct409-fileserver-nfs-mount.yml` (hosts: alpha).
  - It takes timestamped backups of `/etc/fstab` and `/etc/pve/lxc/409.conf`
    before changing either.
  - It is idempotent and never reboots CT409 itself.
- Same pattern as the earlier CT106 fix (docs/mcp-filesystem-swimlane.md): host
  mount plus a bind mount point. Inside the unprivileged CT, root maps to host uid
  100000, so a read-write mount still gives permission denied.
  - Proven fix: a POSIX ACL `u:100000:rwX` (plus a default ACL), not a chown.
    Chowning to 100000 broke ownership for everything else, which is what happened
    the first time.
  - For NFS the ACL goes on the fileserver, where the files physically live:
    `setfacl -R -m u:100000:rwX,d:u:100000:rwX /srv/<share>`.
  - The playbook can do this itself with `-e fileserver_acl_grant=true`, but only
    once Ansible can SSH to .60. It also runs a write test from inside CT409 and
    prints this command if the test fails.

## Run
```
cd /mnt/repos/homelab-config/deploy/ansible
ansible-playbook playbooks/ct409-fileserver-nfs-mount.yml          # or -e fileserver_export=/srv/<share>
```

## Validation (to fill in with real output)
alpha:
```
showmount -e 192.168.4.60
findmnt /mnt/fileserver/srv
grep ^mp /etc/pve/lxc/409.conf
```
CT409:
```
findmnt /mnt/fileserver/srv
ls -la /mnt/fileserver/srv | head
touch /mnt/fileserver/srv/.ct409-write-test && rm /mnt/fileserver/srv/.ct409-write-test && echo RW-OK
```
Second playbook run: expect `changed=0`.

## VS Code / laptop
- `~/.ssh/config`: `Host ct409` → `HostName 192.168.4.52`, `User root`.
- Remote-SSH to ct409. Add `/mnt/fileserver/srv/...` and `/mnt/repos` to the workspace.
- Docker on VM 109 in the same window: on CT409 run
  `docker context create vm109 --docker "host=ssh://root@192.168.4.76"` and
  `docker context use vm109`. The CT409 → VM109 key already works.
- Drop the old drive letter mapped to 192.168.4.60.

## Status
Playbook committed and syntax-checked, with the detection logic unit-tested offline.
Not yet run against alpha. The session that wrote it had no LAN access.
