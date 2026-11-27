"""Event generation: Normal/Warning events like the real API server.

Events live in state["events"], newest appended, capped at MAX_EVENTS
(the real cluster prunes old events too).
"""
from __future__ import annotations

from typing import Any

from .resources import now

MAX_EVENTS = 500


def add_event(
    state: dict[str, Any],
    namespace: str,
    involved_object: str,
    kind: str,
    etype: str,
    reason: str,
    message: str,
    source: str,
) -> None:
    """Append one event. etype is 'Normal' or 'Warning'."""
    state.setdefault("events", []).append({
        "namespace": namespace,
        "involved_object": involved_object,
        "kind": kind,
        "type": etype,
        "reason": reason,
        "message": message,
        "source": source,
        "first_seen": now(),
        "last_seen": now(),
        "count": 1,
    })
    if len(state["events"]) > MAX_EVENTS:
        del state["events"][: len(state["events"]) - MAX_EVENTS]


def events_for(state: dict[str, Any], namespace: str, name: str) -> list[dict[str, Any]]:
    """All events involving one object, oldest first."""
    return [e for e in state["events"]
            if e["namespace"] == namespace and e["involved_object"] == name]


# ---------- canned lifecycle events ----------

def scheduled(state: dict[str, Any], ns: str, pod: str, node: str) -> None:
    add_event(state, ns, pod, "Pod", "Normal", "Scheduled",
              f"Successfully assigned {ns}/{pod} to {node}", "default-scheduler")


def failed_scheduling(state: dict[str, Any], ns: str, pod: str, reason: str) -> None:
    add_event(state, ns, pod, "Pod", "Warning", "FailedScheduling",
              f"{reason}", "default-scheduler")


def pulling(state: dict[str, Any], ns: str, pod: str, image: str) -> None:
    add_event(state, ns, pod, "Pod", "Normal", "Pulling",
              f'Pulling image "{image}"', "kubelet")


def pulled(state: dict[str, Any], ns: str, pod: str, image: str) -> None:
    add_event(state, ns, pod, "Pod", "Normal", "Pulled",
              f'Successfully pulled image "{image}"', "kubelet")


def created(state: dict[str, Any], ns: str, pod: str, container: str) -> None:
    add_event(state, ns, pod, "Pod", "Normal", "Created",
              f"Created container {container}", "kubelet")


def started(state: dict[str, Any], ns: str, pod: str, container: str) -> None:
    add_event(state, ns, pod, "Pod", "Normal", "Started",
              f"Started container {container}", "kubelet")


def back_off(state: dict[str, Any], ns: str, pod: str, container: str) -> None:
    add_event(state, ns, pod, "Pod", "Warning", "BackOff",
              f"Back-off restarting failed container {container}", "kubelet")


def oom_killed(state: dict[str, Any], ns: str, pod: str, container: str) -> None:
    add_event(state, ns, pod, "Pod", "Warning", "OOMKilled",
              f"Container {container} exceeded memory limit and was killed "
              "(exit code 137)", "kubelet")


def unhealthy_probe(state: dict[str, Any], ns: str, pod: str, container: str) -> None:
    add_event(state, ns, pod, "Pod", "Warning", "Unhealthy",
              f"Readiness probe failed for container {container}", "kubelet")


def created_resource(state: dict[str, Any], ns: str, name: str, kind: str) -> None:
    add_event(state, ns, name, kind, "Normal", "Created",
              f"{kind} {ns}/{name} created via apply", "kctl")


def deleted_resource(state: dict[str, Any], ns: str, name: str, kind: str) -> None:
    add_event(state, ns, name, kind, "Normal", "Deleted",
              f"{kind} {ns}/{name} deleted", "kctl")
