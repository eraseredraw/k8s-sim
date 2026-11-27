"""Scheduler: bind Pending pods to nodes, honouring allocatable resources.

Simplified first-fit: pick the Ready node with the most free millicores
that still fits the pod's requests (best-fit-ish bin packing).
"""
from __future__ import annotations

from typing import Any

from .resources import pod_requests


def _free(node: dict[str, Any]) -> tuple[int, int]:
    """Free (millicores, Mi) on a node."""
    return (node["allocatableCpuMillicores"] - node["usedCpuMillicores"],
            node["allocatableMemoryMi"] - node["usedMemoryMi"])


def schedule_pod(state: dict[str, Any], pod: dict[str, Any]) -> str | None:
    """Try to bind a pod. Returns node name, or None if unschedulable."""
    cpu, mem = pod_requests(pod["spec"])
    candidates = []
    for node in state["nodes"]:
        if node["status"] != "Ready" or node["roles"] == "control-plane":
            continue
        free_cpu, free_mem = _free(node)
        if free_cpu >= cpu and free_mem >= mem:
            candidates.append((free_cpu, node))
    if not candidates:
        return None
    # most free CPU wins
    candidates.sort(key=lambda pair: -pair[0])
    node = candidates[0][1]
    bind(state, pod, node["name"])
    return node["name"]


def bind(state: dict[str, Any], pod: dict[str, Any], node_name: str) -> None:
    """Record the binding and consume the node's allocatable budget."""
    cpu, mem = pod_requests(pod["spec"])
    node = next(n for n in state["nodes"] if n["name"] == node_name)
    node["usedCpuMillicores"] += cpu
    node["usedMemoryMi"] += mem
    st = pod["status"]
    st["node"] = node_name
    st["pod_ip"] = None  # assigned on start
    st["scheduled_at"] = st["created_at"] + 1.0
    st["conditions"]["PodScheduled"] = "True"


def release(state: dict[str, Any], pod: dict[str, Any]) -> None:
    """Give back resources when a pod dies permanently."""
    node_name = pod["status"].get("node")
    if not node_name:
        return
    node = next((n for n in state["nodes"] if n["name"] == node_name), None)
    if node is None:
        return
    cpu, mem = pod_requests(pod["spec"])
    node["usedCpuMillicores"] = max(0, node["usedCpuMillicores"] - cpu)
    node["usedMemoryMi"] = max(0, node["usedMemoryMi"] - mem)
