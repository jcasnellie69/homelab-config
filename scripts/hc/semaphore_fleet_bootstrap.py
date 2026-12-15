#!/usr/bin/env python3
# D121526 | CHG-FLEET-UNIT-HEALTH-001 | idempotent Semaphore setup for the fleet remediation pipeline | JC | ct409 semaphore
"""Create (or find) everything the event-driven repair pipeline needs in Semaphore.

Run as root on CT 409. Idempotent: every object is looked up by name first.
Secrets never go to stdout or git; they live in root-only files:
  /etc/semaphore/fleet-bootstrap.json  bot + notifier logins (0600)
  /etc/semaphore/fleet-notify.token    API token of the scoped notifier user (0600)
  /etc/semaphore/keys/fleet-remediation{,.pub}  SSH key Semaphore uses (0600, owner semaphore)
  /etc/semaphore/fleet-ids.json        project/template ids (0644, no secrets)

Users: fleet-bot (admin, bootstrap only, token never distributed);
       unit-notify (non-admin, task_runner on the fleet project only) -- its
       token is what guests hold, so a guest can only start templates there.
"""
import argparse
import http.cookiejar
import json
import os
import secrets
import subprocess
import sys
import urllib.error
import urllib.request

CONF = "/etc/semaphore/config.json"
CREDS = "/etc/semaphore/fleet-bootstrap.json"
TOKEN = "/etc/semaphore/fleet-notify.token"
IDS = "/etc/semaphore/fleet-ids.json"
KEY = "/etc/semaphore/keys/fleet-remediation"


def write_secret(path, data, owner=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write(data)
    if owner:
        subprocess.run(["chown", owner, tmp], check=True)
    os.replace(tmp, path)


class Api:
    def __init__(self, base):
        self.base = base
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))

    def call(self, method, path, body=None, ok=(200, 201, 204)):
        req = urllib.request.Request(self.base + path, method=method,
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Content-Type": "application/json", "Accept": "application/json"})
        try:
            with self.opener.open(req, timeout=20) as r:
                raw = r.read()
                return json.loads(raw) if raw else None
        except urllib.error.HTTPError as e:
            if e.code in ok:
                return None
            raise SystemExit(f"{method} {path} -> HTTP {e.code}: {e.read()[:300]!r}")

    def login(self, user, pw):
        self.call("POST", "/api/auth/login", {"auth": user, "password": pw})


def ensure_cli_user(login, name, pw, admin):
    users = subprocess.run(["semaphore", "user", "list", "--config", CONF], capture_output=True, text=True).stdout.split()
    if login in users:
        return False
    cmd = ["semaphore", "user", "add", "--login", login, "--name", name,
           "--email", f"{login}@pve-ansible.local", "--password", pw, "--config", CONF]
    if admin:
        cmd.insert(3, "--admin")
    subprocess.run(cmd, check=True, capture_output=True)
    return True


def find(items, name, key="name"):
    return next((i for i in items or [] if i.get(key) == name), None)


def ensure(api, path, name, body):
    """Find by name, else create; re-read after create (some v2.9 POSTs return 204)."""
    got = find(api.call("GET", path), name)
    if got:
        return got, False
    created = api.call("POST", path, body)
    got = created if created and "id" in created else find(api.call("GET", path), name)
    if not got:
        raise SystemExit(f"could not create {name} at {path}")
    return got, True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:3000")
    ap.add_argument("--project", default="fleet-remediation")
    ap.add_argument("--git-url", default="file:///mnt/repos/homelab-config")
    ap.add_argument("--git-branch", default="wip/CHG-FLEET-UNIT-HEALTH-001")
    a = ap.parse_args()
    report = {}

    # ---- credentials + users ----
    if os.path.exists(CREDS):
        creds = json.load(open(CREDS))
    else:
        creds = {"bot_login": "fleet-bot", "bot_password": secrets.token_urlsafe(24),
                 "notify_login": "unit-notify", "notify_password": secrets.token_urlsafe(24)}
        write_secret(CREDS, json.dumps(creds, indent=2))
    report["fleet-bot created"] = ensure_cli_user(creds["bot_login"], "Fleet Remediation Bot", creds["bot_password"], True)
    report["unit-notify created"] = ensure_cli_user(creds["notify_login"], "Unit Failure Notifier", creds["notify_password"], False)

    # ---- SSH key for Semaphore -> alpha / guests ----
    if not os.path.exists(KEY):
        os.makedirs(os.path.dirname(KEY), exist_ok=True)
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C",
                        "semaphore-fleet-remediation CHG-FLEET-UNIT-HEALTH-001", "-f", KEY], check=True)
        subprocess.run(["chown", "semaphore:semaphore", KEY, KEY + ".pub"], check=True)
        os.chmod(KEY, 0o600)
        report["ssh key"] = "generated"

    bot = Api(a.url)
    bot.login(creds["bot_login"], creds["bot_password"])

    # ---- notifier token ----
    if not os.path.exists(TOKEN):
        n = Api(a.url)
        n.login(creds["notify_login"], creds["notify_password"])
        tok = n.call("POST", "/api/user/tokens")
        write_secret(TOKEN, tok["id"])
        report["notify token"] = "created"

    # ---- project ----
    proj, made = ensure(bot, "/api/projects", a.project, {"name": a.project, "alert": False})
    if made:
        report["project"] = "created"
    pid = proj["id"]
    P = f"/api/project/{pid}"

    users = bot.call("GET", "/api/users")
    notify_uid = find(users, creds["notify_login"], "username")["id"]
    if not find(bot.call("GET", f"{P}/users"), creds["notify_login"], "username"):
        bot.call("POST", f"{P}/users", {"user_id": notify_uid, "role": "task_runner"})
        report["notify user"] = "added as task_runner"

    # ---- keys ----
    none_key, _ = ensure(bot, f"{P}/keys", "none", {"name": "none", "type": "none", "project_id": pid})
    ssh_key, _ = ensure(bot, f"{P}/keys", "fleet-remediation-ssh", {
        "name": "fleet-remediation-ssh", "type": "ssh", "project_id": pid,
        "ssh": {"login": "root", "private_key": open(KEY).read()}})

    # ---- repository (git clone of the committed branch: never the working tree) ----
    repo = find(bot.call("GET", f"{P}/repositories"), "homelab-config")
    body = {"name": "homelab-config", "project_id": pid, "git_url": a.git_url,
            "git_branch": a.git_branch, "ssh_key_id": none_key["id"]}
    if not repo:
        repo, _ = ensure(bot, f"{P}/repositories", "homelab-config", body)
    elif repo.get("git_branch") != a.git_branch or repo.get("git_url") != a.git_url:
        bot.call("PUT", f"{P}/repositories/{repo['id']}", dict(body, id=repo["id"]))
        report["repository"] = f"repointed to {a.git_branch}"

    # ---- inventory ----
    inv, _ = ensure(bot, f"{P}/inventory", "pve-guests", {
        "name": "pve-guests", "project_id": pid, "type": "file",
        "inventory": "deploy/ansible/inventory/pve-guests.yml", "ssh_key_id": ssh_key["id"]})

    # ---- environment ----
    env_vars = {"ANSIBLE_CONFIG": "deploy/ansible/ansible.cfg", "ANSIBLE_HOST_KEY_CHECKING": "False",
                "ANSIBLE_LOCAL_TEMP": "/tmp/ansible-local-semaphore", "ANSIBLE_REMOTE_TEMP": "$HOME/.ansible/tmp", "ANSIBLE_LOG_PATH": "/tmp/ansible-semaphore.log",
                "HOME": "/var/lib/semaphore-fleet"}
    env, _ = ensure(bot, f"{P}/environment", "fleet-defaults", {
        "name": "fleet-defaults", "project_id": pid, "json": "{}", "env": json.dumps(env_vars)})

    # ---- templates + schedules ----
    templates = {
        "remediate-unit": ("deploy/ansible/playbooks/remediate-unit.yml", None,
                           "Event-driven: started by unit-failure-notify (OnFailure=) on any guest"),
        "unit-health-audit": ("deploy/ansible/playbooks/unit-health-audit.yml", "17 * * * *",
                              "Hourly read-only fleet audit -> /srv/artifacts/hc/unit-health-latest.json"),
        "toolchain-update": ("deploy/ansible/playbooks/toolchain-update.yml", "30 4 * * 0",
                             "Weekly toolchain currency: collections/pip upgrade, smoke test, auto-rollback"),
        "fleet-unit-health": ("deploy/ansible/playbooks/fleet-unit-health.yml", None,
                              "Manual: converge known fleet unit anomalies"),
    }
    ids = {}
    for name, (playbook, cron, desc) in templates.items():
        t, made = ensure(bot, f"{P}/templates", name, {
            "project_id": pid, "name": name, "playbook": playbook, "description": desc, "app": "",
            "inventory_id": inv["id"], "repository_id": repo["id"], "environment_id": env["id"],
            "allow_override_args_in_task": False, "type": ""})
        if made:
            report[f"template {name}"] = "created"
        ids[name] = t["id"]
        if cron:
            sched = bot.call("GET", f"{P}/templates/{t['id']}/schedules") or []
            if not sched:
                bot.call("POST", f"{P}/schedules", {"project_id": pid, "template_id": t["id"],
                                                    "cron_format": cron, "name": f"{name} schedule", "active": True})
                report[f"schedule {name}"] = cron

    out = {"project_id": pid, "templates": ids, "inventory_id": inv["id"], "repository_id": repo["id"],
           "environment_id": env["id"], "ssh_pubkey": open(KEY + ".pub").read().strip()}
    tmp = IDS + ".tmp"
    with open(tmp, "w") as fh:
        json.dump(out, fh, indent=2)
    os.chmod(tmp, 0o644)
    os.replace(tmp, IDS)
    report["ids"] = IDS
    print(json.dumps({"report": report, "project_id": pid, "templates": ids}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
