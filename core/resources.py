"""Resource model helpers: parsing, factories, formatting.

Resources are plain dicts (JSON-friendly), shaped loosely after the real
k8s API objects. Helper functions in this module parse quantities,
create pods from specs and format values for CLI output.
"""
from __future__ import annotations

import hashlib
import random
import re
import time
from typing import Any

# Phase -> color mapping used by every table renderer
PHASE_COLORS: dict[str, str] = {
    "Running": "green",
    "Pending": "yellow",
    "ContainerCreating": "cyan",
    "CrashLoopBackOff": "red",
    "OOMKilled": "bold red",
    "Failed": "red",
    "Succeeded": "blue",
    "Unknown": "magenta",
}

RESOURCE_ALIASES: dict[str, str] = {
    "po": "pods", "pod": "pods",
    "svc": "services", "service": "services",
    "deploy": "deployments", "deployment": "deployments",
    "cm": "configmaps", "configmap": "configmaps",
    "secret": "secrets", "secrets": "secrets",
    "ns": "namespaces", "namespace": "namespaces",
    "no": "nodes", "node": "nodes",
    "ev": "events", "event": "events",
}

KIND_TO_PLURAL: dict[str, str] = {
    "Pod": "pods", "Deployment": "deployments", "Service": "services",
    "ConfigMap": "configmaps", "Secret": "secrets", "Namespace": "namespaces",
}


def now() -> float:
    """Wall-clock epoch seconds (the simulator runs in real time)."""
    return time.time()


def plural(kind: str) -> str:
    """Resolve user input ('po', 'Pod', 'deployments') to plural key."""
    k = kind.lower()
    if k in RESOURCE_ALIASES:
        return RESOURCE_ALIASES[k]
    if k in KIND_TO_PLURAL.values():
        return k
    raise KeyError(f"unknown resource type: {kind}")


def plural_for_kind(kind: str) -> str:
    """Map an API kind (from YAML) to its plural storage key."""
    return KIND_TO_PLURAL[kind]


def parse_cpu_millicores(value: str | int | float | None) -> int:
    """'500m' -> 500, '2' -> 2000, '0.5' -> 500, None -> 100 (default)."""
    if value is None:
        return 100
    s = str(value).strip().lower()
    if s.endswith("m"):
        return int(float(s[:-1]))
    return int(float(s) * 1000)


def parse_memory_mi(value: str | int | float | None) -> int:
    """'128Mi' -> 128, '1Gi' -> 1024, '100M' -> 100 (treated as Mi),
    plain number -> Mi. None -> 64."""
    if value is None:
        return 64
    s = str(value).strip()
    m = re.match(r"^(\d+(?:\.\d+)?)([KMG]i?|M|G)?$", s, re.IGNORECASE)
    if not m:
        return 64
    num = float(m.group(1))
    unit = (m.group(2) or "").lower()
    factor = {"ki": 1 / 1024, "mi": 1, "gi": 1024, "k": 1 / 1024,
              "m": 1, "g": 1024, "": 1}[unit]
    return int(num * factor)


def pod_requests(spec: dict[str, Any]) -> tuple[int, int]:
    """Sum of container requests as (millicores, Mi)."""
    cpu = mem = 0
    for c in spec.get("containers", []):
        res = c.get("resources", {}).get("requests", {})
        cpu += parse_cpu_millicores(res.get("cpu"))
        mem += parse_memory_mi(res.get("memory"))
    return cpu, mem


def pod_limits(spec: dict[str, Any]) -> tuple[int, int]:
    """Sum of container limits as (millicores, Mi)."""
    cpu = mem = 0
    for c in spec.get("containers", []):
        res = c.get("resources", {}).get("limits", {})
        cpu += parse_cpu_millicores(res.get("cpu"))
        mem += parse_memory_mi(res.get("memory"))
    return cpu, mem


def make_pod(
    spec: dict[str, Any],
    name: str,
    namespace: str,
    labels: dict[str, str] | None = None,
    annotations: dict[str, str] | None = None,
    owner: str | None = None,
) -> dict[str, Any]:
    """Create a pod object from a pod spec slice."""
    created = now()
    return {
        "name": name,
        "namespace": namespace,
        "labels": labels or {},
        "annotations": annotations or {},
        "owner": owner,
        "spec": {
            "containers": spec.get("containers", []),
        },
        "status": {
            "phase": "Pending",
            "ready": 0,
            "containers_total": len(spec.get("containers", [])),
            "restarts": 0,
            "node": None,
            "pod_ip": None,
            "created_at": created,
            "scheduled_at": None,
            "started_at": None,
            "next_transition_at": created + 2.0,  # image pull ~2s
            "exit_code": None,
            "transition_mode": "healthy",
            "conditions": {
                "PodScheduled": "False",
                "Initialized": "False",
                "Ready": "False",
                "ContainersReady": "False",
            },
        },
    }


def make_deployment(yaml_obj: dict[str, Any]) -> dict[str, Any]:
    """Create a deployment object from a full YAML manifest."""
    meta = yaml_obj.get("metadata", {})
    spec = yaml_obj.get("spec", {})
    return {
        "name": meta.get("name", "unnamed"),
        "namespace": meta.get("namespace", "default"),
        "labels": meta.get("labels", {}) or {},
        "replicas": int(spec.get("replicas", 1)),
        "selector": spec.get("selector", {}).get("matchLabels", {}),
        "template": spec.get("template", {}).get("spec", {}),
        "created_at": now(),
    }


def make_service(yaml_obj: dict[str, Any], cluster_ip: str) -> dict[str, Any]:
    """Create a service object with an allocated ClusterIP."""
    meta = yaml_obj.get("metadata", {})
    spec = yaml_obj.get("spec", {})
    return {
        "name": meta.get("name", "unnamed"),
        "namespace": meta.get("namespace", "default"),
        "labels": meta.get("labels", {}) or {},
        "selector": spec.get("selector", {}) or {},
        "type": spec.get("type", "ClusterIP"),
        "cluster_ip": cluster_ip,
        "ports": spec.get("ports", []),
        "created_at": now(),
    }


def make_configmap_or_secret(yaml_obj: dict[str, Any], kind: str) -> dict[str, Any]:
    """Store data of a ConfigMap/Secret manifest."""
    meta = yaml_obj.get("metadata", {})
    return {
        "name": meta.get("name", "unnamed"),
        "namespace": meta.get("namespace", "default"),
        "kind": kind,
        "data": yaml_obj.get("data", {}) or {},
        "created_at": now(),
    }


def make_pod_name(deployment_name: str, namespace: str, existing: int) -> str:
    """Replica-style name: web-7d9f4c (hash-derived, stable-ish per run)."""
    seed = f"{deployment_name}-{namespace}-{existing}-{random.random()}"
    h = hashlib.md5(seed.encode()).hexdigest()[:5]
    return f"{deployment_name}-{h}"


def humanize_age(seconds: float) -> str:
    """Seconds -> '5s', '12m', '3h', '2d' (kubectl style)."""
    s = int(seconds)
    if s < 60:
        return f"{s}s"
    m = s // 60
    if m < 60:
        return f"{m}m"
    h = m // 60
    if h < 24:
        return f"{h}h"
    return f"{h // 24}d"


def find_resource(state: dict[str, Any], plural_key: str, namespace: str,
                  name: str) -> dict[str, Any] | None:
    """Locate a resource object in state by plural key + ns/name."""
    if plural_key == "nodes":
        return next((n for n in state["nodes"] if n["name"] == name), None)
    if plural_key == "namespaces":
        return {"name": name} if name in state["namespaces"] else None
    if plural_key == "events":
        return None  # events are listed, not described by name
    for r in state["resources"].get(plural_key, []):
        if r["name"] == name and r.get("namespace", "default") == namespace:
            return r
    return None


def pods_in_namespace(state: dict[str, Any], namespace: str) -> list[dict[str, Any]]:
    """All pods in a namespace."""
    return [p for p in state["resources"]["pods"]
            if p["namespace"] == namespace]
