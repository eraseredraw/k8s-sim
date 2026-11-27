"""kctl exec: mini-shell inside a 'pod' (virtual filesystem + env)."""
from __future__ import annotations

import shlex

import click
from rich.console import Console

from core.controller import reconcile
from core.state import StateStore

console = Console()

VIRTUAL_FS: dict[str, list[str]] = {
    "/": ["bin/", "etc/", "proc/", "usr/", "var/"],
    "/etc": ["hostname", "hosts", "resolv.conf", "nginx/"],
    "/etc/nginx": ["nginx.conf", "conf.d/"],
    "/proc": ["1/", "cpuinfo", "meminfo", "uptime"],
    "/usr": ["bin/", "share/"],
    "/var": ["log/"],
    "/var/log": ["access.log", "error.log"],
}


def _pod_env(pod: dict) -> dict[str, str]:
    return {
        "HOSTNAME": pod["name"],
        "POD_NAME": pod["name"],
        "POD_NAMESPACE": pod["namespace"],
        "POD_IP": pod["status"].get("pod_ip") or "unassigned",
        "NODE_NAME": pod["status"].get("node") or "unscheduled",
        "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
        "HOME": "/root",
        "TERM": "xterm",
    }


def _resolve(cwd: str, arg: str) -> str:
    if arg.startswith("/"):
        path = arg
    elif arg == "~":
        path = "/root"
    else:
        path = f"{cwd}/{arg}"
    # normalise
    parts = []
    for seg in path.split("/"):
        if seg in ("", "."):
            continue
        if seg == "..":
            if parts:
                parts.pop()
        else:
            parts.append(seg)
    return "/" + "/".join(parts)


def _cmd_ls(pod: dict, args: list[str], cwd: str) -> None:
    path = _resolve(cwd, args[0]) if args else cwd
    entries = VIRTUAL_FS.get(path)
    if entries is None:
        console.print(f"ls: {path}: No such file or directory")
        return
    for e in sorted(entries):
        if e.endswith("/"):
            console.print(f"[bold cyan]{e:<20}[/]", end="")
        else:
            console.print(f"{e:<20}", end="")
    console.print()


def _cmd_cat(pod: dict, args: list[str], cwd: str) -> None:
    if not args:
        console.print("cat: missing operand")
        return
    path = _resolve(cwd, args[0])
    hostname = pod["name"]
    ip = pod["status"].get("pod_ip") or "unassigned"
    fake_files = {
        "/etc/hostname": hostname,
        "/etc/hosts": f"127.0.0.1 localhost\n{ip} {hostname}",
        "/etc/resolv.conf": "nameserver 10.96.0.10\nsearch "
                            f"{pod['namespace']}.svc.cluster.local",
        "/proc/cpuinfo": "model name : Simulated vCPU x1\nprocessor : 0",
        "/proc/meminfo": f"MemTotal: {(pod['status']['containers_total'] or 1) * 512000} kB",
        "/proc/uptime": f"{int(pod['status']['created_at']) % 100000:.2f} 123.45",
        "/etc/nginx/nginx.conf": "user nginx;\nworker_processes auto;\n"
                                 "events { worker_connections 1024; }",
        "/var/log/access.log": "10.244.1.1 - - [GET / 200]",
        "/var/log/error.log": "<empty>",
    }
    out = fake_files.get(path)
    console.print(out if out is not None else f"cat: {path}: No such file or directory")


def _shell_loop(pod: dict) -> None:
    env = _pod_env(pod)
    cwd = "/"
    node = pod["status"].get("node") or "?"
    console.print(f"[dim]# attached to {pod['name']} on {node}, "
                  "mini-sh (emulated). 'exit' to leave.[/]")
    while True:
        try:
            line = console.input("[bold green]sh-5.1# [/]")
        except (EOFError, KeyboardInterrupt):
            console.print("\n[dim]exit[/]")
            break
        cmd = line.strip()
        if not cmd:
            continue
        try:
            argv = shlex.split(cmd)
        except ValueError as exc:
            console.print(f"parse error: {exc}")
            continue
        head, args = argv[0], argv[1:]
        if head in ("exit", "logout"):
            console.print("[dim]exit[/]")
            break
        if head == "pwd":
            console.print(cwd)
        elif head == "cd":
            new = _resolve(cwd, args[0] if args else "/root")
            if new in VIRTUAL_FS or new == "/root":
                cwd = new
            else:
                console.print(f"cd: {new}: No such file or directory")
        elif head == "ls":
            _cmd_ls(pod, args, cwd)
        elif head == "cat":
            _cmd_cat(pod, args, cwd)
        elif head == "env":
            for k, v in sorted(env.items()):
                console.print(f"{k}={v}")
        elif head == "echo":
            out = " ".join(args)
            for k, v in env.items():
                out = out.replace(f"${k}", v).replace("${" + k + "}", v)
            console.print(out.strip('"'))
        elif head == "whoami":
            console.print("root")
        elif head == "id":
            console.print("uid=0(root) gid=0(root) groups=0(root)")
        elif head == "hostname":
            console.print(pod["name"])
        elif head == "ip":
            console.print(f"1: lo  inet 127.0.0.1/8\n"
                          f"2: eth0 inet {pod['status'].get('pod_ip') or 'unassigned'}")
        elif head == "ps":
            console.print("  PID TTY          TIME CMD\n"
                          "    1 ?        00:00:01 sh\n"
                          f"   13 ?        00:00:00 ps")
        elif head == "curl":
            console.print("[dim]connecting...[/]\n"
                          "<html><body>welcome (simulated response)</body></html>")
        elif head == "clear":
            console.clear()
        else:
            console.print(f"{head}: command not found")


@click.command(name="exec", context_settings={"ignore_unknown_options": True})
@click.argument("pod_name", type=str)
@click.argument("command", nargs=-1, type=click.UNPROCESSED)
@click.option("-n", "--namespace", default="default", show_default=True)
def exec_cmd(pod_name: str, namespace: str, command: tuple) -> None:
    """exec into a pod's mini-shell (cd, ls, cat, env, echo, ps, ip, curl).

    Bare `kctl exec NAME` drops into the shell.
    `kctl exec NAME -- ls /etc` runs one command.
    """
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
    if pod["status"]["phase"] != "Running":
        console.print(f"[bold red]error:[/] unable to upgrade connection: "
                      f"container not running ({pod['status']['phase']})")
        raise SystemExit(1)

    # `-- ls /etc` style: run one command then quit; bare exec drops into shell
    cmd = [a for a in command if a not in ("--", "/bin/sh", "/bin/bash", "sh", "bash", "-it")]
    if cmd:
        console.print(f"[dim]exec in {pod['name']}:[/] {' '.join(cmd)}")
        if cmd[0] == "ls":
            _cmd_ls(pod, cmd[1:], "/")
        elif cmd[0] == "cat" and len(cmd) > 1:
            _cmd_cat(pod, cmd[1:], "/")
        elif cmd[0] == "env":
            for k, v in sorted(_pod_env(pod).items()):
                console.print(f"{k}={v}")
        elif cmd[0] == "hostname":
            console.print(pod["name"])
        else:
            console.print(f"{cmd[0]}: executed (no output simulated)")
        return
    _shell_loop(pod)
