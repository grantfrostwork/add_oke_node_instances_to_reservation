from __future__ import annotations

import io
import unittest
from contextlib import redirect_stdout
from types import SimpleNamespace
from unittest.mock import patch

import add_nodes_to_capacity_reservation as subject


class FakeContainerEngineClient:
    def __init__(self, pools: dict[str, list[SimpleNamespace]]) -> None:
        self.pools = pools
        self.requested_pool_ids: list[str] = []

    def get_node_pool(self, node_pool_id: str) -> SimpleNamespace:
        self.requested_pool_ids.append(node_pool_id)
        return SimpleNamespace(data=SimpleNamespace(nodes=self.pools[node_pool_id]))


class FakeComputeClient:
    def __init__(self, current_reservations: dict[str, str | None]) -> None:
        self.current_reservations = current_reservations
        self.update_calls: list[tuple[str, object]] = []

    def get_instance(self, instance_id: str) -> SimpleNamespace:
        return SimpleNamespace(
            data=SimpleNamespace(capacity_reservation_id=self.current_reservations[instance_id])
        )

    def update_instance(self, *, instance_id: str, update_instance_details: object) -> None:
        self.update_calls.append((instance_id, update_instance_details))


def node(instance_id: str, name: str, availability_domain: str) -> SimpleNamespace:
    return SimpleNamespace(
        id=instance_id,
        name=name,
        availability_domain=availability_domain,
        lifecycle_state="ACTIVE",
    )


class MultiNodePoolTests(unittest.TestCase):
    def test_parser_accepts_one_or_more_node_pool_flags(self) -> None:
        parser = subject.build_parser()

        single = parser.parse_args(
            ["--node-pool-id", "pool-1", "--capacity-reservation-id", "reservation-1"]
        )
        multiple = parser.parse_args(
            [
                "--node-pool-id",
                "pool-1",
                "--node-pool-id",
                "pool-2",
                "--capacity-reservation-id",
                "reservation-1",
            ]
        )

        self.assertEqual(single.node_pool_ids, ["pool-1"])
        self.assertEqual(multiple.node_pool_ids, ["pool-1", "pool-2"])

    def test_dry_run_scans_unique_pools_and_tallies_by_reservation(self) -> None:
        ce_client = FakeContainerEngineClient(
            {
                "pool-1": [
                    node("instance-1", "worker-1", "AD-1"),
                    node("instance-2", "worker-2", "AD-2"),
                ],
                "pool-2": [
                    node("instance-3", "worker-3", "AD-1"),
                    node("instance-4", "worker-4", "AD-2"),
                ],
            }
        )
        compute_client = FakeComputeClient(
            {
                "instance-1": None,
                "instance-2": "reservation-2",
                "instance-3": "some-other-reservation",
                "instance-4": None,
            }
        )
        args = subject.build_parser().parse_args(
            [
                "--node-pool-id",
                "pool-1",
                "--node-pool-id",
                "pool-2",
                "--node-pool-id",
                "pool-1",
                "--ad-reservation",
                "AD-1=reservation-1",
                "--ad-reservation",
                "AD-2=reservation-2",
                "--ad-reservation",
                "AD-3=reservation-3",
                "--dry-run",
            ]
        )

        output = io.StringIO()
        with patch.object(subject, "build_oci_clients", return_value=(ce_client, compute_client)):
            with redirect_stdout(output):
                exit_code = subject.run(args)

        rendered = output.getvalue()
        self.assertEqual(exit_code, 0)
        self.assertEqual(ce_client.requested_pool_ids, ["pool-1", "pool-2"])
        self.assertEqual(compute_client.update_calls, [])
        self.assertIn("node_pool=pool-1", rendered)
        self.assertIn("node_pool=pool-2", rendered)
        self.assertIn("would-update: 2", rendered)
        self.assertIn("already-in-target: 1", rendered)
        self.assertIn("skipped-existing-reservation: 1", rendered)
        self.assertIn("reservation-1: 1", rendered)
        self.assertIn("reservation-2: 1", rendered)
        self.assertIn("reservation-3: 0", rendered)
        self.assertIn("Total: 2", rendered)

    def test_apply_updates_instances_from_all_pools(self) -> None:
        ce_client = FakeContainerEngineClient(
            {
                "pool-1": [node("instance-1", "worker-1", "AD-1")],
                "pool-2": [node("instance-2", "worker-2", "AD-1")],
            }
        )
        compute_client = FakeComputeClient({"instance-1": None, "instance-2": None})
        args = subject.build_parser().parse_args(
            [
                "--node-pool-id",
                "pool-1",
                "--node-pool-id",
                "pool-2",
                "--capacity-reservation-id",
                "reservation-1",
            ]
        )

        with patch.object(subject, "build_oci_clients", return_value=(ce_client, compute_client)):
            with redirect_stdout(io.StringIO()):
                exit_code = subject.run(args)

        self.assertEqual(exit_code, 0)
        self.assertEqual([call[0] for call in compute_client.update_calls], ["instance-1", "instance-2"])


if __name__ == "__main__":
    unittest.main()
