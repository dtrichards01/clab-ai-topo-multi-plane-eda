# EDA Interface + TopoLink CRs for ai-topo-multi-plane

**Namespace:** `clab-ai-topo-multi-plane`  
**EDA:** Kind #1 `https://100.124.186.50:9443`  
**Backend:** `4-leaf-stripe-rackunit` — overlay **EVPN** as of 2026-10-01 (SR Linux **26.7.2**). RouteLeaking versus EVPN behavior and pros/cons: [docs/AI-Backend-Overlay-RouteLeak-vs-EVPN.md](docs/AI-Backend-Overlay-RouteLeak-vs-EVPN.md).

ISL TopoLinks use **spine = local**, **leaf = remote** (required for ai-backend-fabric). Edge links use **leaf = local**, **client = remote**.

## Split bundles

| File | Resources | Description |
|------|-----------|-------------|
| `interfaces-isl.yaml` | 512 Interface | Leaf/spine ISLs (`interSwitch`) |
| `topolinks-isl.yaml` | 256 TopoLink | 16 leaves × 8 spines × 2 channels |
| `interfaces-edge.yaml` | 128 Interface | 8 per leaf: `ethernet-1-33-1` … `ethernet-1-36-2` |
| `topolinks-edge.yaml` | 25 TopoLink | 25 clab clients → leaf edge ports |

Each leaf gets **8 edge Interface CRs** on breakout children **33/1, 33/2, 34/1, 34/2, 35/1, 35/2, 36/1, 36/2**. TopoLinks cover only ports with a wired client (25 total).

Combined (all): `interfaces.yaml` (640), `topolinks.yaml` (281).

## Client → leaf edge wiring (25 clients)

| Clients | Leaf | Ports |
|---------|------|-------|
| `ai-client1a-leaf1`, `ai-client1b-leaf1` | leaf-1 | 33/1, 36/2 |
| `ai-client2a-leaf2`, `ai-client2b-leaf2` | leaf-2 | 33/1, 36/2 |
| `ai-client10-leaf3` | leaf-3 | 33/1 |
| `ai-client11-leaf4` | leaf-4 | 33/1 |
| `ai-client3a-leaf5`, `ai-client3b-leaf5` | leaf-5 | 33/1, 36/2 |
| `ai-client4a-leaf6`, `ai-client4b-leaf6` | leaf-6 | 33/1, 36/2 |
| `ai-client12-leaf7` | leaf-7 | 36/2 |
| `ai-client5a-leaf8`, `ai-client5b-leaf8` | leaf-8 | 33/1, 36/2 |
| `ai-client6a-leaf9`, `ai-client6b-leaf9` | leaf-9 | 33/1, 33/2 |
| `ai-client7a-leaf10`, `ai-client7b-leaf10` | leaf-10 | 34/1, 34/2 |
| `ai-client13-leaf11` | leaf-11 | 33/1 |
| `ai-client14-leaf12` | leaf-12 | 36/2 |
| `ai-client8a-leaf13`, `ai-client8b-leaf13` | leaf-13 | 35/1, 35/2 |
| `ai-client9a-leaf14`, `ai-client9b-leaf14` | leaf-14 | 36/1, 36/2 |
| `ai-client15-leaf15` | leaf-15 | 33/1 |
| `ai-client16-leaf16` | leaf-16 | 36/2 |

9 leaves with **2 clients**, 7 leaves with **1 client**. No client Interface CRs — only leaf-side Interface CRs + TopoLinks with `remote.interfaceResource: eth1`.

## Naming rules

| Field | Format | Example |
|-------|--------|---------|
| `Interface.spec.members.interface` | normalized dash | `ethernet-1-33-1` |
| `TopoLink` endpoint `interface` | normalized dash | `ethernet-1-33-1` |
| `interfaceResource` (leaf) | `{node}-{normalized-if}` | `leaf-1-plane-1-ethernet-1-33-1` |
| `interfaceResource` (client) | `eth1` | no Interface CR |

## Apply order

1. Breakout CRs reconciled.
2. **ISL fabric**:

```bash
kubectl apply -f interfaces-isl.yaml
kubectl apply -f topolinks-isl.yaml
```

3. **Edge** (after clab-connector creates client TopoNodes):

```bash
kubectl get toponode -n clab-ai-topo-multi-plane | grep ai-client
kubectl apply -f interfaces-edge.yaml
kubectl apply -f topolinks-edge.yaml
```

Delete stale edge TopoLinks from the old 16-client layout before re-applying.

## Regenerate

```bash
python3 gen_clab_eda_cr.py
```

## Client eth1 connectivity

This Backend uses **EDAManagedIPv6 `/64`** (gateway `::1`, router advertisements). After it is operational, configure clients:

```bash
python3 configure-client-eth1.py --fetch-only          # auto: static for /96
python3 configure-client-eth1.py --apply
python3 configure-client-eth1.py --apply --mode slaac  # force SLAAC (/64 labs)
python3 configure-client-eth1.py --apply --source eda  # pool / RoutedInterface CRs
```

| `--mode` | Behavior |
|----------|----------|
| `auto` | `/96` or pool → **static**; EDAManaged `/64` → **SLAAC** |
| `static` | `fd00:…/96` gateway+1 on eth1, `accept_ra=0`, explicit default route |
| `slaac` | `accept_ra=1`, wait for RA, no static address |

| Backend `addressAllocation.type` | Gateway source (default) |
|----------------------------------|---------------------------|
| `EDAManagedIPv6` | leaf `sr_cli` or RoutedInterface |
| `GlobalIPv6Pool` / `PerTenantIPv6Pool` | RoutedInterface CRs (`--source eda`) |

Verify IPv6 default: `docker exec <client> ip -6 route show default` (not `ip route`).
