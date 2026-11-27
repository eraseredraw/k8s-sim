"""kctl get: tabular listings via Rich."""
from __future__ import annotations

import click
from rich.console import Console
from rich.table import Table

from core import controller
from core.resources import (PHASE_COLORS, humanize_age, now, plural)
from core.state import StateStore

console = Console()

KIND_TITLES = {
    "pods": "PODS", "services": "SERVICES", "deployments": "DEPLOYMENTS",
    "configmaps": "CONFIGMAPS", "secrets": "SECRETS", "namespaces": "NAMESPACES",
    "nodes": "NODES", "events": "EVENTS",
}


def _pod_row(pod: dict) -> list[str]:
    st = pod["status"]
    phase = st["phase"]
    color = PHASE_COLORS.get(phase, "white")
    ready = f"{st['ready']}/{st['containers_total']}"
    age = humanize_age(now() - st["created_at"])
    restarts = str(st["restarts"]) if not st["restarts"] else f"[yellow]{st['restarts']}[/]"
    return [pod["name"], ready, f"[{color}]{phase}[/]", restarts, age]


@click.command(name="get")
@click.argument("resource_type", type=str)
@click.option("-n", "--namespace", default="default", show_default=True)
@click.option("-A", "--all-namespaces", is_flag=True, help="List across all namespaces")
@click.option("-o", "--output", type=click.Choice(["wide", "json"]),
              default=None, help="wide: extra columns, json: raw state")
def get(resource_type: str, namespace: str, all_namespaces: bool, output: str | None) -> None:
    """List resources: pods|services|deployments|configmaps|secrets|
    namespaces|nodes|events (short forms po, svc, deploy, cm, ns, no, ev)."""
    store = StateStore()
    state = store.load()
    try:
        key = plural(resource_type)
    except KeyError as exc:
        console.print(f"[bold red]error:[/] {exc}")
        raise SystemExit(1)

    if output == "json":
        import json
        if key == "nodes":
            data = state["nodes"]
        elif key == "namespaces":
            data = state["namespaces"]
        elif key == "events":
            data = state["events"]
        else:
            data = state["resources"].get(key, [])
        console.print_json(json.dumps(data, ensure_ascii=False, default=str))
        return

    controller.reconcile(state)  # advance lifecycle before showing
    store.save(state)

    title = KIND_TITLES.get(key, key.upper())
    table = Table(title=title, show_lines=False, header_style="bold")
    ns_col = "-n" if not all_namespaces else "N/A"

    if key == "pods":
        for col in ("NAME", "READY", "STATUS", "RESTARTS", "AGE"):
            table.add_column(col)
        rows = state["resources"]["pods"]
        if not all_namespaces:
            rows = [p for p in rows if p["namespace"] == namespace]
        if all_namespaces:
            table.add_column("NAMESPACE", style="dim")
        for p in rows:
            row = _pod_row(p)
            if all_namespaces:
                row = [p["name"], row[1], row[2], row[3], row[4], p["namespace"]]
            table.add_row(*row)

    elif key == "nodes":
        for col in ("NAME", "STATUS", "ROLES", "VERSION", "CPU", "MEMORY", "IP"):
            table.add_column(col)
        for n in state["nodes"]:
            status = ("[green]Ready[/]" if n["status"] == "Ready" else "[red]NotReady[/]")
            used_cpu = n["usedCpuMillicores"]
            cpu = f"{used_cpu}/{n['allocatableCpuMillicores']}m"
            mem = f"{n['usedMemoryMi']}/{n['allocatableMemoryMi']}Mi"
            table.add_row(n["name"], status, n["roles"], n["version"], cpu, mem,
                          n["internalIP"])

    elif key == "services":
        for col in ("NAME", "TYPE", "CLUSTER-IP", "PORT(S)", "AGE"):
            table.add_column(col)
        rows = state["resources"]["services"]
        if not all_namespaces:
            rows = [s for s in rows if s["namespace"] == namespace]
        for s in rows:
            ports = ", ".join(f"{p.get('port', 80)}/{p.get('protocol', 'TCP')}"
                              for p in s["ports"]) or "80/TCP"
            table.add_row(s["name"], s["type"], s["cluster_ip"], ports,
                          humanize_age(now() - s["created_at"]))

    elif key == "deployments":
        for col in ("NAME", "READY", "UP-TO-DATE", "AVAILABLE", "AGE"):
            table.add_column(col)
        rows = state["resources"]["deployments"]
        if not all_namespaces:
            rows = [d for d in rows if d["namespace"] == namespace]
        for d in rows:
            live = controller.deployment_pods(state, d)
            running = [p for p in live if p["status"]["phase"] == "Running"]
            ready = f"{len(running)}/{d['replicas']}"
            table.add_row(d["name"],
                          f"[green]{ready}[/]" if len(running) == d["replicas"]
                          else f"[yellow]{ready}[/]",
                          str(d["replicas"]), str(len(running)),
                          humanize_age(now() - d["created_at"]))

    elif key in ("configmaps", "secrets"):
        for col in ("NAME", "DATA", "AGE"):
            table.add_column(col)
        rows = state["resources"][key]
        if not all_namespaces:
            rows = [r for r in rows if r["namespace"] == namespace]
        for r in rows:
            table.add_row(r["name"], str(len(r["data"])),
                          humanize_age(now() - r["created_at"]))

    elif key == "namespaces":
        table.add_column("NAME", header_style="bold")
        table.add_column("STATUS")
        for ns in state["namespaces"]:
            table.add_row(ns, "[green]Active[/]")

    elif key == "events":
        for col in ("TYPE", "REASON", "OBJECT", "MESSAGE", "COUNT", "AGE"):
            table.add_column(col)
        rows = state["events"]
        if not all_namespaces:
            rows = [e for e in rows if e["namespace"] == namespace]
        for e in rows[-40:]:  # newest 40, like real kubectl roughly shows
            color = "green" if e["type"] == "Normal" else "red"
            table.add_row(f"[{color}]{e['type']}[/]", e["reason"],
                          f"{e['kind']}/{e['involved_object']}",
                          e["message"], str(e["count"]),
                          humanize_age(now() - e["last_seen"]))

    console.print(table)
