#!/bin/sh
# D121526T0930 | CHG-FLEET-UNIT-HEALTH-001 | portable disk/inode usage probe (GNU + busybox) | JC | all nodes + guests
# Prints "<mount>\t<space%>\t<inode%>" for each writable, local, real filesystem,
# one line per device (bind mounts of the same device are listed once).
# Skips read-only images (HAOS erofs root), pseudo filesystems, NFS and FUSE.
awk '$4 ~ /(^|,)ro(,|$)/ {next}
     $3 ~ /^(tmpfs|devtmpfs|squashfs|erofs|overlay|efivarfs|proc|sysfs|cgroup|cgroup2|devpts|mqueue|nfs|nfs4|autofs|binfmt_misc|debugfs|tracefs|securityfs|pstore|bpf|configfs|hugetlbfs|ramfs|rpc_pipefs|fusectl|nsfs|iso9660)$/ {next}
     $3 ~ /^fuse/ {next}
     !seen[$1]++ {print $2}' /proc/mounts |
while read -r m; do
  p=$(df -P "$m" 2>/dev/null | awk 'NR==2 {sub("%", "", $5); print $5}')
  i=$(df -Pi "$m" 2>/dev/null | awk 'NR==2 {sub("%", "", $5); print $5}')
  [ -n "$p" ] && printf '%s\t%s\t%s\n' "$m" "$p" "${i:-0}"
done
