"""kctl events: list cluster events (newest last, like kubectl get events)."""
from __future__ import annotations

import click
from rich.console import Console
from rich.table import Table

from core import controller
from core.resources import humanize_age, now
from core.state import StateStore

console = Console()


@click.command(name="events")
@click.option("-n", "--namespace", default=None,
              help="Namespace (default: all)")
@click.option("--for", "for_object", default=None,
              help="Only events for this object name")
def events_cmd(namespace: str | None, for_object: str | None) -> None:
    """Show recent cluster events."""
    store = StateStore()
    state = store.load()
    controller.reconcile(state)
    store.save(state)

    rows = state["events"]
    if namespace:
        rows = [e for e in rows if e["namespace"] == namespace]
    if for_object:
        rows = [e for e in rows if e["involved_object"] == for_object]

    if not rows:
        console.print("[dim]No resources found in events.[/]")
        return

    table = Table(title="EVENTS", header_style="bold")
    table.add_column("TYPE")
    table.add_column("REASON")
    table.add_column("OBJECT")
    table.add_column("MESSAGE", overflow="fold")
    table.add_column("COUNT", justify="right")
    table.add_column("LAST SEEN", justify="right")
    for e in rows[-50:]:
        color = "green" if e["type"] == "Normal" else "red"
        table.add_row(f"[{color}]{e['type']}[/]", e["reason"],
                      f"{e['kind']}/{e['involved_object']}",
                      e["message"], str(e["count"]),
                      humanize_age(now() - e["last_seen"]))
    console.print(table)
