"""kctl logs: generate realistic container logs per image type."""
from __future__ import annotations

import random
import time
from datetime import datetime, timezone

import click
from rich.console import Console

from core.controller import reconcile
from core.resources import now, plural
from core.state import StateStore

console = Console()

Nginx_PATHS = ["/", "/api/v1/users", "/static/app.js", "/health", "/favicon.ico"]
STATUSES = [200, 200, 200, 304, 404, 500]


def _fmt_ts(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, tz=timezone.utc).strftime("%d/%b/%Y:%H:%M:%S +0000")


def _nginx_lines(pod_name: str, started: float, count: int) -> list[str]:
    lines = []
    ip = f"10.244.{random.randint(1, 5)}.{random.randint(2, 250)}"
    for i in range(count):
        ts = started + i * 0.7
        path = random.choice(Nginx_PATHS)
        status = random.choice(STATUSES)
        size = random.randint(200, 15000)
        lines.append(f'{ip} - - [{_fmt_ts(ts)}] "GET {path} HTTP/1.1" '
                     f"{status} {size} \"-\" \"kctl-sim/1.0\"")
    return lines


def _crash_lines(started: float, exit_code: int) -> list[str]:
    return [
        "[INFO] starting application...",
        "[INFO] loaded config from env",
        "[ERROR] unhandled exception in main loop",
        "Traceback (most recent call last):",
        '  File "main.py", line 42, in <module>',
        "RuntimeError: simulated failure (crash-image)",
        f"[INFO] exiting with code {exit_code}",
    ]


def _oom_lines(started: float) -> list[str]:
    base = []
    for i in range(5):
        base.append(f"[INFO] allocated chunk #{i + 1} (heap now ~{16 * 2 ** i}Mi)")
    base.append("[WARN] memory usage approaching limit")
    base.append("[ERROR] malloc failed: cannot allocate memory")
    base.append("[WARN] container will be killed by kernel (OOM)")
    return base


def _generic_lines(pod_name: str, started: float, count: int) -> list[str]:
    msgs = [
        "heartbeat ok",
        "processing queue item",
        "cache refreshed",
        "healthcheck passed",
        "idle",
    ]
    return [f"[{datetime.fromtimestamp(started + i * 1.5, tz=timezone.utc).isoformat()}] "
            f"[INFO] {random.choice(msgs)}" for i in range(count)]


def _build_lines(pod: dict, tail: int) -> list[str]:
    st = pod["status"]
    started = st.get("started_at") or st["created_at"]
    image = str(pod["spec"]["containers"][0].get("image", "")) if pod["spec"]["containers"] else ""
    if image.startswith("nginx"):
        return _nginx_lines(pod["name"], started, tail)[-tail:]
    if st["exit_code"] == 137 or image.startswith("oom-image"):
        return _oom_lines(started)
    if st["exit_code"] == 1 or image.startswith("crash-image"):
        return _crash_lines(started, st["exit_code"] or 1)
    return _generic_lines(pod["name"], started, tail)[-tail:]


@click.command(name="logs")
@click.argument("pod_name", type=str)
@click.option("-n", "--namespace", default="default", show_default=True)
@click.option("-c", "--container", default=None, help="Container name (first if omitted)")
@click.option("--tail", default=20, show_default=True, type=int)
@click.option("-f", "--follow", is_flag=True, help="Stream new lines every 1.5s until Ctrl+C")
def logs(pod_name: str, namespace: str, container: str | None, tail: int, follow: bool) -> None:
    """Print (or stream) simulated container logs."""
    store = StateStore()
    state = store.load()
    reconcile(state)
    store.save(state)

    pod = next((p for p in state["resources"]["pods"]
                if p["name"] == pod_name and p["namespace"] == namespace), None)
    if pod is None:
        console.print(f"[bold red]Error from server (NotFound):[/] "
                      f"pods \"{pod_name}\" not found in namespace \"{namespace}\"")
        raise SystemExit(1)

    if container:
        names = [c.get("name") for c in pod["spec"]["containers"]]
        if container not in names:
            console.print(f"[bold red]error:[/] container {container!r} not in pod "
                          f"(has: {', '.join(names)})")
            raise SystemExit(1)

    import itertools
    counter = itertools.count()
    while True:
        for line in _build_lines(pod, tail):
            console.print(line)
        if not follow:
            break
        try:
            time.sleep(1.5)
            pod["status"]["created_at"] = now() - 60 * next(counter)
            reconcile(state)
            store.save(state)
            pod = next(p for p in state["resources"]["pods"]
                       if p["name"] == pod_name and p["namespace"] == namespace)
            console.print("[dim]--- new lines ---[/]")
        except KeyboardInterrupt:
            console.print("[dim]log stream stopped[/]")
            break
