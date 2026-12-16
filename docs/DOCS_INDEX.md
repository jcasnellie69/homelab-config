# Homelab Documentation Index

#-------------------------------------------------------------------------------
# DATE       | CHGID   | REASON
# 2025-12-10 | CR-0021 | Create documentation index for observability files.
# D120526 | CHG-CT409-NFS-SRV-001 | add CT409 fileserver NFS mount entry | JC | docs
# USER: JC  | TARGET: Homelab Documentation
#-------------------------------------------------------------------------------

Welcome to the homelab documentation index.

This directory contains architecture, observability, and policy documentation
for the Proxmox VE + LXC infrastructure.

---

## Documents

1. Observability Service Map
   Describes which observability services run on which nodes/containers.
   - File: observability-service-map.md

2. Telemetry Pipeline Architecture
   Describes the Netify / Netflow / Pi-hole telemetry path into Influx via CT105.
   - File: telemetry-pipeline.md

3. Observability Policy
   Defines governance for exporters, Telegraf placement, and pipeline integrity.
   - File: policy-observability.md

4. OPNsense Staged Deployment
   Defines the low-risk Proxmox VM stage, Semaphore playbooks, validation
   checkpoints, DHCP/DNS transition considerations, and rollback checks.
   - File: opnsense-staged-deployment.md

5. Proxmox API Token Bootstrap
   Defines the SSH bootstrap workflow for creating the Proxmox automation user,
   least-privilege role, API token, Semaphore key storage, validation, and
   rollback commands.
   - File: proxmox-api-token-bootstrap.md

6. OPNsense VLAN and Port Map
   Refactors the OPNsense rollout around the current MokerLink 1 MAC table,
   candidate VLAN model, Proxmox trunk intent, and cutover gates.
   - File: opnsense-vlan-port-map.md

7. Docker VM Health Check
   Documents the alpha/QEMU guest-agent workflow for auditing Docker VM 109,
   Scrypted plugin health, container state, disk usage, and evidence artifacts.
   - File: runbooks/docker-vm-health-check.md

8. CT409 Fileserver NFS Mount
   Mounts the fileserver /srv NFS export on alpha and binds it into CT409 so a
   single VS Code Remote-SSH workspace reaches the repos and Docker VM 109.
   - File: session-logs/20261205-ct409-fileserver-nfs-mount.md

---

## Purpose of docs/

The docs/ directory is the single source of truth for:

- Service placement
- Telemetry and logging pipelines
- Design and architecture decisions
- Evidence-friendly documentation to pair with HC artifacts
