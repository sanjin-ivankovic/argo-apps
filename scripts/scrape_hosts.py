#!/usr/bin/env python3
"""Write the LXC scrape targets from the proxmox-infra host inventory.

Every LXC with the `docker` tag runs the monitoring agent. The hosts come from
ansible/inventory/hosts.snapshot.json in the sibling proxmox-infra checkout,
which `make -C ansible semaphore-files` renders there. Only the staticConfigs
of the lxc-node, lxc-cadvisor and lxc-alloy ScrapeConfigs are rewritten; the
rest of scrapeconfig-hosts.yaml stays as it is.

Usage: make scrape-hosts          rewrite the file
       make scrape-hosts CHECK=1  report a difference, change nothing
"""

from __future__ import annotations

import argparse
import difflib
import ipaddress
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TARGET = ROOT / "apps/infra/kube-prometheus-stack/base/scrapeconfig-hosts.yaml"
SNAPSHOT = ROOT.parent / "proxmox-infra/ansible/inventory/hosts.snapshot.json"
JOBS = {"lxc-node": 9100, "lxc-cadvisor": 9338, "lxc-alloy": 12345}
# UniFi firewall zone per subnet; the targets are listed in this order.
ZONES = {
    "servers": ipaddress.ip_network("10.140.0.0/24"),
    "core": ipaddress.ip_network("10.110.0.0/24"),
}


def monitored_hosts(snapshot: dict) -> list[tuple[str, str, str]]:
    """(zone, hostname, ip) of every docker LXC, by zone and address."""
    found = []
    for host in snapshot["../../terraform/lxc"]:
        if "docker" not in host["tags"]:
            continue
        ip = ipaddress.ip_address(host["ip"])
        zone = next((z for z, net in ZONES.items() if ip in net), None)
        if zone is None:
            sys.exit(f"scrape-hosts: {host['hostname']} ({ip}) is in no known zone; add its subnet to ZONES")
        found.append((list(ZONES).index(zone), ip, zone, host["hostname"]))
    if not found:
        sys.exit("scrape-hosts: the snapshot lists no docker host")
    return [(zone, name, str(ip)) for _, ip, zone, name in sorted(found)]


def render(text: str, hosts: list[tuple[str, str, str]]) -> str:
    for job, port in JOBS.items():
        entries = "".join(
            f'    - labels: {{zone: {zone}, instance: {name}}}\n      targets: ["{ip}:{port}"]\n'
            for zone, name, ip in hosts
        )
        # The job's staticConfigs run to the next document or the end of file.
        block = re.compile(
            rf"(^  jobName: {job}\n(?:(?!---$).*\n)*?  staticConfigs:\n)(?:(?!---$).*\n)*", re.MULTILINE
        )
        text, count = block.subn(lambda m, e=entries: m.group(1) + e, text)
        if count != 1:
            sys.exit(f"scrape-hosts: expected one {job} ScrapeConfig in {TARGET.name}, found {count}")
    return text


def main() -> int:
    parser = argparse.ArgumentParser(description="Write the LXC scrape targets from proxmox-infra")
    parser.add_argument("--check", action="store_true", help="report a difference, change nothing")
    args = parser.parse_args()
    if not SNAPSHOT.is_file():
        sys.exit(f"scrape-hosts: {SNAPSHOT} not found; clone proxmox-infra next to this repo")

    hosts = monitored_hosts(json.loads(SNAPSHOT.read_text()))
    old = TARGET.read_text()
    new = render(old, hosts)
    if new == old:
        print(f"scrape-hosts: {len(hosts)} hosts, up to date")
        return 0
    name = str(TARGET.relative_to(ROOT))
    sys.stdout.writelines(
        difflib.unified_diff(old.splitlines(True), new.splitlines(True), name, f"{name} (inventory)", n=0)
    )
    if args.check:
        print("scrape-hosts: out of date, run: make scrape-hosts", file=sys.stderr)
        return 1
    TARGET.write_text(new)
    print(f"scrape-hosts: wrote {len(hosts)} hosts")
    return 0


if __name__ == "__main__":
    sys.exit(main())
