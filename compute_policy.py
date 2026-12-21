"""Reviewed plugin declarations and scheduler policy, independent of the transport.

The coordinator and the receiving host both apply the hard floor. Neither
waiting, a request from a paired host, nor a provider can lower it.
"""
from dataclasses import dataclass
from math import isfinite

from compute_profile import MIB, public as public_profile


@dataclass(frozen=True)
class Requirements:
    memory: int = 64
    disk: int = 8
    cpu: int = 95
    workstation: bool = False


@dataclass(frozen=True)
class Policy:
    requirements: Requirements
    # CPU single/multi, classifier, RAM, data locality and network
    weights: tuple[int, int, int, int, int, int]
    seconds_per_mb: float
    priority: int = 30
    thresholds: tuple[tuple[int, int], ...] = ((0, 0),)
    wait_timeout: int | None = 90

    def __post_init__(self):
        if (len(self.weights) != 6 or sum(self.weights) != 100 or min(self.weights) < 0
                or not self.thresholds or self.thresholds[0][0] != 0
                or not 0 < self.seconds_per_mb <= 3600
                or any(t < 0 or not 0 <= n <= 1000 for t, n in self.thresholds)
                or any(b <= a or m > n for (a, n), (b, m) in zip(self.thresholds, self.thresholds[1:]))):
            raise ValueError("Invalid scheduling policy")

    def tier(self, age):
        minimum = self.thresholds[0][1]
        for after, score in self.thresholds:
            if age < after:
                return minimum, after - age
            minimum = score
        return minimum, None

    def priority_at(self, age):
        # No cap. Even continuous new interactive requests must eventually
        # yield the next free worker to one old background job.
        return self.priority + int(max(0, age) / 30)


FLOORS = {
    "slice": Requirements(512, 768, 95),
    "filament-analysis": Requirements(128, 600, 60),
    "bed-train": Requirements(4096, 768, 65, workstation=True),
    "bed-infer": Requirements(),
}

SLICE = Policy(FLOORS["slice"], (30, 35, 0, 20, 10, 5), 3)
ANALYSIS = Policy(FLOORS["filament-analysis"], (35, 15, 0, 15, 25, 10), .95, 0,
                  ((0, 600), (60, 300), (300, 100), (900, 0)), None)
TRAIN = Policy(FLOORS["bed-train"], (5, 10, 50, 25, 5, 5), 6, 10,
               ((0, 800), (600, 500), (3600, 300)), None)
INFER = Policy(FLOORS["bed-infer"], (25, 5, 45, 15, 5, 5), .5, 40)
DEFAULTS = {"slice": SLICE, "filament-analysis": ANALYSIS, "bed-train": TRAIN, "bed-infer": INFER}
LIMITS = dict(maxCpu=100, minMemory=64, minDisk=8, offload=True)


def limits(value):
    if (not isinstance(value, dict) or set(value) != set(LIMITS)
            or type(value["offload"]) is not bool
            or any(type(value[k]) is not int or not low <= value[k] <= high
                   for k, low, high in (("maxCpu", 5, 100), ("minMemory", 64, 2**24),
                                        ("minDisk", 8, 2**30)))):
        raise ValueError("Invalid host limits")
    return {k: value[k] for k in LIMITS}


def hard(row, policy):
    """Returns a user-facing reason, or the empty string on admission."""
    m = row["compute"]
    if not m:
        return "没有可靠的资源读数"
    base = FLOORS[row["capability"]]
    ask = policy.requirements
    host = m.get("limits", LIMITS)
    if (base.workstation or ask.workstation) and m.get("class") != "workstation":
        return "需要工作站级主机"
    if row.get("blocked"):
        return row["blocked"]
    if row["busy"]:
        return "主机忙碌"
    memory = max(base.memory, ask.memory, host["minMemory"])
    if m["memory"] < memory:
        return f"可用内存不足 {memory} MiB"
    disk = max(base.disk, ask.disk, host["minDisk"])
    if m["free"] < disk:
        return f"磁盘剩余不足 {disk} MiB"
    if m["cpu"] >= min(base.cpu, ask.cpu, host["maxCpu"]):
        return "CPU 负载较高"
    return ""


def hardware(m):
    # Before calibration only, use a coarse prior for placement. It is
    # deliberately never advertised as a measured benchmark.
    profile = public_profile(m.get("profile"))
    if profile:
        return profile["single"], profile["multi"], profile["ai"]
    base = min(900, m["cores"] * 115)
    if m.get("class") == "board":
        base = min(base, 90)
    return base, base, base


def points(row, policy):
    m = row["compute"]
    route = row["transport"]
    cpu = 1 - m["cpu"] / 100
    single, multi, ai = hardware(m)
    factors = (single * cpu, multi * cpu, ai * cpu, min(1000, m["memory"] / 8),
               1000 if route == "local" else 0,
               {"local": 1000, "lan": 850, "tailscale": 300, "relay": 180 / row.get("relays", 1)}[route])
    performance = sum(w * v for w, v in zip(policy.weights[:3], factors[:3])) / max(1, sum(policy.weights[:3]))
    total = sum(w * v for w, v in zip(policy.weights, factors)) / 100
    return round(performance), round(total)


def rank(row, policy, history, size, age, queue=0):
    reason = hard(row, policy)
    if reason:
        return None, reason
    performance, weighted = points(row, policy)
    minimum, _ = policy.tier(age)
    # A small local plate can cost less than setting up a signed transfer.
    tiny = (row["capability"] == "filament-analysis" and row["transport"] == "local"
            and size <= MIB // 4)
    if not tiny and performance < minimum:
        return None, f"当前性能 {performance} 分，暂需 {minimum} 分"
    eta = history.estimate(row, size, weighted, policy.seconds_per_mb, queue)
    if not isfinite(eta["total"]):
        return None, "无法估算完成时间"
    return (eta, weighted), ""
