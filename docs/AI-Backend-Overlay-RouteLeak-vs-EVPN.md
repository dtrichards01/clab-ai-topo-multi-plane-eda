# AI Backend overlay: RouteLeaking vs EVPN

| | |
|---|---|
| **Lab** | Kind **#1** `https://100.124.186.50:9443`, namespace `clab-ai-topo-multi-plane` |
| **Backend** | `4-leaf-stripe-rackunit` (`aifabrics.eda.nokia.com/v1`) |
| **Nodes** | 16 leaves + 8 spines, **7220 IXR-H5-64O**, SR Linux **26.7.2** (was **26.3.1**) |
| **Recorded** | 2026-10-01, after `spec.type.overlay` was set to **EVPN** and the commit succeeded |
| **Related** | Interface/TopoLink CRs in this repo. QoS attachment is unchanged: `netbox-eda-lab/docs/EDA-QoS-RoCEv2-Tech-Note.md`. This is **not** the H5-32D VirtualNetwork lab (`clab-h5-2x2`). |

VRF-to-VRF extranet on VirtualNetworks (Talos DCI, same-node leak, prefixes stay out of default) is a different design: `eda-dci-lab/docs/SRL-VRF-Route-Leak-Tech-Note.md`. This note is the AI Backend choice between leaking a GPU VRF with **default** and carrying the tenant in EVPN.

`spec.type.overlay` is the only field that selects the forwarding model. Omit it and the backend uses **RouteLeaking**. Set it to **EVPN** and the same GPU tenant is carried as VXLAN with an EVPN interface-less (IFL) control plane.

On H5-64O, **26.3.1 cannot commit EVPN**. The leaf schema has no `tunnel-interface`, so ConfigEngine keeps the last RouteLeaking config (transactions 153 and 154, alarm `ReconcileFailure` on this Backend). SRL **26.7.1** added EVPN-IFL on 7220 IXR-H5. This lab was moved to **26.7.2** on 2026-10-01 and the EVPN commit then succeeded.

## What you are choosing

| | RouteLeaking | EVPN |
|--|----------------|------|
| How to select it | Omit `spec.type`, or set `overlay: RouteLeaking` | `spec.type.overlay: EVPN` |
| Encapsulation | None. Tenant IPv6 is forwarded natively | VXLAN. Leaf `tunnel-interface vxlan0` / `vxlan-interface 500`, type **routed**, ingress VNI **200**, egress source is the system IPv4 address |
| Where a remote GPU `/64` lives | In the leaf **default** table **and** in the tenant VRF | In the tenant VRF only |
| How that prefix is learned | eBGP **ipv6-unicast** in `default`, then leaked into the VRF | **bgp-evpn** inside the VRF, nexthop `tunnel:vxlan` |
| Route flag on the VRF copy | **L** (leaked) | no leak flag |
| Leaf EVPN AFI | Present, **admin-state disable** | **admin-state enable** (`inter-as-vpn`, `rapid-update`, multipath max 64) |
| Leak policies | `import-routeleak-gpu1-to-gpu4-4-leaf-stripe-rackunit` and `export-routeleak-…` on the VRF | `inter-instance-policies` empty |
| What spines carry | The GPU `/64` as BGP in **default**. Spines have no tenant VRF | VTEP reachability in the underlay. The sample GPU `/64` is absent from the leaf default table |

Both modes keep one leaf `ip-vrf` per GPU isolation group. Here that VRF is `gpu1-to-gpu4`, sourced from `Backend/4-leaf-stripe-rackunit`. The router config name EDA uses is `rtrcfg-gpu1-to-gpu4-<leaf>`.

## Observed route (same prefix, both modes)

Sample remote prefix: `fd00:200:c01:2101::/64` (leaf-5, stripe 2, `ethernet-1/33/1`). Checked on leaf-1.

| Where | RouteLeaking (26.3.1) | EVPN (26.7.2) |
|-------|------------------------|---------------|
| Leaf-1 `default` | BGP, preference **170**, **16** link-local nexthops (8 spines × 2) | prefix **absent** |
| Leaf-1 `gpu1-to-gpu4` | Same BGP route, flag **L** | **bgp-evpn**, preference **170**, nexthop `11.0.0.1` `(tunnel:vxlan, vni:200)` |
| Spine-1 `default` | BGP, two nexthops toward the owning leaf | not re-checked after the EVPN commit |

Under RouteLeaking the import policy accepts BGP routes that match a prefix-set of **128** exact `/64`s (16 leaves × 8 edge ports) and rejects the rest. The export policy sends **local** routes and **arp-nd** (statement 222) from the VRF into `default`. Underlay eBGP uses group `bgpgroup-ebgp-plane1-spine-layer`, leaf ASN **100**, spine peer ASN **116**, IPv4 and IPv6 unicast, ECMP max **128**.

Under EVPN the same underlay still exists, and the EVPN AFI is what advertises the tenant prefixes. Traffic between GPUs is VXLAN to the remote leaf system address, with VNI 200 on the routed vxlan-interface.

## Pros and cons

No latency, loss, or throughput measurement. The comparison is the forwarding and control-plane model observed on this backend.

### Route leaking

**Pros**

- GPU packets stay native IPv6, so the IP MTU of 4200 is available to the payload.
- Commits on H5-64O SR Linux **26.3.1**. EVPN does not.
- A remote `/64` is ordinary BGP ECMP: preference 170, 16 link-local nexthops (8 spines × 2), underlay ECMP up to 128.
- Control plane is the underlay IPv6 sessions plus two leak policies. The EVPN address family stays disabled.

**Cons**

- Every GPU subnet is in the global table: **128** exact `/64`s on the leaves and on the spines. The table grows with every edge port. The export policy also sends neighbor-discovery host routes into `default`.
- Spines have no tenant VRF. They forward those `/64`s as ordinary global routes.
- Isolation is the import prefix-set (accept those `/64`s, reject the rest). A second isolation group is another VRF, and its prefixes are still published into the same global table.

### EVPN

**Pros**

- The remote `/64` stays in `gpu1-to-gpu4` as **bgp-evpn** and is absent from the leaf `default` table. The underlay reaches the remote leaf system address. The tenant route has one nexthop, `11.0.0.1` over `tunnel:vxlan` VNI **200**.
- Leaf global tables are not filled with every other leaf’s GPU subnets. Path diversity is how the underlay resolves that VTEP.
- Each isolation group remains its own VRF. The EVPN address family is enabled (`rapid-update`, `inter-as-vpn`).

**Cons**

- VXLAN adds an outer header, so less of the 4200-byte IP MTU is left for the GPU packet.
- H5-64O needs SR Linux **26.7.1** or later. On **26.3.1** the commit fails, the nodes keep the last route-leak config, and ConfigEngine raises `ReconcileFailure`.
- EVPN multipath on the leaf is max **64**, against **128** for route-leak unicast ECMP. This fabric’s 16 underlay paths still fit.
- This backend used one routed VNI, **200**, for the single group `gpu1-to-gpu4`. The spine global table was not checked again after the cutover. The leaf `default` table no longer had the sample prefix.

## What stays the same when you switch

These fields are not part of `spec.type.overlay`. They were the same in the CR before and after the EVPN commit, and the on-box gateways did not change.

| Mechanism | This backend |
|-----------|----------------|
| Tenancy | One `gpuIsolationGroups` entry, name `gpu1-to-gpu4`, selector `eda.nokia.com/role=edge`. The group name is the leaf VRF. A second group would be a second VRF. This backend has one group, so every selected edge port is in the same tenant. |
| Interface association | The selector binds the leaf edge Interface CRs. Each leaf puts all eight breakouts `ethernet-1/33/1`–`ethernet-1/36/2` into the VRF as untagged routed subinterface **`.4097`**, including ports that are oper-down. Clients have no Interface CRs. |
| Addressing | `addressAllocation.type: EDAManagedIPv6`, `leafIndexPoolScope: Global`, `prefixLength: 64`. Gateway is `::1` with router advertisements. IP MTU **4200**. |
| Sample gateways | Leaf-1 `ethernet-1/33/1` `fd00:100:101:2101::1/64` (stripe 1). Leaf-5 `ethernet-1/33/1` `fd00:200:c01:2101::1/64` (stripe 2). |
| Stripes | `stripe-1`..`stripe-4`, four leaves each (1–4, 5–8, 9–12, 13–16). Connector `plane1-spine-layer`, link selector `eda.nokia.com/role=interSwitch`, node selector `eda.nokia.com/role=spine`. |
| QoS | `spec.rocev2QoS` still stamps PFC/ECN on stripe-connector ports and on the GPU ports. Switching overlay does not move those profiles. |

Client addressing for this `/64` lab is SLAAC (`configure-client-eth1.py --apply` with mode `auto` or `slaac`). A `/96` allocation would be static; that is not what this Backend is using.

## Operational state

`status.operationalState` stays **Degraded** in both overlay modes. There is no `health` or `healthScoreReason`, no alarm, and no deviation once EVPN has committed. The CRD text says this field follows DefaultRouters and ISLs when those resources exist. This backend does not emit Fabric, ISL, DefaultRouter, Router, or RoutedInterface CRs. It pushes the node config directly.

On 2026-10-01 the only Down interfaces were **103 of 128** `role=edge` ports, reason **Lower Layer Down** (no client). **25** were Up, matching the wired clients. The other **537** interfaces were Up. All **256** spine–leaf TopoLinks were up. All **24** TopoNodes were Connected and Synced. That partial edge-down set is the Degraded state, and it was already true on 2026-09-17 under RouteLeaking.

## Making EVPN commit on this lab

| Item | Value |
|------|--------|
| CLAB topology | `/home/ubuntu/ai_fabric/ai-fabric-demo/rail-opt-dual-plane/new-4-leaf-su-single-plane.yaml` |
| Image | `ghcr.io/nokia/srlinux:26.7.2` (backup of the 26.3.1 file: `new-4-leaf-su-single-plane.yaml.bak-20261001-26.3.1`) |
| NodeProfile | Name kept: `ai-topo-multi-plane-srlinux-26.3.1`. `version: 26.7.2`, `versionMatch: v26\.7\.2.*`, yang `clab-srlinux-26.7.2`, license `cx-srl-26-7-2-ghcr-license` |
| TopoNode `spec.version` | Must be **26.7.2**. A mismatch with the profile commit is rejected (`toponode version does not match nodeprofile`) |
| Deploy | `clab deploy` reconciles image drift by recreating the 24 SRL nodes. Do not `clab destroy` and do not pass `--reconfigure`. Linux clients were left on the existing image |
| After recreate | `mgmt0` in netns **srbase** still holds `172.65.10.x/24` while `mgmt0.0` in **srbase-mgmt** has the same address, so gNMI `:57410` is connection refused. Delete the srbase address: `ip netns exec srbase ip addr del <ip>/24 dev mgmt0`. That delete does not survive another container recreate |

Leaves are `172.65.10.101`–`.116` (leaf-1..16). Spines are `172.65.10.150`–`.157`. Gateway `172.65.10.1`, bridge `ai-topo-multi-plane-mgmt`.

## How to tell which mode is running

```bash
# CR (desired). A missing spec.type means RouteLeaking.
kubectl get backend.aifabrics.eda.nokia.com 4-leaf-stripe-rackunit \
  -n clab-ai-topo-multi-plane -o jsonpath='{.spec.type.overlay}{"\n"}'

# Node (actual), on leaf-1-plane-1
sr_cli -d info from running tunnel-interface vxlan0
sr_cli -d info from running network-instance gpu1-to-gpu4 inter-instance-policies
sr_cli -d show network-instance gpu1-to-gpu4 ipv6 route fd00:200:c01:2101::/64
sr_cli -d show network-instance default ipv6 route fd00:200:c01:2101::/64
```

RouteLeaking: no `tunnel-interface`, leak policies present, the prefix in both tables, VRF copy flagged **L**. EVPN: `vxlan0` / interface **500** / VNI **200**, empty inter-instance policies, **bgp-evpn** in the VRF, prefix absent from `default`.
