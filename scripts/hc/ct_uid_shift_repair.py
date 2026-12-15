#!/usr/bin/env python3
# D121526 | CHG-FLEET-UNIT-HEALTH-001 | repair LXC rootfs UID shift + return CT to unprivileged | JC | alpha (pve host)
"""Repair an LXC container whose rootfs ownership no longer matches its privilege mode.

Failure this fixes (CT 409, 2026-12): the container was created *unprivileged*
(rootfs shifted +100000) and later flipped to ``unprivileged: 0``. Running
privileged, the template's files show as raw uid 100000 ("nouser") while files
written after the flip carry real uids (0, 104, ...). Services that mix the two
(mariadb runtime dir, postfix spool) fail with EACCES.

Repair = return the CT to unprivileged and shift every file whose uid/gid is
below the idmap range (< 65536) up by the offset, so all files are inside
the 0->100000 map again.

Modes:
  --scan  ROOT        read-only: count/list what would change under ROOT (no pct calls)
  --vmid  N           full offline repair on the Proxmox host (stop, shift, flip, start)
  --vmid  N --dry-run full preflight + counts, no mutation

Safety:
  * refuses to run without a vzdump of the CT newer than --max-backup-age-hours
    whose log reports "Finished Backup"
  * never crosses filesystems (bind mounts / mp volumes are skipped)
  * preserves setuid/setgid bits and security.capability xattrs across lchown
  * logs every changed path (TSV) and writes a JSON summary
  * timestamped backup of the CT config before editing it
  * idempotent: an already-unprivileged CT with nothing below the range exits 0
"""
import argparse
import datetime as dt
import glob
import json
import os
import re
import stat
import struct
import subprocess
import sys
import time

RANGE = 65536
CAP_XATTR = "security.capability"
ACL_XATTRS = ("system.posix_acl_access", "system.posix_acl_default")


def ts():
    return dt.datetime.now().strftime("D%m%d%yT%H%M")


def log(msg):
    print(f"[{dt.datetime.now().isoformat(timespec='seconds')}] {msg}", flush=True)


def run(cmd, check=True):
    log("$ " + " ".join(cmd))
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.stdout.strip():
        log(res.stdout.strip())
    if res.returncode != 0:
        if res.stderr.strip():
            log("stderr: " + res.stderr.strip())
        if check:
            raise SystemExit(f"command failed ({res.returncode}): {' '.join(cmd)}")
    return res


def shift_acl(raw, offset):
    """Shift named user/group ids (< RANGE) inside a raw POSIX ACL xattr."""
    if len(raw) < 4 or (len(raw) - 4) % 8:
        return raw, False
    out = bytearray(raw[:4])
    changed = False
    for i in range(4, len(raw), 8):
        tag, perm, ident = struct.unpack_from("<HHI", raw, i)
        if tag in (0x02, 0x08) and ident < RANGE:  # ACL_USER, ACL_GROUP
            ident += offset
            changed = True
        out += struct.pack("<HHI", tag, perm, ident)
    return bytes(out), changed


def walk(root, offset, apply, changes_fh):
    """Walk ROOT without crossing filesystems. Return counters."""
    root_dev = os.lstat(root).st_dev
    c = {"scanned": 0, "shifted": 0, "already_mapped": 0, "out_of_map": 0,
         "acl_shifted": 0, "errors": 0}
    warn_samples = []
    stack = [root]
    while stack:
        d = stack.pop()
        try:
            entries = list(os.scandir(d))
        except OSError as e:
            c["errors"] += 1
            warn_samples.append(f"scandir {d}: {e}")
            continue
        paths = [d] if d == root else []
        for e in entries:
            paths.append(e.path)
        for p in paths:
            try:
                st = os.lstat(p)
            except OSError as e:
                c["errors"] += 1
                warn_samples.append(f"lstat {p}: {e}")
                continue
            if p != root and stat.S_ISDIR(st.st_mode):
                if st.st_dev == root_dev:
                    stack.append(p)
                else:
                    continue  # other filesystem (bind mount / mp volume): skip entirely
            if st.st_dev != root_dev:
                continue
            c["scanned"] += 1
            uid, gid = st.st_uid, st.st_gid
            nuid = uid + offset if uid < RANGE else uid
            ngid = gid + offset if gid < RANGE else gid
            if (nuid, ngid) == (uid, gid):
                if offset <= uid < offset + RANGE and offset <= gid < offset + RANGE:
                    c["already_mapped"] += 1
                else:
                    c["out_of_map"] += 1
                    if len(warn_samples) < 200:
                        warn_samples.append(f"out-of-map owner {uid}:{gid} {p}")
                continue
            is_link = stat.S_ISLNK(st.st_mode)
            acls = {}
            if not is_link:
                for a in ACL_XATTRS:
                    try:
                        acls[a] = os.getxattr(p, a, follow_symlinks=False)
                    except OSError:
                        pass
            if acls:
                c["acl_shifted"] = c.get("acl_shifted", 0) + 1
            c["shifted"] += 1
            changes_fh.write(f"{p}\t{uid}:{gid}\t{nuid}:{ngid}\t{oct(st.st_mode)}\n")
            if not apply:
                continue
            try:
                cap = None
                if not is_link:
                    try:
                        cap = os.getxattr(p, CAP_XATTR, follow_symlinks=False)
                    except OSError:
                        cap = None
                os.lchown(p, nuid, ngid)
                if not is_link:
                    # chown clears setuid/setgid; restore the exact mode
                    os.chmod(p, stat.S_IMODE(st.st_mode))
                    if cap is not None:
                        os.setxattr(p, CAP_XATTR, cap, follow_symlinks=False)
                    for a, raw in acls.items():
                        nraw, changed = shift_acl(raw, offset)
                        if changed:
                            os.setxattr(p, a, nraw, follow_symlinks=False)
            except OSError as e:
                c["errors"] += 1
                warn_samples.append(f"chown {p}: {e}")
    return c, warn_samples


def conf_main_section(text):
    """Split a PVE CT config into (main, rest) at the first [section]."""
    m = re.search(r"^\[", text, flags=re.M)
    return (text, "") if not m else (text[:m.start()], text[m.start():])


def latest_backup(vmid, dump_dir, max_age_h):
    logs = sorted(glob.glob(f"{dump_dir}/vzdump-lxc-{vmid}-*.log"), key=os.path.getmtime)
    for lg in reversed(logs):
        age_h = (time.time() - os.path.getmtime(lg)) / 3600
        if age_h > max_age_h:
            break
        body = open(lg, errors="replace").read()
        if "Finished Backup of VM" not in body:
            continue
        base = lg[:-4]
        arch = [a for a in glob.glob(base + ".tar*") if os.path.getsize(a) > 0]
        if arch:
            return arch[0], round(age_h, 2)
    return None, None


def pct_status(vmid):
    out = run(["pct", "status", str(vmid)]).stdout
    return out.split(":", 1)[1].strip() if ":" in out else out.strip()


def main():
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--scan", metavar="ROOT")
    g.add_argument("--vmid", type=int)
    ap.add_argument("--offset", type=int, default=100000)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--max-backup-age-hours", type=float, default=24)
    ap.add_argument("--dump-dir", default="/var/lib/vz/dump")
    ap.add_argument("--log-dir", default="/var/log/chg-fleet-unit-health")
    ap.add_argument("--verify-units", default="mariadb.service,semaphore.service,postfix@-.service")
    a = ap.parse_args()

    os.makedirs(a.log_dir, exist_ok=True)
    stamp = ts()
    tag = f"scan" if a.scan else f"ct{a.vmid}"
    changes_path = f"{a.log_dir}/uid-shift-{tag}-{stamp}.changes.tsv"
    summary_path = f"{a.log_dir}/uid-shift-{tag}-{stamp}.summary.json"
    summary = {"change_id": "CHG-FLEET-UNIT-HEALTH-001", "started": stamp, "mode": None,
               "offset": a.offset, "changes_file": changes_path}

    if a.scan:
        summary["mode"] = "scan"
        with open(changes_path, "w") as fh:
            c, w = walk(a.scan, a.offset, False, fh)
        summary.update(counters=c, warnings=w[:50])
        json.dump(summary, open(summary_path, "w"), indent=2)
        print(json.dumps(summary, indent=2))
        return 0

    vmid = a.vmid
    conf_path = f"/etc/pve/lxc/{vmid}.conf"
    text = open(conf_path).read()
    main_sec, rest = conf_main_section(text)
    unpriv = re.search(r"^unprivileged:\s*(\d)", main_sec, flags=re.M)
    unpriv = unpriv.group(1) if unpriv else "0"
    summary.update(mode="dry-run" if a.dry_run else "apply", vmid=vmid, unprivileged_before=unpriv)

    backup, age = latest_backup(vmid, a.dump_dir, a.max_backup_age_hours)
    summary.update(backup=backup, backup_age_h=age)
    if not backup:
        raise SystemExit(f"REFUSING: no finished vzdump of CT {vmid} newer than {a.max_backup_age_hours}h in {a.dump_dir}")
    log(f"backup OK: {backup} ({age}h old)")

    was_running = pct_status(vmid) == "running"
    summary["was_running"] = was_running
    if a.dry_run:
        log("dry-run: not stopping CT; scanning live rootfs via /proc/<init>/root")
        if not was_running:
            raise SystemExit("dry-run needs the CT running (or use --scan on a mounted rootfs)")
        pid = run(["lxc-info", "-n", str(vmid), "-p", "-H"]).stdout.strip()
        with open(changes_path, "w") as fh:
            c, w = walk(f"/proc/{pid}/root/", a.offset, False, fh)
        summary.update(counters=c, warnings=w[:50])
        json.dump(summary, open(summary_path, "w"), indent=2)
        print(json.dumps(summary, indent=2))
        return 0

    # ---- apply ----
    if was_running:
        run(["pct", "shutdown", str(vmid), "--timeout", "120", "--forceStop", "1"])
    if pct_status(vmid) != "stopped":
        raise SystemExit("CT did not stop")
    run(["pct", "mount", str(vmid)])
    rootfs = f"/var/lib/lxc/{vmid}/rootfs"
    try:
        with open(changes_path, "w") as fh:
            c, w = walk(rootfs, a.offset, True, fh)
        summary.update(counters=c, warnings=w[:50])
        log(f"walk done: {c}")
    finally:
        run(["pct", "unmount", str(vmid)], check=False)

    if c["errors"]:
        log(f"WARNING: {c['errors']} errors during shift (see summary); CT config left unchanged, CT left stopped")
        summary["result"] = "shift-errors"
        json.dump(summary, open(summary_path, "w"), indent=2)
        return 2

    if unpriv != "1":
        bdir = f"{a.log_dir}/config-backups"
        os.makedirs(bdir, exist_ok=True)
        bpath = f"{bdir}/{vmid}.conf.{stamp}"
        open(bpath, "w").write(text)
        log(f"config backup: {bpath}")
        new_main = re.sub(r"^unprivileged:.*\n?", "", main_sec, flags=re.M)
        new_main = new_main.rstrip("\n") + "\nunprivileged: 1\n"
        # mount=nfs is not allowed for unprivileged CTs; fileserver data arrives via host bind mounts
        new_main = re.sub(r"^features:\s*(.*)$",
                          lambda m: "features: " + ",".join(
                              f for f in m.group(1).split(",") if not f.startswith("mount=")) ,
                          new_main, flags=re.M)
        new_main = re.sub(r"^features:\s*$\n?", "", new_main, flags=re.M)
        open(conf_path, "w").write(new_main + ("\n" + rest if rest else ""))
        summary["config_backup"] = bpath
        log("config updated: unprivileged: 1, mount= feature removed")

    run(["pct", "start", str(vmid)])
    deadline = time.time() + 180
    results = {}
    while time.time() < deadline:
        time.sleep(10)
        results = {}
        for u in a.verify_units.split(","):
            r = run(["pct", "exec", str(vmid), "--", "systemctl", "is-active", u], check=False)
            results[u] = r.stdout.strip() or r.stderr.strip()
        if all(v == "active" for v in results.values()):
            break
    summary["verify_units"] = results
    # inside an unprivileged CT unmapped owners surface as the overflow id 65534 (nobody)
    r = run(["pct", "exec", str(vmid), "--", "sh", "-c",
             "find / -xdev \\( -nouser -o -nogroup \\) 2>/dev/null | wc -l"], check=False)
    summary["nouser_after"] = r.stdout.strip()
    r = run(["pct", "exec", str(vmid), "--", "sh", "-c",
             "find / -xdev \\( -uid 65534 -o -gid 65534 \\) 2>/dev/null | wc -l"], check=False)
    summary["overflow_owner_after"] = r.stdout.strip()
    summary["result"] = "ok" if all(v == "active" for v in results.values()) and summary["nouser_after"] == "0" else "needs-attention"
    summary["finished"] = ts()
    json.dump(summary, open(summary_path, "w"), indent=2)
    log(f"RESULT {summary['result']} -> {summary_path}")
    return 0 if summary["result"] == "ok" else 3


if __name__ == "__main__":
    sys.exit(main())
