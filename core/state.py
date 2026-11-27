"""State persistence: load/save cluster state to a JSON file.

The whole simulated cluster lives in one dict:
{
  "nodes": [...],
  "namespaces": [...],
  "resources": {"pods": [...], "deployments": [...], ...},
  "events": [...]
}
"""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

DEFAULT_STATE_FILE = Path(__file__).resolve().parent.parent / "state.json"

# ClusterIP service pool: 10.96.0.0/12 is what real kubeadm uses.
SERVICE_CIDR = "10.96.0.0"
POD_CIDR = "10.244.0.0"


class StateStore:
    """Load, mutate and atomically persist the simulated cluster state."""

    def __init__(self, path: Path | str | None = None) -> None:
        self.path = Path(path) if path else DEFAULT_STATE_FILE

    # ---------- persistence ----------
    def load(self) -> dict[str, Any]:
        """Load state from disk; seed a fresh cluster if missing/corrupt."""
        if not self.path.exists():
            return self._fresh()
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or "resources" not in data:
                return self._fresh()
            return data
        except (json.JSONDecodeError, OSError):
            # corrupt state -> do not crash the CLI, start over
            return self._fresh()

    def save(self, state: dict[str, Any]) -> None:
        """Atomically write state (tmp file + rename) so a crash never
        leaves a half-written JSON behind."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(self.path.parent), suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(state, f, indent=1, ensure_ascii=False)
            os.replace(tmp, self.path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)

    def reset(self) -> dict[str, Any]:
        """Wipe state and re-seed a fresh cluster."""
        state = self._fresh()
        self.save(state)
        return state

    # ---------- seeding ----------
    @staticmethod
    def _fresh() -> dict[str, Any]:
        """A brand-new cluster: control plane + 3 worker nodes."""
        return {
            "nodes": [
                {
                    "name": "controlplane",
                    "roles": "control-plane",
                    "cpu": "4",
                    "memoryGi": 8,
                    "allocatableCpuMillicores": 3500,
                    "allocatableMemoryMi": 7000,
                    "usedCpuMillicores": 0,
                    "usedMemoryMi": 0,
                    "internalIP": "192.168.1.10",
                    "version": "v1.29.4",
                    "status": "Ready",
                },
                {
                    "name": "worker-1",
                    "roles": "worker",
                    "cpu": "2",
                    "memoryGi": 4,
                    "allocatableCpuMillicores": 1800,
                    "allocatableMemoryMi": 3200,
                    "usedCpuMillicores": 0,
                    "usedMemoryMi": 0,
                    "internalIP": "192.168.1.11",
                    "version": "v1.29.4",
                    "status": "Ready",
                },
                {
                    "name": "worker-2",
                    "roles": "worker",
                    "cpu": "2",
                    "memoryGi": 4,
                    "allocatableCpuMillicores": 1800,
                    "allocatableMemoryMi": 3200,
                    "usedCpuMillicores": 0,
                    "usedMemoryMi": 0,
                    "internalIP": "192.168.1.12",
                    "version": "v1.29.4",
                    "status": "Ready",
                },
                {
                    "name": "worker-3",
                    "roles": "worker",
                    "cpu": "2",
                    "memoryGi": 4,
                    "allocatableCpuMillicores": 1800,
                    "allocatableMemoryMi": 3200,
                    "usedCpuMillicores": 0,
                    "usedMemoryMi": 0,
                    "internalIP": "192.168.1.13",
                    "version": "v1.29.4",
                    "status": "Ready",
                },
            ],
            "namespaces": ["default", "kube-system"],
            "resources": {
                "pods": [],
                "deployments": [],
                "services": [],
                "configmaps": [],
                "secrets": [],
            },
            "events": [],
            "counters": {"clusterIP": 1, "podIP": 1, "usedIPs": {}},
        }

    # ---------- ClusterIP / PodIP allocation ----------
    def next_cluster_ip(self, state: dict[str, Any]) -> str:
        """Allocate a ClusterIP from the service pool (10.96.x.y)."""
        n = state["counters"]["clusterIP"]
        state["counters"]["clusterIP"] = n + 1
        return f"10.96.{n // 250}.{n % 250 + 1}"

    def release_cluster_ip(self, state: dict[str, Any], ip: str) -> None:
        """IP release is a no-op with a monotonic allocator; kept for API
        symmetry and so delete-service has a hook point."""
        _ = (state, ip)

    def next_pod_ip(self, state: dict[str, Any], node: str) -> str:
        """Allocate a pod IP per node (10.244.<nodeIdx>.<seq>)."""
        node_idx = {"worker-1": 1, "worker-2": 2, "worker-3": 3}.get(node, 9)
        seq = state["counters"].get("usedIPs", {}).get(node, 0) + 1
        state["counters"].setdefault("usedIPs", {})[node] = seq
        return f"10.244.{node_idx}.{seq + 2}"
