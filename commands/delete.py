"""kctl delete: remove resources with cascade semantics."""
from __future__ import annotations

import click
from rich.console import Console

from core import controller, events
from core.resources import plural
from core.state import StateStore

console = Console()


@click.command(name="delete")
@click.argument("resource_type", type=str)
@click.argument("name", type=str)
@click.option("-n", "--namespace", default="default", show_default=True)
def delete(resource_type: str, name: str, namespace: str) -> None:
    """Delete a resource. Deleting a Deployment cascades to its pods;
    deleting a pod owned by a Deployment gets it recreated (self-healing)."""
    store = StateStore()
    state = store.load()
    try:
        key = plural(resource_type)
    except KeyError as exc:
        console.print(f"[bold red]error:[/] {exc}")
        raise SystemExit(1)

    if key == "nodes":
        console.print("[bold red]error:[/] refusing to delete a node, this is a lab, not chaos engineering day")
        raise SystemExit(1)

    if key == "namespaces":
        console.print("[bold red]error:[/] namespace deletion is out of scope; "
                      "delete its resources instead")
        raise SystemExit(1)

    items = state["resources"].get(key, [])
    target = next((r for r in items if r["name"] == name and r.get("namespace", "default") == namespace),
                  None)
    if target is None:
        console.print(f"[bold red]Error from server (NotFound):[/] "
                      f"{key.rstrip('s')}.\"{name}\" not found in namespace \"{namespace}\"")
        raise SystemExit(1)

    if key == "deployments":
        # cascade
        pods = controller.deployment_pods(state, target)
        for p in pods:
            controller.delete_pod(state, p)
        events.deleted_resource(state, namespace, name, "Deployment")
        items.remove(target)
        console.print(f"deployment.extensions/{name} deleted")
        for p in pods:
            console.print(f"pod/{p['name']} deleted (cascade)")
    elif key == "pods":
        # delete_pod releases node resources and removes it from the list
        controller.delete_pod(state, target)
        events.deleted_resource(state, namespace, name, "Pod")
        console.print(f"pod/{name} deleted")
    else:
        events.deleted_resource(state, namespace, name, key.rstrip("s").capitalize())
        items.remove(target)
        if key == "services":
            store.release_cluster_ip(state, target["cluster_ip"])
            console.print(f"service/{name} deleted")
        else:
            console.print(f"{key.rstrip('s')}/{name} deleted")

    controller.reconcile(state)
    store.save(state)
