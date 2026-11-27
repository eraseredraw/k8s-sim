"""kctl describe: detailed resource view with conditions and events."""
from __future__ import annotations

import click
from rich.console import Console
from rich.table import Table

from core import controller
from core.resources import (humanize_age, now, plural, pod_limits,
                            pod_requests)
from core.state import StateStore

console = Console()


def _kv(key: str, value: str) -> None:
    console.print(f"[bold]{key:<15}[/]{value}")


def _describe_pod(state: dict, pod: dict) -> None:
    st = pod["status"]
    _kv("Name:", pod["name"])
    _kv("Namespace:", pod["namespace"])
    _kv("Priority:", "1000000")
    _kv("Node:", f"{st['node'] or '<none>'}/" +
        (next((n["internalIP"] for n in state["nodes"] if n["name"] == st["node"]), "")
         if st["node"] else ""))
    _kv("Start Time:", str(st["created_at"]))
    labels = ", ".join(f"{k}={v}" for k, v in pod["labels"].items()) or "<none>"
    _kv("Labels:", labels)
    ann = ", ".join(f"{k}={v}" for k, v in pod["annotations"].items()) or "<none>"
    _kv("Annotations:", ann)
    _kv("Status:", st["phase"])
    _kv("IP:", st["pod_ip"] or "<none>")
    if pod.get("owner"):
        _kv("Controlled By:", f"Deployment/{pod['owner']}")

    console.print("\n[bold]Containers:[/]")
    for c in pod["spec"]["containers"]:
        console.print(f"  [bold]Container {c.get('name', 'main')}:[/]")
        console.print(f"    Image:      {c.get('image', '?')}")
        console.print(f"    Ports:      {', '.join(str(p.get('containerPort', '?')) for p in c.get('ports', [])) or '<none>'}")
        cpu, mem = pod_requests(pod["spec"])
        lcpu, lmem = pod_limits(pod["spec"])
        console.print(f"    Requests:   cpu={cpu}m, memory={mem}Mi")
        console.print(f"    Limits:     cpu={lcpu}m, memory={lmem}Mi")
        if st["exit_code"] is not None:
            console.print(f"    [red]Last State: exit code {st['exit_code']}[/]")
            reason = "Error" if st["exit_code"] == 1 else "OOMKilled"
            console.print(f"    [red]Reason:     {reason}[/]")

    console.print("\n[bold]Conditions:[/]")
    table = Table(show_header=True, header_style="bold", pad_edge=False)
    table.add_column("Type")
    table.add_column("Status")
    for cond, val in st["conditions"].items():
        color = "green" if val == "True" else "red"
        table.add_row(cond, f"[{color}]{val}[/]")
    console.print(table)


def _describe_deployment(state: dict, dep: dict) -> None:
    _kv("Name:", dep["name"])
    _kv("Namespace:", dep["namespace"])
    selector = ", ".join(f"{k}={v}" for k, v in dep["selector"].items()) or "<none>"
    _kv("Selector:", selector)
    _kv("Replicas:", f"{dep['replicas']} desired")
    live = controller.deployment_pods(state, dep)
    running = [p for p in live if p["status"]["phase"] == "Running"]
    _kv("Pods Status:", f"{len(running)} Running / {len(live)} total")
    images = ", ".join(c.get("image", "?") for c in dep["template"].get("containers", []))
    _kv("Images:", images or "<none>")


def _describe_service(state: dict, svc: dict) -> None:
    _kv("Name:", svc["name"])
    _kv("Namespace:", svc["namespace"])
    _kv("Type:", svc["type"])
    _kv("IP Family Policy:", "SingleStack")
    selector = ", ".join(f"{k}={v}" for k, v in svc["selector"].items()) or "<none>"
    _kv("Selector:", selector)
    console.print("\n[bold]Endpoints:[/]")
    matched = [p for p in state["resources"]["pods"]
               if p["namespace"] == svc["namespace"]
               and all(p["labels"].get(k) == v for k, v in svc["selector"].items())]
    if matched:
        eps = ", ".join(p["status"]["pod_ip"] or "unassigned" for p in matched)
        console.print(f"  {eps}")
    else:
        console.print("  [yellow]<no matching pods>[/]")


def _describe_config(state: dict, obj: dict) -> None:
    _kv("Name:", obj["name"])
    _kv("Namespace:", obj["namespace"])
    _kv("Kind:", obj["kind"])
    console.print("\n[bold]Data:[/]")
    for k, v in obj["data"].items():
        console.print(f"  {k}: {len(str(v))} bytes")


def _describe_node(state: dict, node: dict) -> None:
    _kv("Name:", node["name"])
    _kv("Roles:", node["roles"])
    _kv("Status:", node["status"])
    _kv("Version:", node["version"])
    _kv("InternalIP:", node["internalIP"])
    _kv("CPU:", f"{node['usedCpuMillicores']}m / {node['allocatableCpuMillicores']}m allocated")
    _kv("Memory:", f"{node['usedMemoryMi']}Mi / {node['allocatableMemoryMi']}Mi allocated")


@click.command(name="describe")
@click.argument("resource_type", type=str)
@click.argument("name", type=str)
@click.option("-n", "--namespace", default="default", show_default=True)
def describe(resource_type: str, name: str, namespace: str) -> None:
    """Show detailed state of one resource, including Events."""
    store = StateStore()
    state = store.load()
    try:
        key = plural(resource_type)
    except KeyError as exc:
        console.print(f"[bold red]error:[/] {exc}")
        raise SystemExit(1)

    target = None
    if key == "nodes":
        target = next((n for n in state["nodes"] if n["name"] == name), None)
        if target:
            _describe_node(state, target)
    elif key == "namespaces":
        console.print(f"Name: {name}\nStatus: Active" if name in state["namespaces"]
                      else f"[red]namespace {name} not found[/]")
        return
    else:
        target = next(
            (r for r in state["resources"].get(key, [])
             if r["name"] == name and r.get("namespace", "default") == namespace),
            None)
        if target:
            if key == "pods":
                _describe_pod(state, target)
            elif key == "deployments":
                _describe_deployment(state, target)
            elif key == "services":
                _describe_service(state, target)
            elif key in ("configmaps", "secrets"):
                _describe_config(state, target)

    if target is None:
        console.print(f"[bold red]Error from server (NotFound):[/] "
                      f"{key.rstrip('s')} \"{name}\" not found")
        raise SystemExit(1)

    # Events section
    evs = [e for e in state["events"]
           if e["namespace"] == namespace and e["involved_object"] == name]
    if evs:
        console.print(f"\n[bold]Events:[/]")
        table = Table(show_header=True, header_style="bold", pad_edge=False)
        table.add_column("Type")
        table.add_column("Reason")
        table.add_column("Age")
        table.add_column("From")
        table.add_column("Message", overflow="fold")
        for e in evs:
            color = "green" if e["type"] == "Normal" else "red"
            table.add_row(f"[{color}]{e['type']}[/]", e["reason"],
                          humanize_age(now() - e["last_seen"]),
                          e["source"], e["message"])
        console.print(table)
    else:
        console.print("\nEvents: [dim]<none>[/]")
