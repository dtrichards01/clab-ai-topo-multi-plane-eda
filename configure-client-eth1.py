#!/usr/bin/env python3
"""
Configure eth1 on clab linux clients for edge GPU / edge link connectivity.

Supports Backend addressAllocation modes:
  - EDAManagedIPv6 (prefixLength 64 → SLAAC by default, 96 → static)
  - GlobalIPv6Pool / PerTenantIPv6Pool (static from RoutedInterface or leaf)

Examples:
  python3 configure-client-eth1.py --fetch-only
  python3 configure-client-eth1.py --apply
  python3 configure-client-eth1.py --apply --mode static
  python3 configure-client-eth1.py --apply --mode slaac --clients ai-client1a-leaf1
  python3 configure-client-eth1.py --fetch-only --source eda
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import re
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from typing import Literal, Optional

SSH_OPTS = ["-o", "ConnectTimeout=20", "-o", "BatchMode=yes"]
CMD_TIMEOUT = 60
LEAF_CMD_TIMEOUT = 25
SLAAC_WAIT_SEC = 12
NAMESPACE = "clab-ai-topo-multi-plane"
DEFAULT_KUBECTL_CONTEXT = "auto"

AddrMode = Literal["static", "slaac"]
SourceMode = Literal["auto", "eda", "leaves"]

CLIENT_EDGE_MAP: list[tuple[str, str, str]] = [
    ("ai-client1a-leaf1", "leaf-1-plane-1", "ethernet-1/33/1"),
    ("ai-client1b-leaf1", "leaf-1-plane-1", "ethernet-1/36/2"),
    ("ai-client2a-leaf2", "leaf-2-plane-1", "ethernet-1/33/1"),
    ("ai-client2b-leaf2", "leaf-2-plane-1", "ethernet-1/36/2"),
    ("ai-client3a-leaf5", "leaf-5-plane-1", "ethernet-1/33/1"),
    ("ai-client3b-leaf5", "leaf-5-plane-1", "ethernet-1/36/2"),
    ("ai-client4a-leaf6", "leaf-6-plane-1", "ethernet-1/33/1"),
    ("ai-client4b-leaf6", "leaf-6-plane-1", "ethernet-1/36/2"),
    ("ai-client5a-leaf8", "leaf-8-plane-1", "ethernet-1/33/1"),
    ("ai-client5b-leaf8", "leaf-8-plane-1", "ethernet-1/36/2"),
    ("ai-client6a-leaf9", "leaf-9-plane-1", "ethernet-1/33/1"),
    ("ai-client6b-leaf9", "leaf-9-plane-1", "ethernet-1/33/2"),
    ("ai-client7a-leaf10", "leaf-10-plane-1", "ethernet-1/34/1"),
    ("ai-client7b-leaf10", "leaf-10-plane-1", "ethernet-1/34/2"),
    ("ai-client8a-leaf13", "leaf-13-plane-1", "ethernet-1/35/1"),
    ("ai-client8b-leaf13", "leaf-13-plane-1", "ethernet-1/35/2"),
    ("ai-client9a-leaf14", "leaf-14-plane-1", "ethernet-1/36/1"),
    ("ai-client9b-leaf14", "leaf-14-plane-1", "ethernet-1/36/2"),
    ("ai-client10-leaf3", "leaf-3-plane-1", "ethernet-1/33/1"),
    ("ai-client11-leaf4", "leaf-4-plane-1", "ethernet-1/33/1"),
    ("ai-client12-leaf7", "leaf-7-plane-1", "ethernet-1/36/2"),
    ("ai-client13-leaf11", "leaf-11-plane-1", "ethernet-1/33/1"),
    ("ai-client14-leaf12", "leaf-12-plane-1", "ethernet-1/36/2"),
    ("ai-client15-leaf15", "leaf-15-plane-1", "ethernet-1/33/1"),
    ("ai-client16-leaf16", "leaf-16-plane-1", "ethernet-1/36/2"),
]

V6_IN_TEXT_RE = re.compile(r"([0-9a-fA-F:]+/\d+)")


@dataclass
class ClientNet:
    client: str
    leaf: str
    leaf_if: str
    gateway: str
    client_addr: str
    prefix_len: int
    source: str
    addr_mode: AddrMode


@dataclass
class AllocationProfile:
    alloc_type: str
    prefix_length: int
    pool_name: Optional[str]
    client_mode: AddrMode
    gateway_source: SourceMode


def run_cmd(
    cmd: list[str],
    ssh_host: Optional[str] = None,
    timeout: int = CMD_TIMEOUT,
) -> subprocess.CompletedProcess[str]:
    if ssh_host:
        remote = subprocess.list2cmdline(cmd)
        return subprocess.run(
            ["ssh", *SSH_OPTS, ssh_host, remote],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def kubectl_context_names() -> list[str]:
    proc = subprocess.run(
        ["kubectl", "config", "get-contexts", "-o", "name"],
        capture_output=True,
        text=True,
        timeout=15,
    )
    if proc.returncode != 0:
        return []
    return [line.strip() for line in proc.stdout.splitlines() if line.strip()]


def resolve_kubectl_context(explicit: str) -> Optional[str]:
    if explicit in ("none", "-", ""):
        return None
    contexts = kubectl_context_names()
    if not contexts:
        return None
    if explicit and explicit != "auto":
        if explicit in contexts:
            return explicit
        print(f"Warning: context '{explicit}' not found; auto-detecting", file=sys.stderr)
    proc = subprocess.run(
        ["kubectl", "config", "current-context"],
        capture_output=True,
        text=True,
        timeout=15,
    )
    current = proc.stdout.strip() if proc.returncode == 0 else ""
    if current and current in contexts:
        return current
    for name in contexts:
        if "kind" in name.lower() and "eda" in name.lower():
            return name
    for name in contexts:
        if "eda" in name.lower():
            return name
    return contexts[0]


def kubectl_cmd(context: Optional[str], *args: str) -> list[str]:
    cmd = ["kubectl", "--request-timeout=30s"]
    if context:
        cmd.extend(["--context", context])
    cmd.extend(args)
    return cmd


def kubectl_json(resource: str, ssh_host: Optional[str], context: Optional[str]) -> dict:
    cmd = kubectl_cmd(context, "-n", NAMESPACE, "get", resource, "-o", "json")
    try:
        proc = run_cmd(cmd, ssh_host)
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"kubectl get {resource} timed out") from exc
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or proc.stdout.strip())
    return json.loads(proc.stdout)


def interface_cr_name(leaf: str, slash_if: str) -> str:
    normalized = slash_if.replace("/", "-")
    if not normalized.startswith("ethernet-"):
        normalized = f"ethernet-{normalized}"
    return f"{leaf}-{normalized}"


def is_global_ipv6_prefix(ip_prefix: str) -> bool:
    try:
        iface = ipaddress.ip_interface(ip_prefix)
        return iface.version == 6 and not iface.is_loopback and not iface.is_link_local
    except ValueError:
        return False


def client_ipv6_from_gateway(gateway_with_prefix: str, offset: int = 1) -> tuple[str, int]:
    iface = ipaddress.ip_interface(gateway_with_prefix)
    client_ip = ipaddress.ip_address(int(iface.ip) + offset)
    return f"{client_ip}/{iface.network.prefixlen}", iface.network.prefixlen


def gateway_from_leaf_sr(
    leaf: str,
    slash_if: str,
    ssh_host: Optional[str],
    verbose: bool = False,
) -> Optional[str]:
    cmd = [
        "docker", "exec", leaf, "sr_cli", "-c",
        f"info from running interface {slash_if}",
    ]
    try:
        proc = run_cmd(cmd, ssh_host, timeout=LEAF_CMD_TIMEOUT)
    except subprocess.TimeoutExpired:
        if verbose:
            print(f"  timeout: {leaf} {slash_if}", file=sys.stderr)
        return None
    for match in V6_IN_TEXT_RE.finditer(proc.stdout + proc.stderr):
        candidate = match.group(1)
        if is_global_ipv6_prefix(candidate):
            return candidate
    if verbose:
        print(f"  no global v6 on {leaf} {slash_if} (exit={proc.returncode})", file=sys.stderr)
    return None


def fetch_leaf_gateways_parallel(
    pairs: list[tuple[str, str]],
    ssh_host: Optional[str],
    verbose: bool = False,
) -> dict[tuple[str, str], Optional[str]]:
    unique = list(dict.fromkeys(pairs))
    cache: dict[tuple[str, str], Optional[str]] = {}

    def fetch_one(leaf: str, slash_if: str) -> tuple[tuple[str, str], Optional[str]]:
        return (leaf, slash_if), gateway_from_leaf_sr(leaf, slash_if, ssh_host, verbose)

    workers = min(12, max(1, len(unique)))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(fetch_one, leaf, if_) for leaf, if_ in unique]
        for future in as_completed(futures):
            key, gateway = future.result()
            cache[key] = gateway
    return cache


def gateways_from_routed_interfaces(
    ssh_host: Optional[str], context: Optional[str]
) -> dict[str, str]:
    if not context:
        return {}
    try:
        data = kubectl_json("routedinterfaces", ssh_host, context)
    except RuntimeError:
        return {}

    by_interface: dict[str, str] = {}
    for item in data.get("items", []):
        spec = item.get("spec", {})
        intf = spec.get("interface")
        if not intf:
            continue
        for entry in spec.get("ipv6Addresses", []) or []:
            prefix = entry.get("ipPrefix")
            if prefix and is_global_ipv6_prefix(prefix):
                by_interface[intf] = prefix
                break
        if intf not in by_interface:
            for entry in spec.get("ipv4Addresses", []) or []:
                prefix = entry.get("ipPrefix")
                if prefix:
                    by_interface[intf] = prefix
                    break
    return by_interface


def fetch_eda_pools(ssh_host: Optional[str], context: Optional[str]) -> dict[str, list[str]]:
    pools: dict[str, list[str]] = {}
    if not context:
        return pools
    try:
        data = kubectl_json("ipallocationpools", ssh_host, context)
    except RuntimeError as exc:
        print(f"Warning: IPAllocationPools: {exc}", file=sys.stderr)
        return pools
    for item in data.get("items", []):
        name = item.get("metadata", {}).get("name", "")
        segments = [
            s.get("subnet", "")
            for s in (item.get("spec", {}).get("segments") or [])
            if s.get("subnet")
        ]
        if name and segments:
            pools[name] = segments
    return pools


def fetch_backend_allocation(ssh_host: Optional[str], context: Optional[str]) -> dict:
    if not context:
        return {}
    cmd = kubectl_cmd(context, "-n", NAMESPACE, "get", "backends", "-o", "json")
    try:
        proc = run_cmd(cmd, ssh_host)
    except subprocess.TimeoutExpired:
        print("Warning: kubectl get backends timed out", file=sys.stderr)
        return {}
    if proc.returncode != 0:
        print(
            f"Warning: backends: {proc.stderr.strip() or proc.stdout.strip()}",
            file=sys.stderr,
        )
        return {}
    data = json.loads(proc.stdout)
    for item in data.get("items", []):
        alloc = item.get("spec", {}).get("addressAllocation")
        if alloc:
            return {
                "backend": item["metadata"]["name"],
                "addressAllocation": alloc,
                "operationalState": item.get("status", {}).get("operationalState"),
            }
    return {}


def resolve_allocation_profile(
    backend: dict,
    mode_arg: str,
    source_arg: SourceMode,
) -> AllocationProfile:
    alloc = backend.get("addressAllocation") or {}
    alloc_type = alloc.get("type") or "EDAManagedIPv6"
    eda_managed = alloc.get("edaManagedIPv6") or {}
    prefix_length = int(eda_managed.get("prefixLength") or 96)
    pool_name = None
    if alloc_type == "GlobalIPv6Pool":
        pool_name = (alloc.get("globalIPv6Pool") or {}).get("name")
    elif alloc_type == "PerTenantIPv6Pool":
        pool_name = (alloc.get("perTenantIPv6Pool") or {}).get("name") or (
            (alloc.get("globalIPv6Pool") or {}).get("name")
        )

    if mode_arg == "auto":
        if alloc_type in ("GlobalIPv6Pool", "PerTenantIPv6Pool"):
            client_mode: AddrMode = "static"
        elif alloc_type == "EDAManagedIPv6" and prefix_length <= 64:
            client_mode = "slaac"
        else:
            client_mode = "static"
    else:
        client_mode = mode_arg  # type: ignore[assignment]

    if source_arg != "auto":
        gateway_source = source_arg
    elif alloc_type in ("GlobalIPv6Pool", "PerTenantIPv6Pool"):
        gateway_source = "eda"
    else:
        gateway_source = "auto"

    return AllocationProfile(
        alloc_type=alloc_type,
        prefix_length=prefix_length,
        pool_name=pool_name,
        client_mode=client_mode,
        gateway_source=gateway_source,
    )


def resolve_gateway(
    cr_name: str,
    leaf: str,
    slash_if: str,
    rif_map: dict[str, str],
    leaf_cache: dict[tuple[str, str], Optional[str]],
    gateway_source: SourceMode,
) -> tuple[Optional[str], str]:
    order: list[str]
    if gateway_source == "eda":
        order = ["eda", "leaf"]
    elif gateway_source == "leaves":
        order = ["leaf"]
    else:
        order = ["eda", "leaf"]

    for src in order:
        if src == "eda" and cr_name in rif_map:
            return rif_map[cr_name], "eda-routedinterface"
        if src == "leaf":
            gw = leaf_cache.get((leaf, slash_if))
            if gw:
                return gw, "leaf-sr"
    return None, "missing"


def build_plan(
    clients: list[str],
    profile: AllocationProfile,
    ssh_host: Optional[str],
    context: Optional[str],
    verbose: bool = False,
) -> list[ClientNet]:
    rif_map: dict[str, str] = {}
    if profile.gateway_source in ("eda", "auto"):
        rif_map = gateways_from_routed_interfaces(ssh_host, context)

    selected = [(c, leaf, if_) for c, leaf, if_ in CLIENT_EDGE_MAP if c in clients]
    leaf_cache: dict[tuple[str, str], Optional[str]] = {}
    if profile.gateway_source in ("leaves", "auto"):
        pairs = [(leaf, slash_if) for _, leaf, slash_if in selected]
        leaf_cache = fetch_leaf_gateways_parallel(pairs, ssh_host, verbose=verbose)

    plan: list[ClientNet] = []
    for client, leaf, slash_if in selected:
        cr_name = interface_cr_name(leaf, slash_if)
        gateway, src = resolve_gateway(
            cr_name, leaf, slash_if, rif_map, leaf_cache, profile.gateway_source
        )
        if not gateway:
            plan.append(
                ClientNet(client, leaf, slash_if, "", "", 0, "missing", profile.client_mode)
            )
            continue

        if profile.client_mode == "slaac":
            client_addr = "(SLAAC via RA)"
            plen = int(ipaddress.ip_interface(gateway).network.prefixlen)
        else:
            client_addr, plen = client_ipv6_from_gateway(gateway, offset=1)

        plan.append(
            ClientNet(
                client, leaf, slash_if, gateway, client_addr, plen, src, profile.client_mode
            )
        )
    return plan


def apply_client_eth1_static(
    client: str, client_addr: str, gateway: str, ssh_host: Optional[str]
) -> str:
    gw = gateway.split("/")[0]
    script = (
        "set -e\n"
        "IF=eth1\n"
        "ip link set \"$IF\" up 2>/dev/null || true\n"
        "sysctl -q -w net.ipv6.conf.${IF}.accept_ra=0 2>/dev/null || true\n"
        "sysctl -q -w net.ipv6.conf.${IF}.accept_ra_defrtr=0 2>/dev/null || true\n"
        "ip -6 addr flush dev \"$IF\" 2>/dev/null || true\n"
        f"ip -6 addr add {client_addr} dev \"$IF\"\n"
        "while ip -6 route show default 2>/dev/null | grep -q '^default'; do\n"
        "  ip -6 route del default 2>/dev/null || break\n"
        "done\n"
        f"ip -6 route add default via {gw} dev \"$IF\" metric 100\n"
        "echo \"mode: static\"\n"
        "echo \"IPv6 address: $(ip -6 -o addr show dev \"$IF\" scope global | awk '{print $4}')\"\n"
        "echo \"IPv6 default: $(ip -6 route show default | head -1)\"\n"
    )
    cmd = ["docker", "exec", client, "bash", "-c", script]
    proc = run_cmd(cmd, ssh_host, timeout=30)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or proc.stdout.strip())
    return proc.stdout.strip()


def apply_client_eth1_slaac(client: str, ssh_host: Optional[str], wait_sec: int) -> str:
    script = (
        "set -e\n"
        "IF=eth1\n"
        "ip link set \"$IF\" up 2>/dev/null || true\n"
        "sysctl -q -w net.ipv6.conf.${IF}.accept_ra=1 2>/dev/null || true\n"
        "sysctl -q -w net.ipv6.conf.${IF}.accept_ra_defrtr=1 2>/dev/null || true\n"
        "ip -6 addr flush dev \"$IF\" 2>/dev/null || true\n"
        f"end=$((SECONDS+{wait_sec}))\n"
        "while [ $SECONDS -lt $end ]; do\n"
        "  if ip -6 -o addr show dev \"$IF\" scope global 2>/dev/null | grep -q .; then\n"
        "    break\n"
        "  fi\n"
        "  sleep 1\n"
        "done\n"
        "echo \"mode: slaac\"\n"
        "echo \"IPv6 address: $(ip -6 -o addr show dev \"$IF\" scope global | awk '{print $4}')\"\n"
        "echo \"IPv6 default: $(ip -6 route show default | head -1)\"\n"
        "if ! ip -6 -o addr show dev \"$IF\" scope global 2>/dev/null | grep -q .; then\n"
        "  echo \"WARNING: no global IPv6 after RA wait\" >&2\n"
        "  exit 1\n"
        "fi\n"
    )
    cmd = ["docker", "exec", client, "bash", "-c", script]
    proc = run_cmd(cmd, ssh_host, timeout=wait_sec + 30)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or proc.stdout.strip())
    return proc.stdout.strip()


def print_summary(
    plan: list[ClientNet],
    pools: dict[str, list[str]],
    backend: dict,
    profile: AllocationProfile,
    context: Optional[str],
) -> None:
    if context:
        print(f"=== kubectl context: {context} ===")
    else:
        print("=== kubectl: skipped ===")

    print(
        f"=== Client addressing mode: {profile.client_mode} "
        f"(allocation type: {profile.alloc_type}, prefixLength: {profile.prefix_length}) ==="
    )
    if profile.pool_name:
        print(f"=== IPv6 pool reference: {profile.pool_name} ===")

    print(f"\n=== EDA IP pools (namespace {NAMESPACE}) ===")
    if pools:
        for name, segments in sorted(pools.items()):
            print(f"  {name}: {', '.join(segments)}")
    else:
        print("  (not available)")

    if backend:
        print("\n=== Backend ===")
        print(f"  name: {backend.get('backend')}")
        print(f"  state: {backend.get('operationalState')}")
        print(f"  addressAllocation: {json.dumps(backend.get('addressAllocation'), indent=2)}")

    print("\n=== Edge link plan ===")
    print(
        f"{'CLIENT':<22} {'MODE':<8} {'LEAF':<16} {'LEAF-IF':<16} "
        f"{'GATEWAY':<28} {'CLIENT':<28} {'SRC'}"
    )
    for row in plan:
        print(
            f"{row.client:<22} {row.addr_mode:<8} {row.leaf:<16} {row.leaf_if:<16} "
            f"{row.gateway:<28} {row.client_addr:<28} {row.source}"
        )

    ok = [r for r in plan if r.source != "missing"]
    print(f"\nResolved {len(ok)}/{len(plan)} gateways.")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Configure clab client eth1 for EDA edge links (static / SLAAC / pools)"
    )
    parser.add_argument("--fetch-only", action="store_true")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument(
        "--mode",
        choices=["auto", "static", "slaac"],
        default="auto",
        help="Client addressing: auto reads Backend (64=SLAAC, 96/pool=static)",
    )
    parser.add_argument(
        "--source",
        choices=["auto", "eda", "leaves"],
        default="auto",
        help="Gateway lookup: RoutedInterface CRs vs live leaf SRL",
    )
    parser.add_argument("--ssh", dest="ssh_host", default=None)
    parser.add_argument("--context", default=DEFAULT_KUBECTL_CONTEXT)
    parser.add_argument("--clients", default="", help="Comma-separated client names")
    parser.add_argument("-v", "--verbose", action="store_true")
    parser.add_argument(
        "--slaac-wait",
        type=int,
        default=SLAAC_WAIT_SEC,
        help=f"Seconds to wait for SLAAC on eth1 (default {SLAAC_WAIT_SEC})",
    )
    args = parser.parse_args()

    if not args.fetch_only and not args.apply:
        parser.error("Specify --fetch-only or --apply")

    if args.ssh_host is None and shutil.which("docker") is None:
        print("docker not found; use --ssh HOST", file=sys.stderr)
        return 1

    context = resolve_kubectl_context(args.context)
    if context:
        print(f"Using kubectl context: {context}", file=sys.stderr)

    clients = (
        [c.strip() for c in args.clients.split(",") if c.strip()]
        if args.clients
        else [c for c, _, _ in CLIENT_EDGE_MAP]
    )

    backend = fetch_backend_allocation(args.ssh_host, context)
    profile = resolve_allocation_profile(backend, args.mode, args.source)
    pools = fetch_eda_pools(args.ssh_host, context)
    plan = build_plan(clients, profile, args.ssh_host, context, verbose=args.verbose)
    print_summary(plan, pools, backend, profile, context)

    if args.apply:
        print(f"\n=== Applying eth1 ({profile.client_mode}) ===")
        for row in plan:
            if row.source == "missing":
                print(f"SKIP {row.client}: no gateway on {row.leaf} {row.leaf_if}")
                continue
            try:
                if row.addr_mode == "slaac":
                    out = apply_client_eth1_slaac(row.client, args.ssh_host, args.slaac_wait)
                else:
                    out = apply_client_eth1_static(
                        row.client, row.client_addr, row.gateway, args.ssh_host
                    )
                for line in out.splitlines():
                    print(f"     {line}")
                print(f"OK   {row.client}")
            except RuntimeError as exc:
                print(f"FAIL {row.client}: {exc}", file=sys.stderr)
                return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())
