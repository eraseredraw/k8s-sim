# k8s-sim — Kubernetes simulator for Termux

`kubectl`-shaped CLI that runs entirely on top of a JSON state file.
No cluster, no Docker, no root. Learn kubectl workflows on your phone:
write manifests, apply them, watch pods go Pending → Pulling → Running,
break them (CrashLoopBackOff, OOMKilled, Pending) and debug with
`describe`, `logs`, `exec`, `events` — exactly the muscle memory
interviews test.

## Install (Termux)

```bash
pkg install python git -y
git clone https://github.com/eraseredraw/k8s-sim
cd k8s-sim
pip install -r requirements.txt
chmod +x kctl
./kctl --help
```

Optional: symlink onto PATH

```bash
ln -s $PWD/kctl $PREFIX/bin/kctl
kctl version
```

## First run

```bash
./kctl apply -f scenarios/healthy.yaml
./kctl get pods            # watch Pending -> Running in real time
./kctl get pods            # again — Running now, self-heals over time
./kctl describe pod nginx
./kctl cluster-info
```

## Break things (the whole point)

```bash
# CrashLoopBackOff: container exits 1, back-off grows like real k8s
./kctl apply -f scenarios/crash_loop.yaml
./kctl get pods -w-style   # just re-run get: restarts tick up
./kctl describe pod broken-api      # Warning events, exit code 1
./kctl logs broken-api              # the traceback

# OOMKilled: memory limit 64Mi, app eats more -> exit 137
./kctl apply -f scenarios/oom.yaml
./kctl describe pod leaky-app
./kctl logs leaky-app

# Pending forever: request more than any node can give
./kctl apply -f scenarios/pending.yaml
./kctl describe pod big-data-job    # FailedScheduling: insufficient cpu/memory
./kctl get nodes                    # see allocatable vs used

# Deployment self-healing: delete a replica, watch it come back
./kctl apply -f scenarios/deployment.yaml
./kctl delete pod web-abc12
./kctl get pods                     # a new web-xxxxx is already Scheduled
./kctl scale web 5                  # bonus verb
```

## Explore inside a pod

```bash
./kctl exec nginx
# mini-sh: ls /etc/nginx, cat /etc/hostname, env, ip, ps, curl, exit
./kctl logs nginx -f                # stream fake access logs
```

## Command map

| command | kubectl equivalent |
|---------|-------------------|
| `kctl apply -f file.yaml` | `kubectl apply -f` |
| `kctl get pods\|svc\|deploy\|cm\|secrets\|ns\|nodes\|events` | `kubectl get` (`-A`, `-o json` work) |
| `kctl describe pod NAME` | `kubectl describe` (Conditions + Events) |
| `kctl delete pod\|deploy\|svc NAME` | cascade deletes included |
| `kctl logs NAME [-f] [--tail N]` | realistic per-image log output |
| `kctl exec NAME` | mini-shell with virtual FS |
| `kctl events` | Warning/Normal feed |
| `kctl scale DEPLOY N` | bonus |
| `kctl create namespace NAME` | bonus |
| `kctl cluster-info` / `kctl top` | cluster + node utilisation |
| `kctl reset` | wipe state, fresh 4-node cluster |

## What is simulated for real

- **Scheduler**: pods bind to worker nodes by CPU/memory requests; control
  plane node is not schedulable; unschedulable pods stay `Pending` with a
  `FailedScheduling` Warning event — exactly the real-world symptom
- **Deployment controller**: keeps replica count, respawns deleted pods,
  scales up/down on apply/scale
- **CrashLoopBackOff**: restarts double the back-off (10s, 20s, 40s…,
  capped at 300s) — `RESTARTS` grows as real time passes, between runs
- **OOMKilled**: exit 137 + kernel-style log lines
- **Events**: Normal/Warning with reasons, deduplicated per transition
- **State**: `state.json` in the repo dir (atomic writes), survives between
  runs; `kctl reset --yes` to start fresh

## Notes

- Runs on Python 3.11+ (tested on 3.12/3.14), pure Python deps only —
  no compiled wheels needed on ARM, works on Android 10+ Termux as-is
- `KCTL_STATE=/path/to/state.json` overrides the state file location
- This is a learning tool, not a cluster: no networking, no real containers.
  When you outgrow it, run k3s on a Linux box and point real kubectl at it
