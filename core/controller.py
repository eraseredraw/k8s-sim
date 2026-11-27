"""Reconciliation loop: move the actual state toward the desired state.

Runs after every CLI mutation. Two halves:

1. Deployment controller: match live pods (owner = deployment) against
   spec.replicas; create missing via the scheduler, delete extras.
2. Pod lifecycle state machine: real-time transitions driven by
   next_transition_at timestamps, so 'kubectl get pods' between two
   calls shows natural progression (Pending -> Pulling -> Running ->
   possibly CrashLoopBackOff / OOMKilled).

Failure modes come from the image name, mirroring real-world pain:
  image startswith 'crash-image'  -> container exits 1, restart loop
  memory limit <= 64Mi            -> OOMKilled (exit 137)
  no node fits                    -> Pending + FailedScheduling
"""
from __future__ import annotations

from typing import Any

from . import events, scheduler
from .resources import now, make_pod, make_pod_name, pod_limits


# pod lifecycle timeline (seconds, scaled down from real-world)
PULL_TIME = 2.0
START_TIME = 1.0
CRASH_AFTER = 4.0        # healthy run before the first crash
OOM_AFTER = 6.0          # healthy run before OOM kill
BACKOFF_BASE = 10.0      # CrashLoopBackOff base delay, doubles per restart


def reconcile(state: dict[str, Any]) -> None:
    """Full pass: deployments first (may create pods), then pod transitions."""
    _reconcile_deployments(state)
    _reconcile_pods(state)


# ---------- deployment controller ----------

def _reconcile_deployments(state: dict[str, Any]) -> None:
    pods = state["resources"]["pods"]
    for dep in state["resources"]["deployments"]:
        ns = dep["namespace"]
        mine = [p for p in pods
                if p.get("owner") == dep["name"] and p["namespace"] == ns]
        # drop pods whose owner deployment is gone (safety net)
        desired = dep["replicas"]
        if len(mine) < desired:
            for _ in range(desired - len(mine)):
                _spawn_replica(state, dep)
        elif len(mine) > desired:
            # scale down: newest pods die (like real k8s picks arbitrary)
            extra = sorted(mine, key=lambda p: -p["status"]["created_at"])
            for p in extra[: len(mine) - desired]:
                scheduler.release(state, p)
                pods.remove(p)
                events.deleted_resource(state, ns, p["name"], "Pod")


def _spawn_replica(state: dict[str, Any], dep: dict[str, Any]) -> None:
    ns = dep["namespace"]
    name = make_pod_name(dep["name"], ns, len(state["resources"]["pods"]))
    pod = make_pod(dep["template"], name, ns, labels=dict(dep.get("selector", {})),
                   owner=dep["name"])
    state["resources"]["pods"].append(pod)
    node = scheduler.schedule_pod(state, pod)
    if node is None:
        pod["status"]["transition_mode"] = "unschedulable"
        events.failed_scheduling(
            state, ns, name,
            "0/3 nodes are available: insufficient cpu/memory")
    else:
        events.scheduled(state, ns, name, node)


# ---------- pod lifecycle state machine ----------

def _image_mode(container: dict[str, Any]) -> str:
    """Classify failure mode from image + resources (spec-level intent)."""
    image = str(container.get("image", ""))
    if image.startswith("crash-image"):
        return "crash"
    if image.startswith("oom-image"):
        return "oom"
    limits = container.get("resources", {}).get("limits", {}) or {}
    mem = str(limits.get("memory", ""))
    # tiny memory limit -> OOM once running
    for unit in ("Mi", "M"):
        if mem.endswith(unit):
            try:
                if float(mem[:-2]) <= 64:
                    return "oom"
            except ValueError:
                pass
    return "healthy"


def _pod_mode(pod: dict[str, Any]) -> str:
    if pod["status"].get("transition_mode") == "unschedulable":
        return "unschedulable"
    for c in pod["spec"]["containers"]:
        m = _image_mode(c)
        if m != "healthy":
            return m
    return "healthy"


def _start_if_needed(state: dict[str, Any], pod: dict[str, Any]) -> bool:
    """Move Scheduled pod through Pulling -> Started when its time comes.

    Returns True if a transition actually fired this pass."""
    st = pod["status"]
    if st.get("pod_ip") is not None:
        return False  # already started
    t = now()
    if t < st["next_transition_at"]:
        return False
    ns, name = pod["namespace"], pod["name"]
    for c in pod["spec"]["containers"]:
        events.pulled(state, ns, name, c.get("image", "?"))
        events.created(state, ns, name, c.get("name", "c"))
        events.started(state, ns, name, c.get("name", "c"))
    st["phase"] = "Running"
    st["ready"] = st["containers_total"]
    st["conditions"]["Initialized"] = "True"
    st["conditions"]["ContainersReady"] = "True"
    st["conditions"]["Ready"] = "True"
    st["started_at"] = t
    node_idx = {"worker-1": 1, "worker-2": 2, "worker-3": 3}.get(st["node"], 9)
    st["pod_ip"] = f"10.244.{node_idx}.{int(t) % 200 + 3}"
    mode = _pod_mode(pod)
    # anchor the next deadline to the logical start (the pull deadline that
    # just fired), not wall-clock now — so catch-up walks the real timeline
    deadline = st["next_transition_at"]
    if mode == "crash":
        st["next_transition_at"] = deadline + CRASH_AFTER
    elif mode == "oom":
        st["next_transition_at"] = deadline + OOM_AFTER
    else:
        st["next_transition_at"] = None  # healthy: stays Running forever
    return True


def _transition(state: dict[str, Any], pod: dict[str, Any]) -> bool:
    """Handle post-Running transitions (crash / oom loops).

    Returns True if a transition fired this pass."""
    st = pod["status"]
    mode = _pod_mode(pod)
    if mode not in ("crash", "oom"):
        return False  # healthy pods never transition
    t = now()
    nxt = st.get("next_transition_at")
    if nxt is None or t < nxt:
        return False
    ns, name = pod["namespace"], pod["name"]
    first_container = (pod["spec"]["containers"] or [{}])[0]
    cname = first_container.get("name", "main")

    if st["phase"] == "Running":
        # die
        st["phase"] = "CrashLoopBackOff" if mode == "crash" else "OOMKilled"
        st["restarts"] += 1
        st["ready"] = 0
        st["conditions"]["Ready"] = "False"
        st["conditions"]["ContainersReady"] = "False"
        st["exit_code"] = 1 if mode == "crash" else 137
        if mode == "oom":
            events.oom_killed(state, ns, name, cname)
        else:
            events.back_off(state, ns, name, cname)
        st["next_transition_at"] = nxt + min(BACKOFF_BASE * (2 ** min(st["restarts"], 4)),
                                             300)
        return True

    # in BackOff: restart the container
    st["phase"] = "Running"
    st["ready"] = st["containers_total"]
    st["conditions"]["Ready"] = "True"
    st["conditions"]["ContainersReady"] = "True"
    st["exit_code"] = None
    st["next_transition_at"] = nxt + (CRASH_AFTER if mode == "crash" else OOM_AFTER)
    return True


def _reconcile_pods(state: dict[str, Any]) -> None:
    for pod in list(state["resources"]["pods"]):
        st = pod["status"]
        if st["phase"] == "Pending" and st.get("node") is None:
            continue  # unschedulable: stays Pending until user intervenes
        if st["phase"] == "Pending":
            st["phase"] = "ContainerCreating"
        # catch-up loop: a CLI call may come minutes after the last one,
        # so advance the timeline until the next deadline is in the future
        for _ in range(100):
            changed = _start_if_needed(state, pod)
            if st["phase"] in ("Running", "CrashLoopBackOff", "OOMKilled"):
                changed |= _transition(state, pod)
            if not changed:
                break


# ---------- manual ops used by commands ----------

def delete_pod(state: dict[str, Any], pod: dict[str, Any]) -> None:
    """Remove one pod; if owned by a deployment, the controller respawns it
    on the next reconcile (self-healing demo)."""
    scheduler.release(state, pod)
    state["resources"]["pods"].remove(pod)


def scale_deployment(state: dict[str, Any], dep: dict[str, Any], replicas: int) -> None:
    """Set desired replicas; reconcile does the rest."""
    dep["replicas"] = max(0, replicas)


def deployment_pods(state: dict[str, Any], dep: dict[str, Any]) -> list[dict[str, Any]]:
    return [p for p in state["resources"]["pods"]
            if p.get("owner") == dep["name"] and p["namespace"] == dep["namespace"]]
