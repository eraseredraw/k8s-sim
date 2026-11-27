"""kctl apply: parse YAML manifests (multi-doc) and create resources."""
from __future__ import annotations

from pathlib import Path
from typing import Any

import click
import yaml
from rich.console import Console

from core import controller, events, scheduler
from core.resources import (KIND_TO_PLURAL, make_configmap_or_secret,
                            make_deployment, make_pod, make_pod_name,
                            make_service, now)
from core.state import StateStore

console = Console()


def _load_manifests(path: str) -> list[dict[str, Any]]:
    """Read a YAML file, split on '---', drop empty docs."""
    text = Path(path).read_text(encoding="utf-8")
    docs = [d for d in yaml.safe_load_all(text) if d]
    if not docs:
        raise ValueError(f"no documents found in {path}")
    return docs


def _apply_pod(store: StateStore, state: dict[str, Any], doc: dict[str, Any],
               namespace: str) -> str:
    name = doc["metadata"]["name"]
    pods = state["resources"]["pods"]
    existing = next((p for p in pods if p["name"] == name and p["namespace"] == namespace), None)
    if existing:
        # idempotent apply: same spec -> unchanged
        return f"pod/{name} unchanged"
    pod = make_pod(doc.get("spec", {}), name, namespace,
                   labels=doc.get("metadata", {}).get("labels", {}),
                   annotations=doc.get("metadata", {}).get("annotations", {}))
    pods.append(pod)
    node = scheduler.schedule_pod(state, pod)
    if node is None:
        pod["status"]["transition_mode"] = "unschedulable"
        events.failed_scheduling(state, namespace, name,
                                 "0/3 nodes are available: insufficient cpu/memory")
    else:
        events.scheduled(state, namespace, name, node)
    return f"pod/{name} created"


def _apply_deployment(store: StateStore, state: dict[str, Any], doc: dict[str, Any],
                      namespace: str) -> str:
    name = doc["metadata"]["name"]
    deps = state["resources"]["deployments"]
    existing = next((d for d in deps if d["name"] == name and d["namespace"] == namespace), None)
    dep = make_deployment(doc)
    if existing:
        replicas_changed = existing["replicas"] != dep["replicas"]
        existing.update({k: dep[k] for k in ("replicas", "selector", "template", "labels")})
        controller.reconcile(state)
        return f"deployment/{name} configured"
    deps.append(dep)
    for _ in range(dep["replicas"]):
        controller._spawn_replica(state, dep)  # noqa: SLF001 (sim internal)
    return f"deployment/{name} created"


def _apply_service(store: StateStore, state: dict[str, Any], doc: dict[str, Any],
                   namespace: str) -> str:
    name = doc["metadata"]["name"]
    svcs = state["resources"]["services"]
    existing = next((s for s in svcs if s["name"] == name and s["namespace"] == namespace), None)
    if existing:
        return f"service/{name} unchanged"
    svc = make_service(doc, store.next_cluster_ip(state))
    svcs.append(svc)
    return f"service/{name} created"


def _apply_config(store: StateStore, state: dict[str, Any], doc: dict[str, Any],
                  namespace: str, kind: str) -> str:
    name = doc["metadata"]["name"]
    plural = "configmaps" if kind == "ConfigMap" else "secrets"
    items = state["resources"][plural]
    existing = next((c for c in items if c["name"] == name and c["namespace"] == namespace), None)
    obj = make_configmap_or_secret(doc, kind)
    if existing:
        existing.update({"data": obj["data"]})
        return f"{plural}/{name} configured"
    items.append(obj)
    return f"{plural}/{name} created"


@click.command(name="apply")
@click.option("-f", "--filename", required=True, type=str,
              help="Path to a YAML manifest (multi-document supported)")
@click.option("-n", "--namespace", default="default", show_default=True)
def apply(filename: str, namespace: str) -> None:
    """Apply a manifest file, like kubectl apply -f."""
    store = StateStore()
    state = store.load()
    try:
        docs = _load_manifests(filename)
    except (OSError, ValueError, yaml.YAMLError) as exc:
        console.print(f"[bold red]error:[/] {exc}")
        raise SystemExit(1)

    if namespace not in state["namespaces"]:
        state["namespaces"].append(namespace)
        console.print(f"namespace/{namespace} created")

    results: list[str] = []
    with console.status("[bold cyan]applying manifests…[/]"):
        for doc in docs:
            kind = doc.get("kind", "")
            meta = doc.get("metadata", {}) or {}
            ns = meta.get("namespace", namespace)
            if ns not in state["namespaces"]:
                state["namespaces"].append(ns)
            try:
                if kind == "Pod":
                    results.append(_apply_pod(store, state, doc, ns))
                elif kind == "Deployment":
                    results.append(_apply_deployment(store, state, doc, ns))
                elif kind == "Service":
                    results.append(_apply_service(store, state, doc, ns))
                elif kind in ("ConfigMap", "Secret"):
                    results.append(_apply_config(store, state, doc, ns, kind))
                elif kind == "Namespace":
                    if doc["metadata"]["name"] not in state["namespaces"]:
                        state["namespaces"].append(doc["metadata"]["name"])
                        results.append(f"namespace/{doc['metadata']['name']} created")
                    else:
                        results.append(f"namespace/{doc['metadata']['name']} unchanged")
                else:
                    results.append(f"[red]skipped {kind}: not supported[/]")
            except (KeyError, TypeError) as exc:
                results.append(f"[red]error applying {kind}: bad manifest ({exc})[/]")
        import time
        time.sleep(0.6)  # let the spinner breathe, feels like an API roundtrip

    controller.reconcile(state)
    store.save(state)
    for line in results:
        console.print(line)
