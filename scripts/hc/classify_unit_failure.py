#!/usr/bin/env python3
# D121526 | CHG-FLEET-UNIT-HEALTH-001 | classify a failed systemd unit against the allowlisted catalog | JC | ct409 semaphore
"""Classify a failed unit against configs/unit-remediation-catalog.yml.

stdin : JSON {"unit": str, "result": str, "journal": str, "nouser": bool}
argv  : --catalog PATH
stdout: JSON {"id", "action", "why", "dependencies"}; id "unmatched"/action "report" when nothing matches.
Pure function, no side effects -- unit-testable with --selftest.
"""
import argparse
import json
import re
import sys

import yaml

UNMATCHED = {"id": "unmatched", "action": "report", "why": "no allowlisted signature matched", "dependencies": []}


def classify(cat, unit, result, journal, nouser):
    deps = cat.get("dependencies", {}).get(unit, [])
    for sig in cat.get("signatures", []):
        m = sig.get("match", {})
        if "result" in m and result != m["result"]:
            continue
        if "result_in" in m and result not in m["result_in"]:
            continue
        if "unit_regex" in m and not re.search(m["unit_regex"], unit):
            continue
        if m.get("unit_in_restartable") and unit not in cat.get("restartable_units", []):
            continue
        if "journal_regex" in m and not re.search(m["journal_regex"], journal, flags=re.I):
            continue
        if m.get("requires_nouser") and not nouser:
            continue
        if m.get("requires_dependency") and not deps:
            continue
        return {"id": sig["id"], "action": sig["action"], "why": sig.get("why", ""), "dependencies": deps}
    return dict(UNMATCHED)


def selftest(cat):
    cases = [
        (("mariadb.service", "exit-code", "/bin/sh: cannot create /run/mysqld/x: Permission denied", True), "uid-shift"),
        (("mariadb.service", "exit-code", "/bin/sh: cannot create /run/mysqld/x: Permission denied", False), "permission-denied-runtime-dir"),
        (("semaphore.service", "exit-code", "dial tcp 127.0.0.1:3306: connect: connection refused", False), "dependency-down"),
        (("nginx.service", "start-limit-hit", "", False), "start-limit-hit"),
        (("foo.service", "exit-code", "foo.service: Start request repeated too quickly.", False), "start-limit-hit"),
        (("mnt-fileserver-artifacts.mount", "timeout", "Mounting timed out. Terminating.", False), "nfs-mount-timeout"),
        (("nginx.service", "exit-code", "bind() failed", False), "transient-exit"),
        (("apt-daily.service", "exit-code", "E: something", False), "unmatched"),
    ]
    bad = 0
    for args, want in cases:
        got = classify(cat, *args)["id"]
        ok = got == want
        bad += not ok
        print(f"{'ok ' if ok else 'BAD'} {args[0]:32} -> {got} (want {want})")
    return bad


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--catalog", required=True)
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()
    cat = yaml.safe_load(open(a.catalog))
    if a.selftest:
        return 1 if selftest(cat) else 0
    inp = json.load(sys.stdin)
    out = classify(cat, inp.get("unit", ""), inp.get("result", ""), inp.get("journal", ""), bool(inp.get("nouser")))
    json.dump(out, sys.stdout)
    return 0


if __name__ == "__main__":
    sys.exit(main())
