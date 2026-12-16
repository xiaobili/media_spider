"""Path dependency graph for changeset operation apply and undo scheduling."""

from __future__ import annotations

import itertools
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Literal

from app.core.paths import InvalidPathError
from app.domain.enums import OpKind
from app.domain.target import TargetContext, TargetKey, normalize_target_context

_MOVE_KINDS = {OpKind.RENAME.value, OpKind.MOVE.value}
_TARGET_KINDS = {kind.value for kind in OpKind}


@dataclass(frozen=True, slots=True)
class Node:
    id: str
    kind: str
    item_id: str | None
    source: TargetKey | None
    target: TargetKey | None
    order: int


class DependencyError(Exception):
    """Raised when operation dependencies form a cycle or reference missing nodes."""

    def __init__(
        self,
        operation_ids: Iterable[str] | str,
        message: str | None = None,
    ) -> None:
        ids = (
            (operation_ids,)
            if isinstance(operation_ids, str)
            else tuple(operation_ids)
        )
        self.operation_ids = tuple(sorted(set(ids)))
        detail = ", ".join(self.operation_ids)
        super().__init__(message or f"操作依赖无法满足: {detail}")


def _operation_field(operation: Any, name: str) -> Any:
    if isinstance(operation, Mapping):
        return operation.get(name)
    return getattr(operation, name, None)


def _operation_payload(operation: Any) -> Mapping[str, Any]:
    for name in ("payload", "payload_json"):
        value = _operation_field(operation, name)
        if isinstance(value, Mapping):
            return value
        model_dump = getattr(value, "model_dump", None)
        if callable(model_dump):
            dumped = model_dump()
            if isinstance(dumped, Mapping):
                return dumped
    return {}


def _context_field(payload: Mapping[str, Any], primary: str, fallback: str) -> Any:
    raw = payload.get(primary)
    if raw is None:
        raw = payload.get(fallback)
    return raw


def _kind_value(raw: Any) -> str:
    value = getattr(raw, "value", raw)
    return value if isinstance(value, str) else str(value) if value is not None else ""


def _build_key(context: TargetContext, path: Any) -> TargetKey | None:
    if not isinstance(path, str) or not path:
        return None
    try:
        return TargetKey.build(context, path)
    except InvalidPathError:
        return None


def dependency_node(
    operation: Any,
    index: int,
    default_context: TargetContext,
) -> Node:
    """Build a scheduler node for a ``ChangeOp`` or ``OperationDraft``."""
    raw_id = _operation_field(operation, "id")
    op_id = raw_id if isinstance(raw_id, str) and raw_id else f"op:{index}"
    kind = _kind_value(_operation_field(operation, "kind"))
    raw_item_id = _operation_field(operation, "item_id")
    item_id = raw_item_id if isinstance(raw_item_id, str) else None
    payload = _operation_payload(operation)

    source: TargetKey | None = None
    if kind in _MOVE_KINDS:
        source_context = normalize_target_context(
            _context_field(payload, "source", "target"), default_context
        )
        source = _build_key(source_context, _operation_field(operation, "source_path"))

    target: TargetKey | None = None
    if kind in _TARGET_KINDS:
        target_context = normalize_target_context(
            _context_field(payload, "target", "source"), default_context
        )
        target = _build_key(target_context, _operation_field(operation, "target_path"))

    return Node(
        id=op_id,
        kind=kind,
        item_id=item_id,
        source=source,
        target=target,
        order=index,
    )


class OperationGraph:
    """Acyclic dependency graph keyed by operation id."""

    def __init__(
        self,
        dependencies: Mapping[str, Iterable[str]],
        *,
        node_order: Mapping[str, int] | None = None,
    ) -> None:
        deps: dict[str, frozenset[str]] = {
            str(op_id): frozenset(str(pred) for pred in predecessors)
            for op_id, predecessors in dependencies.items()
        }
        missing = sorted(
            {pred for predecessors in deps.values() for pred in predecessors} - deps.keys()
        )
        if missing:
            raise DependencyError(missing)

        self._orders: dict[str, int] = {}
        for index, op_id in enumerate(deps):
            order = node_order.get(op_id) if node_order is not None else None
            self._orders[op_id] = order if order is not None else index

        self._dependencies = deps
        self.dependencies: Mapping[str, frozenset[str]] = MappingProxyType(deps)

        reverse: dict[str, set[str]] = {op_id: set() for op_id in deps}
        for op_id, predecessors in deps.items():
            for predecessor in predecessors:
                reverse[predecessor].add(op_id)
        self._dependents = {
            op_id: frozenset(children) for op_id, children in reverse.items()
        }

        self._forward_layers = self._layers_for(deps)
        reverse_deps = {
            op_id: self._dependents[op_id] for op_id in deps
        }
        self._reverse_layers = self._layers_for(reverse_deps)

    def _sort_key(self, op_id: str) -> tuple[int, str]:
        return (self._orders.get(op_id, 0), op_id)

    def _layers_for(
        self, dependencies: Mapping[str, frozenset[str]]
    ) -> list[list[str]]:
        indegree = {op_id: len(preds) for op_id, preds in dependencies.items()}
        children: dict[str, set[str]] = {op_id: set() for op_id in dependencies}
        for op_id, predecessors in dependencies.items():
            for predecessor in predecessors:
                children[predecessor].add(op_id)

        ready = [op_id for op_id, count in indegree.items() if count == 0]
        layers: list[list[str]] = []
        while ready:
            layer = sorted(ready, key=self._sort_key)
            layers.append(layer)
            next_ready: list[str] = []
            for op_id in layer:
                for child in sorted(children[op_id], key=self._sort_key):
                    indegree[child] -= 1
                    if indegree[child] == 0:
                        next_ready.append(child)
            ready = next_ready

        remaining = sorted(
            op_id for op_id, count in indegree.items() if count > 0
        )
        if remaining:
            raise DependencyError(remaining)
        return layers

    def layers(self, *, reverse: bool = False) -> list[list[str]]:
        source = self._reverse_layers if reverse else self._forward_layers
        return [list(layer) for layer in source]

    def dependents(self, op_id: str) -> frozenset[str]:
        if op_id not in self._dependents:
            raise DependencyError((op_id,))
        return self._dependents[op_id]

    def expand_selection(
        self,
        selected_ids: Iterable[str],
        *,
        action: Literal["apply", "undo"],
    ) -> list[str]:
        selected = list(selected_ids)
        unknown = sorted({op_id for op_id in selected if op_id not in self._dependencies})
        if unknown:
            raise DependencyError(unknown)
        if action == "apply":
            neighbors: Mapping[str, frozenset[str]] = self._dependencies
            ordered_layers = self._forward_layers
        elif action == "undo":
            neighbors = self._dependents
            ordered_layers = self._reverse_layers
        else:
            raise ValueError(f"unsupported action: {action}")

        closure = set(selected)
        stack = list(selected)
        while stack:
            current = stack.pop()
            for neighbor in neighbors[current]:
                if neighbor not in closure:
                    closure.add(neighbor)
                    stack.append(neighbor)

        return [
            op_id
            for layer in ordered_layers
            for op_id in layer
            if op_id in closure
        ]


def build_operation_graph(nodes: Sequence[Node]) -> OperationGraph:
    """Build the path dependency DAG from operation nodes."""
    ordered = list(nodes)
    ids = [node.id for node in ordered]
    duplicates = sorted({op_id for op_id in ids if ids.count(op_id) > 1})
    if duplicates:
        raise DependencyError(duplicates)

    edges: set[tuple[str, str]] = set()

    def add_edge(before: str, after: str) -> None:
        if before != after:
            edges.add((before, after))

    # 1. A mkdir precedes every operation whose target lives under that directory.
    for mkdir_node in ordered:
        if mkdir_node.kind != OpKind.MKDIR.value or mkdir_node.target is None:
            continue
        directory = mkdir_node.target
        prefix = directory.path.rstrip("/") + "/"
        for other in ordered:
            if other.id == mkdir_node.id or other.target is None:
                continue
            candidate = other.target
            if (
                candidate.endpoint_id != directory.endpoint_id
                or candidate.target_root != directory.target_root
            ):
                continue
            if candidate.path == directory.path:
                if other.kind != OpKind.MKDIR.value:
                    add_edge(mkdir_node.id, other.id)
            elif candidate.path.startswith(prefix):
                add_edge(mkdir_node.id, other.id)

    # 2. Relationships between a released source path and targets on that path.
    movers = [
        node for node in ordered if node.kind in _MOVE_KINDS and node.source is not None
    ]
    targets = [node for node in ordered if node.target is not None]
    for mover in movers:
        source_key = mover.source
        assert source_key is not None
        for occupant in targets:
            if occupant.id == mover.id or occupant.target != source_key:
                continue
            if occupant.kind in _MOVE_KINDS:
                # Chain move: the operation producing the path runs before the
                # operation that moves it onward.
                add_edge(occupant.id, mover.id)
            else:
                # Writer/upload/mkdir after a move vacates the path.
                add_edge(mover.id, occupant.id)

    # 3. Serialize occupations of the same target key by their original order.
    groups: dict[TargetKey, list[Node]] = {}
    for node in ordered:
        if node.target is not None and node.kind != OpKind.MKDIR.value:
            groups.setdefault(node.target, []).append(node)
    for group in groups.values():
        ordered_group = sorted(group, key=lambda item_node: (item_node.order, item_node.id))
        for previous, current in itertools.pairwise(ordered_group):
            add_edge(previous.id, current.id)

    # 4. Preserve planner order within each media item as a fallback edge.
    item_groups: dict[str, list[Node]] = {}
    for node in ordered:
        if node.item_id is not None:
            item_groups.setdefault(node.item_id, []).append(node)
    for group in item_groups.values():
        ordered_group = sorted(group, key=lambda item_node: (item_node.order, item_node.id))
        for previous, current in itertools.pairwise(ordered_group):
            add_edge(previous.id, current.id)

    dependencies: dict[str, set[str]] = {node.id: set() for node in ordered}
    for before, after in edges:
        dependencies[after].add(before)

    return OperationGraph(
        {op_id: frozenset(preds) for op_id, preds in dependencies.items()},
        node_order={node.id: node.order for node in ordered},
    )
