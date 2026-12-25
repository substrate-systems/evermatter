"""Tests for D9 capacity publication (task 3.8).

D9 amendment (M8): capacity comes from Kubernetes -- a node's CSINode
allocatable count for the configured CSI driver, and its attached
VolumeAttachments -- never a Hetzner server id string-matched against the
chart's `nodeName`, and never a hardcoded chart constant for the limit.
"""

from __future__ import annotations

from cellctl.capacity import CapacityConfig, admits_new_cell, compute_node_capacity


def test_cell_slots_subtracts_headroom_and_non_cell_attachments() -> None:
    capacity = compute_node_capacity(
        allocatable=10,
        attachments_used=3,
        non_cell_attachments=1,
        config=CapacityConfig(headroom=2),
    )
    assert capacity.attachments_used == 3
    assert capacity.cell_slots == 10 - 2 - 1
    assert capacity.limit_known is True


def test_no_allocatable_and_no_fallback_publishes_zero_slots_but_known_false() -> None:
    # M8: "nothing is admitted to a node whose limit is unknown" -- this is
    # the local-rehearsal-without-Hetzner-CSI case with no fallback set.
    capacity = compute_node_capacity(
        allocatable=None,
        attachments_used=0,
        non_cell_attachments=0,
        config=CapacityConfig(attachments_limit_fallback=None),
    )
    assert capacity.cell_slots == 0
    assert capacity.limit_known is False


def test_fallback_limit_is_used_when_the_node_has_no_allocatable_count() -> None:
    # The local rehearsal runs without Hetzner CSI at all.
    capacity = compute_node_capacity(
        allocatable=None,
        attachments_used=1,
        non_cell_attachments=0,
        config=CapacityConfig(attachments_limit_fallback=8, headroom=1),
    )
    assert capacity.cell_slots == 8 - 1 - 0
    assert capacity.limit_known is True


def test_node_is_full_denies_admission() -> None:
    assert admits_new_cell(non_deleted_cell_count=5, cell_slots_by_node={"node-1": 5}) is False
    assert admits_new_cell(non_deleted_cell_count=4, cell_slots_by_node={"node-1": 5}) is True


def test_admission_sums_slots_across_every_node() -> None:
    assert (
        admits_new_cell(non_deleted_cell_count=9, cell_slots_by_node={"node-1": 5, "node-2": 5})
        is True
    )


def test_shared_capacity_is_absolute_and_charges_pending_and_excess_reservations() -> None:
    from dataclasses import replace
    from decimal import Decimal

    from cellctl.capacity import (
        AttachmentReservation,
        CapacityObservation,
        NodeObservation,
        PodReservation,
        SharedWorkerPolicy,
        compute_shared_capacity,
    )
    from cellctl.manifests import ResourceSettings

    policy = SharedWorkerPolicy(mode="all-shared", profile="qualified-test", topology_key="topology.kubernetes.io/zone",
                                topology_value="test-zone", occupancy=6,
                                resources=ResourceSettings(cpu_request="1", memory_request="2Gi"),
                                reserve_cpu="500m", reserve_memory="1Gi")
    node = NodeObservation(name="worker", attachment_limit=16, cpu=Decimal(4), memory=Decimal(8 * 1024**3),
                           labels={"exomem.io/shared-profile": policy.profile, policy.topology_key: policy.topology_value},
                           ready=True, schedulable=True, pressure=False, taints=(("exomem.io/shared-profile", policy.profile, "NoSchedule"),))
    committed = frozenset({"aaaaaaaaaaaaaaaa", "bbbbbbbbbbbbbbbb"})
    # Ordinary committed running and unscheduled Pending cells are already in
    # admission's count. Only their demand beyond a footprint is additional.
    pods = (PodReservation(node="worker", cell_id="aaaaaaaaaaaaaaaa", cpu=Decimal(1), memory=Decimal(2 * 1024**3)),
            PodReservation(node=None, cell_id="bbbbbbbbbbbbbbbb", cpu=Decimal(1), memory=Decimal(2 * 1024**3)),
            PodReservation(node="worker", cell_id=None, cpu=Decimal("0.5"), memory=Decimal(1024**3)))
    observation = CapacityObservation(nodes={"worker": node}, pods=pods)
    assert compute_shared_capacity(observation, policy=policy, config=CapacityConfig(), committed=committed)["worker"].cell_slots == 3
    extra = PodReservation(node="worker", cell_id="aaaaaaaaaaaaaaaa", cpu=Decimal(1), memory=Decimal(2 * 1024**3))
    assert compute_shared_capacity(replace(observation, pods=pods + (extra,)), policy=policy, config=CapacityConfig(), committed=committed)["worker"].cell_slots == 2
    orphan = replace(extra, cell_id="cccccccccccccccc")
    assert compute_shared_capacity(replace(observation, pods=pods + (orphan,)), policy=policy, config=CapacityConfig(), committed=committed)["worker"].cell_slots == 2
    for bad in (replace(node, ready=False), replace(node, pressure=True), replace(node, schedulable=False),
                replace(node, labels={}), replace(node, taints=()), replace(node, taints=(("other", "", "NoSchedule"),))):
        assert compute_shared_capacity(replace(observation, nodes={"worker": bad}), policy=policy, config=CapacityConfig(), committed=committed)["worker"].cell_slots == 0
    attached = AttachmentReservation(node="worker", volume="cell-pv", cell_id="aaaaaaaaaaaaaaaa")
    attachment_bound = replace(observation, nodes={"worker": replace(node, attachment_limit=2)},
                               attachments=(attached, attached))
    assert compute_shared_capacity(attachment_bound, policy=policy, config=CapacityConfig(), committed=committed)["worker"].cell_slots == 2
    orphan_volume = AttachmentReservation(node="worker", volume="orphan-pv", cell_id=None)
    assert compute_shared_capacity(replace(attachment_bound, attachments=(attached, orphan_volume)),
                                   policy=policy, config=CapacityConfig(), committed=committed)["worker"].cell_slots == 1
    # Adding a second profile worker must not silently advertise unqualified packing.
    assert all(value.cell_slots == 0 for value in compute_shared_capacity(
        replace(observation, nodes={"worker": node, "second": replace(node, name="second")}),
        policy=policy, config=CapacityConfig(), committed=committed).values())
    assert compute_shared_capacity(observation, policy=policy, config=CapacityConfig(), committed=committed)["worker"].cell_slots == 3


GIB = 1024**3
MIB = 1024**2


def _published(pods, *, cpu="4", memory=8 * GIB, slots=11, committed=("a", "b", "c", "d", "e"), pod_limit=None) -> int:
    from decimal import Decimal

    from cellctl.capacity import (
        CapacityObservation,
        NodeCapacity,
        NodeObservation,
        limit_to_schedulable,
    )
    from cellctl.manifests import ResourceSettings

    observation = CapacityObservation(
        nodes={"node-1": NodeObservation(name="node-1", cpu=Decimal(cpu), memory=Decimal(memory), pods=pod_limit)}, pods=tuple(pods))
    return limit_to_schedulable(
        {"node-1": NodeCapacity(cell_slots=slots, attachments_used=5, limit_known=True)}, observation,
        committed=frozenset(committed), resources=ResourceSettings(cpu_request="125m", memory_request="1Gi"),
        reserve=(Decimal("0.1"), Decimal(256 * MIB), Decimal(1)))["node-1"].cell_slots


def _pod(cell_id, memory, *, cpu="0.125", node="node-1", job=False, candidates=None):
    from decimal import Decimal

    from cellctl.capacity import PodReservation

    return PodReservation(node=node, cell_id=cell_id, cpu=Decimal(cpu), memory=Decimal(memory), job=job, candidates=candidates)


def test_free_disks_offer_no_place_that_memory_cannot_hold() -> None:
    # Six disks are free, but the five cells and the platform leave no room for a sixth cell's request.
    cells = [_pod(cell, GIB) for cell in "abcde"]
    assert _published([*cells, _pod(None, 2 * GIB)]) == 5
    # What a cell requests above the ordinary size takes room from the others.
    assert _published([_pod("a", 2 * GIB), *cells[1:]]) == 6
    # Where memory is ample, the disks stay the limit.
    assert _published([*cells, _pod(None, 2 * GIB)], memory=64 * GIB) == 11


def test_places_follow_cpu_when_it_is_the_scarce_resource() -> None:
    assert _published([_pod(None, 0, cpu="3")], memory=64 * GIB) == 7


def test_places_do_not_move_while_a_cell_backs_up_or_is_stopped() -> None:
    # A count that moved with each backup would refuse an invitation already sent.
    cells = [_pod(cell, GIB) for cell in "abcde"]
    idle = _published([*cells, _pod(None, GIB)])
    beside = [*cells, _pod(None, GIB), _pod("a", 256 * MIB, cpu="0.1", job=True)]
    instead = [*cells[1:], _pod(None, GIB), _pod("a", 256 * MIB, cpu="0.1", job=True)]
    assert idle == _published(beside) == _published(instead) == _published([*cells[1:], _pod(None, GIB)]) == 6


def test_a_pod_that_waits_for_a_node_and_an_uncommitted_cell_take_room() -> None:
    assert _published([_pod(None, 2 * GIB, node=None), _pod("gone", GIB), _pod(None, 9 * GIB, node="node-2")]) == 4


def test_a_pod_that_this_node_can_never_take_closes_nothing() -> None:
    elsewhere = _pod(None, 2 * GIB, node=None, candidates=frozenset({"node-2"}))
    too_large = _pod(None, 64 * GIB, node=None)
    assert _published([elsewhere, too_large]) == _published([]) == 7


def test_a_full_node_keeps_the_places_of_the_cells_it_holds() -> None:
    # Below them it would hide free places of another node, because admission compares sums.
    cells = [_pod(cell, GIB) for cell in "abcde"]
    assert _published([*cells, _pod(None, 3 * GIB)]) == 5


def test_the_kubelet_pod_limit_counts_too() -> None:
    from decimal import Decimal

    cells = [_pod(cell, GIB) for cell in "abcde"]
    assert _published([*cells, _pod(None, 0)], memory=64 * GIB, cpu="64", pod_limit=Decimal(10)) == 8


def test_a_cell_that_asks_for_no_cpu_is_not_limited_by_it() -> None:
    from decimal import Decimal

    from cellctl import capacity
    from cellctl.capacity import NodeObservation
    from cellctl.manifests import ResourceSettings

    node = NodeObservation(name="node-1", cpu=Decimal(1), memory=Decimal(8 * GIB))
    count = capacity.schedulable_cells(
        node, pods=(), committed=frozenset(), reserve=(Decimal(0), Decimal(0), Decimal(0)),
        resources=ResourceSettings(cpu_request="0", cpu_limit="1", memory_request="1Gi", memory_limit="2Gi"))
    assert count == 8


def test_a_node_whose_resources_were_not_observed_offers_nothing() -> None:
    from decimal import Decimal

    from cellctl.capacity import CapacityObservation, NodeCapacity, limit_to_schedulable
    from cellctl.manifests import ResourceSettings

    limited = limit_to_schedulable(
        {"node-1": NodeCapacity(cell_slots=9, attachments_used=2, limit_known=True)}, CapacityObservation(),
        committed=frozenset(), resources=ResourceSettings(), reserve=(Decimal(0), Decimal(0), Decimal(0)))
    assert limited == {"node-1": NodeCapacity(cell_slots=0, attachments_used=2, limit_known=False)}
