# Add OKE Node Instances to OCI Capacity Reservations

This utility adds the underlying OCI Compute instances for an existing OKE node pool to a compute capacity reservation.

It is designed to be idempotent:

- Instances already in the target reservation are skipped.
- Instances already in a different reservation are skipped unless `--replace-existing` is used.
- `--dry-run` shows what would change without updating any instances.
- `--node-pool-id` can be repeated to scan multiple node pools in one run.
- Dry runs tally planned additions for each target capacity reservation.

## Files

- `add_nodes_to_capacity_reservation.py` - main script
- `ad_reservations.json` - template JSON map for multi-AD node pools

## Prerequisites

- Python 3
- OCI Python SDK
- OCI config profile or instance principal auth
- Permissions to:
  - Read OKE node pools
  - Read compute instances
  - Update compute instances



## Dry Run

Always start with a dry run:

```bash
./add_nodes_to_capacity_reservation.py \
  --node-pool-id ocid1.nodepool... \
  --ad-reservation-file ad_reservations.json \
  --dry-run
```

Dry-run mode still reads the node pool and compute instances, but it does not call `update_instance`.

Possible output statuses:

- `would-update` - the instance would be added to the target reservation.
- `already-in-target` - the instance is already in the correct reservation.
- `skipped-existing-reservation:<ocid>` - the instance is already in another reservation.
- `error:<type>:<message>` - the instance failed processing.

At the bottom of a dry run, the script reports how many instances would be added to each configured capacity reservation and the total. Reservations with no planned additions are shown with a count of zero.

## Multiple Node Pools

Repeat `--node-pool-id` for every pool to scan. A repeated duplicate OCID is scanned only once:

```bash
./add_nodes_to_capacity_reservation.py \
  --node-pool-id ocid1.nodepool.oc1.iad.pool1... \
  --node-pool-id ocid1.nodepool.oc1.iad.pool2... \
  --node-pool-id ocid1.nodepool.oc1.iad.pool3... \
  --ad-reservation-file ad_reservations.json \
  --dry-run
```

Each per-instance output line includes `node_pool=<ocid>` so the source pool remains visible. The same reservation selection rules apply across all pools in the run.

Example dry-run tally:

```text
Dry-run additions by capacity reservation:
  ocid1.capacityreservation.oc1.iad.reservation1...: 4
  ocid1.capacityreservation.oc1.iad.reservation2...: 2
  ocid1.capacityreservation.oc1.iad.reservation3...: 0
  Total: 6
```

## Single-AD Node Pool

Use one reservation OCID for all nodes:

```bash
./add_nodes_to_capacity_reservation.py \
  --node-pool-id ocid1.nodepool... \
  --capacity-reservation-id ocid1.capacityreservation... \
  --dry-run
```

Remove `--dry-run` to apply:


```bash
./add_nodes_to_capacity_reservation.py \
  --node-pool-id ocid1.nodepool... \
  --capacity-reservation-id ocid1.capacityreservation...
```

## Multi-AD Node Pool

Use the JSON reservation map:

```bash
./add_nodes_to_capacity_reservation.py \
  --node-pool-id ocid1.nodepool... \
  --ad-reservation-file ad_reservations.json \
  --dry-run
```

Multi-AD reservations file

Populate `ad_reservations.json` with one capacity reservation OCID per availability domain:

```json
{
  "ExTW:US-ASHBURN-AD-1": "ocid1.capacityreservation.oc1.iad...",
  "ExTW:US-ASHBURN-AD-2": "ocid1.capacityreservation.oc1.iad...",
  "ExTW:US-ASHBURN-AD-3": "ocid1.capacityreservation.oc1.iad..."
}
```
Or pass mappings directly:

```bash
./add_nodes_to_capacity_reservation.py \
  --node-pool-id ocid1.nodepool... \
  --ad-reservation 'ExTW:US-ASHBURN-AD-1=ocid1.capacityreservation...' \
  --ad-reservation 'ExTW:US-ASHBURN-AD-2=ocid1.capacityreservation...' \
  --ad-reservation 'ExTW:US-ASHBURN-AD-3=ocid1.capacityreservation...' \
  --dry-run
```

Remove `--dry-run` to apply.

## Existing Reservations

If an instance is already assigned to a different capacity reservation, the script skips it by default:

```text
skipped-existing-reservation:ocid1.capacityreservation...
```

To move those instances to the requested reservation, use:

```bash
--replace-existing
```

Use this carefully because it changes the instance's current capacity reservation assignment.

## Inactive Nodes

By default, only `ACTIVE` OKE nodes are processed.

To include inactive nodes:

```bash
--include-inactive-nodes
```

## Continue on Errors

By default, the script stops on the first per-node error.

To continue processing other nodes:

```bash
--continue-on-error
```

## How It Works

1. Reads the OKE node pool with `get_node_pool`.
2. Extracts the backing compute instance OCID from each node.
3. Resolves the target capacity reservation:
   - `--capacity-reservation-id` for single-AD use.
   - `--ad-reservation-file` or `--ad-reservation` for multi-AD use.
4. Reads each compute instance.
5. Skips instances already in the correct reservation.
6. Updates only instances that need to be changed.
