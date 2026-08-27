#!/usr/bin/env python3
"""
Add the compute instances backing an OKE node pool to compute capacity reservations.

Examples:
  Dry-run a single-AD node pool:
    python add_nodes_to_capacity_reservation.py \
      --node-pool-id ocid1.nodepool... \
      --capacity-reservation-id ocid1.capacityreservation... \
      --dry-run

  Dry-run multiple node pools at once:
    python add_nodes_to_capacity_reservation.py \
      --node-pool-id ocid1.nodepool.pool1... \
      --node-pool-id ocid1.nodepool.pool2... \
      --ad-reservation-file ad_reservations.json \
      --dry-run

  Apply a multi-AD node pool with one reservation per AD:
    python add_nodes_to_capacity_reservation.py \
      --node-pool-id ocid1.nodepool... \
      --ad-reservation FZyT:US-ASHBURN-AD-1=ocid1.capacityreservation... \
      --ad-reservation FZyT:US-ASHBURN-AD-2=ocid1.capacityreservation... \
      --ad-reservation FZyT:US-ASHBURN-AD-3=ocid1.capacityreservation...

  Dry-run a multi-AD node pool using a JSON reservation map:
    python add_nodes_to_capacity_reservation.py \
      --node-pool-id ocid1.nodepool... \
      --ad-reservation-file ad_reservations.json \
      --dry-run
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import oci
from oci.container_engine import ContainerEngineClient
from oci.core import ComputeClient
from oci.core.models import UpdateInstanceDetails


ACTIVE_NODE_STATES = {"ACTIVE"}


@dataclass(frozen=True)
class NodeTarget:
    node_pool_id: str
    instance_id: str
    name: str | None
    availability_domain: str | None
    lifecycle_state: str | None
    target_capacity_reservation_id: str


def parse_ad_reservation(values: list[str] | None) -> dict[str, str]:
    reservations: dict[str, str] = {}
    for value in values or []:
        if "=" not in value:
            raise ValueError(f"--ad-reservation must be AD=CAPACITY_RESERVATION_OCID, got: {value}")
        availability_domain, reservation_id = value.split("=", 1)
        availability_domain = availability_domain.strip()
        reservation_id = reservation_id.strip()
        if not availability_domain or not reservation_id:
            raise ValueError(f"--ad-reservation must be AD=CAPACITY_RESERVATION_OCID, got: {value}")
        reservations[availability_domain] = reservation_id
    return reservations


def load_ad_reservation_file(path: str | None) -> dict[str, str]:
    if not path:
        return {}
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in data.items()):
        raise ValueError("--ad-reservation-file must contain a JSON object of AD name to capacity reservation OCID")
    return data


def build_oci_clients(args: argparse.Namespace) -> tuple[ContainerEngineClient, ComputeClient]:
    if args.instance_principal:
        signer = oci.auth.signers.InstancePrincipalsSecurityTokenSigner()
        config: dict[str, Any] = {"region": args.region or signer.region}
        return ContainerEngineClient(config, signer=signer), ComputeClient(config, signer=signer)

    config = oci.config.from_file(file_location=args.config_file, profile_name=args.profile)
    if args.region:
        config["region"] = args.region
    return ContainerEngineClient(config), ComputeClient(config)


def resolve_target_reservation(
    availability_domain: str | None,
    default_reservation_id: str | None,
    ad_reservations: dict[str, str],
) -> str:
    if availability_domain and availability_domain in ad_reservations:
        return ad_reservations[availability_domain]
    if default_reservation_id:
        return default_reservation_id
    raise ValueError(
        f"No capacity reservation configured for AD {availability_domain!r}. "
        "Pass --capacity-reservation-id for single-reservation use or --ad-reservation/--ad-reservation-file for multi-AD pools."
    )


def get_node_instance_targets(
    ce_client: ContainerEngineClient,
    node_pool_id: str,
    default_reservation_id: str | None,
    ad_reservations: dict[str, str],
    include_inactive_nodes: bool,
) -> list[NodeTarget]:
    node_pool = ce_client.get_node_pool(node_pool_id).data
    targets: list[NodeTarget] = []

    for node in node_pool.nodes or []:
        lifecycle_state = getattr(node, "lifecycle_state", None)
        if not include_inactive_nodes and lifecycle_state not in ACTIVE_NODE_STATES:
            continue

        instance_id = getattr(node, "id", None)
        if not instance_id:
            continue

        availability_domain = getattr(node, "availability_domain", None)
        targets.append(
            NodeTarget(
                node_pool_id=node_pool_id,
                instance_id=instance_id,
                name=getattr(node, "name", None),
                availability_domain=availability_domain,
                lifecycle_state=lifecycle_state,
                target_capacity_reservation_id=resolve_target_reservation(
                    availability_domain=availability_domain,
                    default_reservation_id=default_reservation_id,
                    ad_reservations=ad_reservations,
                ),
            )
        )

    return targets


def add_instance_to_capacity_reservation(
    compute_client: ComputeClient,
    instance_id: str,
    capacity_reservation_id: str,
    *,
    dry_run: bool,
    replace_existing: bool,
) -> str:
    instance = compute_client.get_instance(instance_id).data
    current_reservation_id = getattr(instance, "capacity_reservation_id", None)

    if current_reservation_id == capacity_reservation_id:
        return "already-in-target"

    if current_reservation_id and not replace_existing:
        return f"skipped-existing-reservation:{current_reservation_id}"

    if dry_run:
        return "would-update"

    update_details = UpdateInstanceDetails(capacity_reservation_id=capacity_reservation_id)
    compute_client.update_instance(instance_id=instance_id, update_instance_details=update_details)
    return "updated"


def run(args: argparse.Namespace) -> int:
    if args.capacity_reservation_id and (args.ad_reservation or args.ad_reservation_file):
        print("ERROR: use either --capacity-reservation-id or AD reservation mapping, not both", file=sys.stderr)
        return 2

    ad_reservations = load_ad_reservation_file(args.ad_reservation_file)
    ad_reservations.update(parse_ad_reservation(args.ad_reservation))

    if not args.capacity_reservation_id and not ad_reservations:
        print("ERROR: pass --capacity-reservation-id or --ad-reservation/--ad-reservation-file", file=sys.stderr)
        return 2

    ce_client, compute_client = build_oci_clients(args)
    node_pool_ids = list(dict.fromkeys(args.node_pool_ids))
    targets: list[NodeTarget] = []
    for node_pool_id in node_pool_ids:
        targets.extend(
            get_node_instance_targets(
                ce_client=ce_client,
                node_pool_id=node_pool_id,
                default_reservation_id=args.capacity_reservation_id,
                ad_reservations=ad_reservations,
                include_inactive_nodes=args.include_inactive_nodes,
            )
        )

    dry_run_additions = {
        reservation_id: 0
        for reservation_id in ([args.capacity_reservation_id] if args.capacity_reservation_id else ad_reservations.values())
    }

    if not targets:
        print("No matching OKE nodes found.")
        if args.dry_run:
            print_dry_run_additions(dry_run_additions)
        return 0

    summary: dict[str, int] = {}
    stopped_early = False
    for target in targets:
        try:
            result = add_instance_to_capacity_reservation(
                compute_client=compute_client,
                instance_id=target.instance_id,
                capacity_reservation_id=target.target_capacity_reservation_id,
                dry_run=args.dry_run,
                replace_existing=args.replace_existing,
            )
        except Exception as exc:  # noqa: BLE001 - keep per-node failures visible and continue only if requested.
            result = f"error:{type(exc).__name__}:{exc}"
            if not args.continue_on_error:
                stopped_early = True

        result_type = result.split(":", 1)[0]
        summary[result_type] = summary.get(result_type, 0) + 1
        if result == "would-update":
            dry_run_additions[target.target_capacity_reservation_id] = (
                dry_run_additions.get(target.target_capacity_reservation_id, 0) + 1
            )
        print(format_result(target, result))
        if stopped_early:
            break

    print("\nSummary:")
    for key in sorted(summary):
        print(f"  {key}: {summary[key]}")

    if args.dry_run:
        print_dry_run_additions(dry_run_additions, partial=stopped_early)

    return 0 if "error" not in summary else 1


def format_result(target: NodeTarget, result: str) -> str:
    name = target.name or "-"
    ad = target.availability_domain or "-"
    state = target.lifecycle_state or "-"
    return (
        f"{result:45} instance={target.instance_id} "
        f"name={name} node_pool={target.node_pool_id} ad={ad} state={state} "
        f"reservation={target.target_capacity_reservation_id}"
    )


def print_dry_run_additions(additions_by_reservation: dict[str, int], *, partial: bool = False) -> None:
    heading = "Dry-run additions by capacity reservation"
    if partial:
        heading += " (partial; processing stopped after an error)"
    print(f"\n{heading}:")
    for reservation_id in sorted(additions_by_reservation):
        print(f"  {reservation_id}: {additions_by_reservation[reservation_id]}")
    print(f"  Total: {sum(additions_by_reservation.values())}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Add OKE node backing compute instances to OCI compute capacity reservations."
    )
    parser.add_argument(
        "--node-pool-id",
        action="append",
        dest="node_pool_ids",
        metavar="NODE_POOL_ID",
        required=True,
        help="OKE node pool OCID. Repeat to scan multiple node pools in one run.",
    )
    parser.add_argument(
        "--capacity-reservation-id",
        help="Capacity reservation OCID to use for all nodes. Suitable for single-AD node pools.",
    )
    parser.add_argument(
        "--ad-reservation",
        action="append",
        help="AD-specific mapping in AD=CAPACITY_RESERVATION_OCID form. Repeat for multi-AD node pools.",
    )
    parser.add_argument(
        "--ad-reservation-file",
        help='JSON file containing {"AD name": "capacity reservation OCID"} mappings.',
    )
    parser.add_argument("--config-file", default=oci.config.DEFAULT_LOCATION, help="OCI config file path.")
    parser.add_argument("--profile", default=oci.config.DEFAULT_PROFILE, help="OCI config profile.")
    parser.add_argument("--region", help="Override OCI region.")
    parser.add_argument("--instance-principal", action="store_true", help="Use instance principal auth.")
    parser.add_argument("--include-inactive-nodes", action="store_true", help="Include non-ACTIVE OKE nodes.")
    parser.add_argument(
        "--replace-existing",
        action="store_true",
        help="Move instances already assigned to a different capacity reservation.",
    )
    parser.add_argument("--continue-on-error", action="store_true", help="Continue processing after per-node errors.")
    parser.add_argument("--dry-run", action="store_true", help="Show actions without updating instances.")
    return parser


def main() -> int:
    parser = build_parser()
    try:
        return run(parser.parse_args())
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
