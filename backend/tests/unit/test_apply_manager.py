import asyncio

import pytest
from app.pipeline.executor import ChangesetExecutor, WriteCoordinator


async def test_library_semaphore_is_shared_and_capacity_limited() -> None:
    coordinator = WriteCoordinator()
    semaphore = coordinator.library_semaphore("lib_1", 2)
    assert coordinator.library_semaphore("lib_1", 8) is semaphore

    active = 0
    peak = 0
    guard = asyncio.Lock()

    async def work() -> None:
        nonlocal active, peak
        async with semaphore:
            async with guard:
                active += 1
                peak = max(peak, active)
            await asyncio.sleep(0.01)
            async with guard:
                active -= 1

    await asyncio.gather(*(work() for _ in range(5)))

    assert peak == 2


async def test_endpoint_semaphore_is_separate_from_library() -> None:
    coordinator = WriteCoordinator()

    library = coordinator.library_semaphore("lib_1", 4)
    endpoint = coordinator.endpoint_semaphore("ep_1", 2)

    assert library is not endpoint
    assert coordinator.endpoint_semaphore("ep_1", 9) is endpoint


def test_group_operations_orders_mkdir_before_moves() -> None:
    from app.db.models import ChangeOp

    def op(identifier: str, kind: str, item_id: str = "item_1") -> ChangeOp:
        return ChangeOp(
            id=identifier, changeset_id="cs_1", item_id=item_id, kind=kind, status="pending"
        )

    groups = ChangesetExecutor._group_operations(
        [op("op_move", "move"), op("op_mkdir", "mkdir")], reverse=False
    )

    assert [[item.kind for item in group] for group in groups] == [["mkdir", "move"]]


def test_group_operations_reverse_for_undo() -> None:
    from app.db.models import ChangeOp

    def op(identifier: str, kind: str) -> ChangeOp:
        return ChangeOp(
            id=identifier, changeset_id="cs_1", item_id="item_1", kind=kind, status="applied"
        )

    groups = ChangesetExecutor._group_operations(
        [op("op_mkdir", "mkdir"), op("op_move", "move")], reverse=True
    )

    assert [[item.kind for item in group] for group in groups] == [["move", "mkdir"]]


@pytest.mark.parametrize("reverse", [False, True])
def test_group_operations_groups_by_item(reverse: bool) -> None:
    from app.db.models import ChangeOp

    def op(identifier: str, item_id: str) -> ChangeOp:
        return ChangeOp(
            id=identifier,
            changeset_id="cs_1",
            item_id=item_id,
            kind="move",
            status="pending",
        )

    groups = ChangesetExecutor._group_operations(
        [op("op_a1", "item_a"), op("op_b1", "item_b"), op("op_a2", "item_a")],
        reverse=reverse,
    )

    assert sorted(len(group) for group in groups) == [1, 2]
