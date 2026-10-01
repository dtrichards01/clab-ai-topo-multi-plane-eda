#!/usr/bin/env python3
"""Generate EDA Interface and TopoLink CRs for ai-topo-multi-plane clab lab."""
from pathlib import Path

import yaml

NS = "clab-ai-topo-multi-plane"
OUT = Path(__file__).resolve().parent

# clab links: (client_node, leaf_node, leaf_port slash notation)
EDGE_CLIENT_LINKS: list[tuple[str, str, str]] = [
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

EDGE_LEAF_PORTS = [
    ("33", 1),
    ("33", 2),
    ("34", 1),
    ("34", 2),
    ("35", 1),
    ("35", 2),
    ("36", 1),
    ("36", 2),
]


def norm_iface(slash_iface: str) -> str:
    if slash_iface.startswith("ethernet-"):
        return slash_iface.replace("/", "-")
    return slash_iface


def iface_cr_name(node: str, slash_iface: str) -> str:
    return f"{node}-{norm_iface(slash_iface)}"


def topolink_name(a_node: str, a_if: str, b_node: str, b_if: str) -> str:
    return f"{iface_cr_name(a_node, a_if)}--{iface_cr_name(b_node, b_if)}"


def iface_doc(node: str, slash_iface: str, role: str | None = None) -> dict:
    norm = norm_iface(slash_iface)
    meta: dict = {"name": iface_cr_name(node, slash_iface), "namespace": NS}
    if role:
        meta["labels"] = {"eda.nokia.com/role": role}
    return {
        "apiVersion": "interfaces.eda.nokia.com/v1",
        "kind": "Interface",
        "metadata": meta,
        "spec": {
            "enabled": True,
            "encapType": "Null",
            "ethernet": {"stormControl": {}},
            "lldp": True,
            "members": [
                {
                    "enabled": True,
                    "interface": norm,
                    "lacpPortPriority": 32768,
                    "node": node,
                }
            ],
            "type": "Interface",
        },
    }


def topolink_doc(
    local_node: str,
    local_if: str,
    remote_node: str,
    remote_if: str,
    link_type: str,
    remote_interface_resource: str | None = None,
    speed: str | None = None,
) -> dict:
    local_norm = norm_iface(local_if)
    remote_norm = norm_iface(remote_if)
    local_res = iface_cr_name(local_node, local_if)
    remote_res = remote_interface_resource or iface_cr_name(remote_node, remote_if)
    link: dict = {
        "local": {
            "node": local_node,
            "interface": local_norm,
            "interfaceResource": local_res,
        },
        "remote": {
            "node": remote_node,
            "interface": remote_norm,
            "interfaceResource": remote_res,
        },
        "type": link_type,
    }
    if speed:
        link["speed"] = speed
    role_label = "edge" if link_type == "edge" else "interSwitch"
    return {
        "apiVersion": "core.eda.nokia.com/v1",
        "kind": "TopoLink",
        "metadata": {
            "name": topolink_name(local_node, local_if, remote_node, remote_if),
            "namespace": NS,
            "labels": {"eda.nokia.com/role": role_label},
        },
        "spec": {"links": [link]},
    }


def dump_docs(path: Path, docs: list[dict]) -> None:
    with path.open("w") as f:
        for doc in docs:
            f.write("---\n")
            yaml.dump(
                doc,
                f,
                default_flow_style=False,
                sort_keys=False,
                indent=2,
                allow_unicode=True,
            )


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    isl_interfaces: dict[tuple[str, str], dict] = {}
    edge_interfaces: dict[tuple[str, str], dict] = {}
    isl_topolinks: list[dict] = []
    edge_topolinks: list[dict] = []

    for leaf in range(1, 17):
        leaf_node = f"leaf-{leaf}-plane-1"
        for spine in range(1, 9):
            spine_node = f"spine-{spine}-plane-1"
            for ch in (1, 2):
                leaf_if = f"ethernet-1/{spine}/{ch}"
                spine_if = f"ethernet-1/{leaf}/{ch}"
                for node, ifs, role in [
                    (leaf_node, leaf_if, "interSwitch"),
                    (spine_node, spine_if, "interSwitch"),
                ]:
                    key = (node, ifs)
                    if key not in isl_interfaces:
                        isl_interfaces[key] = iface_doc(node, ifs, role)
                isl_topolinks.append(
                    topolink_doc(
                        spine_node,
                        spine_if,
                        leaf_node,
                        leaf_if,
                        "interSwitch",
                        speed="400G",
                    )
                )

    for leaf in range(1, 17):
        leaf_node = f"leaf-{leaf}-plane-1"
        for port, ch in EDGE_LEAF_PORTS:
            leaf_if = f"ethernet-1/{port}/{ch}"
            key = (leaf_node, leaf_if)
            if key not in edge_interfaces:
                edge_interfaces[key] = iface_doc(leaf_node, leaf_if, "edge")

    for client_node, leaf_node, leaf_if in EDGE_CLIENT_LINKS:
        edge_topolinks.append(
            topolink_doc(
                leaf_node,
                leaf_if,
                client_node,
                "eth1",
                "edge",
                remote_interface_resource="eth1",
            )
        )

    isl_iface_list = list(isl_interfaces.values())
    edge_iface_list = list(edge_interfaces.values())
    all_iface_list = isl_iface_list + edge_iface_list
    all_topolinks = isl_topolinks + edge_topolinks

    dump_docs(OUT / "interfaces-isl.yaml", isl_iface_list)
    dump_docs(OUT / "topolinks-isl.yaml", isl_topolinks)
    dump_docs(OUT / "interfaces-edge.yaml", edge_iface_list)
    dump_docs(OUT / "topolinks-edge.yaml", edge_topolinks)
    dump_docs(OUT / "interfaces.yaml", all_iface_list)
    dump_docs(OUT / "topolinks.yaml", all_topolinks)

    print(f"namespace: {NS}")
    print(f"isl: {len(isl_iface_list)} interfaces, {len(isl_topolinks)} topolinks")
    print(f"edge: {len(edge_iface_list)} interfaces, {len(edge_topolinks)} topolinks")
    print(f"total: {len(all_iface_list)} interfaces, {len(all_topolinks)} topolinks")
    for name in (
        "interfaces-isl.yaml",
        "topolinks-isl.yaml",
        "interfaces-edge.yaml",
        "topolinks-edge.yaml",
        "interfaces.yaml",
        "topolinks.yaml",
    ):
        print(f"written: {OUT}/{name}")


if __name__ == "__main__":
    main()
