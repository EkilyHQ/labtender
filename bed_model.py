"""Camera-specific, bounded, data-only classifier. No code or object deserialization.

The trainer receives low-resolution descriptors, never paths, EXIF, printer
credentials, job names or original frames. The inference runtime only needs
Pillow and the standard library. No decision is a print authorization.
"""

import io
import json
import math
import re
import statistics
from base64 import b64decode, b64encode
from hashlib import sha256

import compute_policy

from PIL import Image, ImageFilter, ImageStat

LABELS = ("clear", "occupied")
VERSION = "bed-linear-1"
PLANE = 16 * 12
FEATURES = 4 * PLANE
DIGEST = re.compile("[a-f0-9]{64}")
MAX_ROWS = 500
MAX_MODEL = 64 * 1024
METRICS = (
    "total",
    "dark",
    "flat",
    "ungrouped",
    "unlabeled",
    "similar",
    "conflicts",
    "train",
    "trainOccupied",
    "validation",
    "groups",
    "validationGroups",
    "occupiedGroups",
    "occupied",
    "falseClear",
    "correct",
    "uncertain",
    "clearHits",
    "linkedByTime",
)
REASONS = ("dark", "flat", "unfamiliar", "weak", "validation", "match")


class Invalid(ValueError):
    """Only static, safe messages from this module are returned to the user."""


def check(value, message="模型或样本格式不正确"):
    if not value:
        raise Invalid(message)


def encode(data):
    return json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def digest(data):
    return sha256(data).hexdigest()


def fingerprint(row):
    return digest(encode(row))


def describe(raw):
    check(0 < len(raw) <= 320 * 1024)
    with Image.open(io.BytesIO(raw), formats=("JPEG",)) as source:
        check(0 < min(source.size) and max(source.size) <= 1024)
        source.draft("RGB", (96, 72))
        rgb = source.convert("RGB").resize((96, 72), Image.Resampling.BOX)
    gray = rgb.convert("L")
    info = ImageStat.Stat(gray)
    if info.mean[0] < 32 or sum(gray.histogram()[55:]) < 96 * 72 * 0.05:
        return "dark", None
    if info.stddev[0] < 10 or info.mean[0] > 242:
        return "flat", None
    edge = gray.filter(ImageFilter.FIND_EDGES).crop((1, 1, 95, 71))
    _, cb, cr = rgb.convert("YCbCr").split()
    return "ok", b"".join(p.resize((16, 12), Image.Resampling.BOX).tobytes() for p in (gray, edge, cb, cr))


def near(a, b):
    # Check both overall difference and local exceptions, including a small
    # bright part on an otherwise identical plate. No label-based splitting.
    diff = 0
    for i in range(PLANE):
        d = abs(a[i] - b[i])
        diff += d
        if d >= 18 or diff > 2.5 * PLANE:
            return False
    return sum(abs(x - y) for x, y in zip(a[PLANE:], b[PLANE:])) < 3 * 3 * PLANE


def group(row, runs):
    """Prefer an existing reference. A time match is only accepted if unique."""
    task = row["task"]
    stamp = row["captured"]
    matches = []
    for ident, first, last, ended in runs:
        if row["origin"] == "printing":
            yes = first - 15 <= stamp <= (ended or last) + 15
        elif row["source"] == "auto":
            yes = ended is not None and ended - 45 <= stamp <= ended + 1150
        else:
            yes = row["origin"] != "manual" and stamp - 10 <= first <= stamp + 300
        if yes:
            matches.append(ident)
    # A preflight's record can point to a historical *source*, not the new
    # execution. Use both as constraints and join overlapping sets below.
    keys = []
    if len(matches) == 1:
        keys.append("record/" + str(matches[0]))
    for field in ("record", "entry"):
        if task.get(field):
            keys.append(field + "/" + str(task[field]))
    # A slice hash alone cannot link preflight to the actual execution.
    # Keep unmatched images out of both sets, even when the file is known.
    return keys, len(matches) == 1


def features(rows, image, runs, camera):
    """Build one source's training packet while honoring active collection scope."""
    counts = dict.fromkeys(METRICS, 0)
    records = []
    for row in rows:
        if not row["shared"] or row["trashed"] or row["excluded"]:
            continue
        counts["total"] += 1
        check(counts["total"] <= MAX_ROWS, "照片过多，请先整理数据集")
        if row["label"] not in LABELS:
            counts["unlabeled"] += 1
            continue
        raw = image(row["id"])
        check(raw and digest(raw) == row["sha256"], "照片已变更，请重新读取")
        quality, vector = describe(raw)
        if not vector:
            counts[quality] += 1
            continue
        keys, inferred = group(row, runs)
        if not keys:
            counts["ungrouped"] += 1
            continue
        counts["linkedByTime"] += int(inferred)
        records.append(
            [sorted({digest(k.encode()) for k in keys}), row["label"], b64encode(vector).decode("ascii")]
        )
    return encode(dict(version=VERSION, camera=camera, rows=records, counts=counts))


def validation_groups(groups, rows):
    """Stratify whole jobs using label counts only, before fitting any model."""
    per_job = {k: [0, 0] for k in groups}
    for k, label, _ in rows:
        per_job[k][LABELS.index(label)] += 1
    clear, occupied = map(sum, zip(*per_job.values()))
    n = len(groups)
    hold = set()
    held_clear = held_occupied = 0
    for step in range(1, math.ceil(n / 4) + 1):
        candidates = []
        for k, (a, b) in per_job.items():
            if k in hold:
                continue
            x, y = held_clear + a, held_occupied + b
            if clear - x < 3 or occupied - y < 3:
                continue
            # Aim for the same *fraction* of each class, even if one is rare.
            # Integer arithmetic and the opaque key make ties repeatable across hosts.
            error = ((x * n - step * clear) * occupied) ** 2 + ((y * n - step * occupied) * clear) ** 2
            candidates.append((error, k, x, y))
        if not candidates:
            break
        _, key, held_clear, held_occupied = min(candidates)
        hold.add(key)
    check(len(hold) >= 2, "无法留出两组验证任务并保留每类至少 3 张训练照片，请继续标注不同任务")
    return hold


def split(records, counts):
    if not 0 < len(records) <= MAX_ROWS:
        raise Invalid("没有可按打印任务分组的标注照片")
    parents = {}

    def root(k):
        while parents[k] != k:
            parents[k] = parents[parents[k]]
            k = parents[k]
        return k

    entries = []
    for keys, label, value in records:
        check(isinstance(keys, list) and 1 <= len(keys) <= 3 and label in LABELS)
        for k in keys:
            check(DIGEST.fullmatch(k))
            parents.setdefault(k, k)
            left, right = sorted((root(k), root(keys[0])))
            parents[right] = left
        check(len(value) == 4 * ((FEATURES + 2) // 3))
        vector = b64decode(value, validate=True)
        check(len(vector) == FEATURES)
        entries.append((keys[0], label, vector))
    entries = sorted((root(k), label, v) for k, label, v in entries)
    # Remove near twins before splitting so no retained pair straddles folds.
    # A contradictory pair is discarded on both sides, not silently relabeled.
    kept = []
    conflict = set()
    for k, label, vector in entries:
        dup = next((i for i, (_, _, v) in enumerate(kept) if near(vector, v)), None)
        if dup is None:
            kept.append((k, label, vector))
        elif kept[dup][1] == label:
            counts["similar"] += 1
        else:
            counts["conflicts"] += 1 + int(dup not in conflict)
            conflict.add(dup)
    rows = [r for i, r in enumerate(kept) if i not in conflict]
    groups = sorted({k for k, _, _ in rows})
    check(len(groups) >= 6, "独立打印任务不足，至少需要 6 组，请继续标注")
    hold = validation_groups(groups, rows)
    train = [(y, x) for k, y, x in rows if k not in hold]
    valid = [(y, x) for k, y, x in rows if k in hold]
    check(
        all(sum(y == label for y, _ in train) >= 3 for label in LABELS),
        "去重和分组后，训练集的空板与有物品照片各需至少 3 张",
    )
    counts.update(
        train=len(train),
        trainOccupied=sum(y == "occupied" for y, _ in train),
        validation=len(valid),
        groups=len(groups),
        validationGroups=len(hold),
        occupiedGroups=len({k for k, y, _ in rows if k in hold and y == "occupied"}),
    )
    return train, valid


def normalized(x, center, scale):
    return [max(-4, min(4, (a - b) / c)) for a, b, c in zip(x, center, scale)]


def sigmoid(z):
    return 1 / (1 + math.exp(-max(-40, min(40, z))))


def dot(x, weights):
    return sum(a * w for a, w in zip(x, weights))


def fit(rows, report):
    # Regularized balanced logistic regression. Bound both standardized outliers
    # and the step size. No image files or individual feature vectors in a model.
    center = [statistics.fmean(col) for col in zip(*(x for _, x in rows))]
    scale = [
        max(10, math.sqrt(statistics.fmean((v - c) ** 2 for v in col)))
        for c, col in zip(center, zip(*(x for _, x in rows)))
    ]
    totals = {k: sum(y == k for y, _ in rows) for k in LABELS}
    train = [(int(y == "occupied"), 0.5 / totals[y], normalized(x, center, scale)) for y, x in rows]
    weights = [0.0] * FEATURES
    bias = 0.0
    step = 1.2 / max(1, max(dot(x, x) for _, _, x in train))
    for epoch in range(64):
        gradient = [0.0] * FEATURES
        intercept = 0.0
        for target, importance, x in train:
            delta = (target - sigmoid(bias + dot(x, weights))) * importance
            intercept += delta
            for j, v in enumerate(x):
                gradient[j] += delta * v
        weights = [w + step * (g - 0.05 * w) for w, g in zip(weights, gradient)]
        bias += 0.8 * intercept
        report("training", 20 + epoch)
    return dict(center=center, scale=scale, weights=weights, bias=bias)


def decide(model, vector, *, validating=False):
    x = normalized(vector, model["center"], model["scale"])
    p = sigmoid(model["bias"] + dot(x, model["weights"]))
    label, reason = "uncertain", "weak"
    novelty = sum(abs(a - b) / c > 4 for a, b, c in zip(vector, model["center"], model["scale"]))
    if novelty > FEATURES // 16:
        reason = "unfamiliar"
    elif p >= 0.80:
        label, reason = "occupied", "match"
    elif p <= 0.05:
        if validating or clear_allowed(model["metrics"]):
            label, reason = "clear", "match"
        else:
            reason = "validation"
    return dict(label=label, reason=reason, strength=round(100 * max(p, 1 - p)))


def clear_allowed(metrics):
    return (
        metrics["occupiedGroups"] >= 3
        and metrics["occupied"] >= 3
        and metrics["falseClear"] == 0
        and metrics["clearHits"] >= 1
        and metrics["validationGroups"] >= 2
    )


def infer(model, raw):
    quality, vector = describe(raw)
    if not vector:
        return dict(label="uncertain", reason=quality, strength=None)
    return decide(model, vector)


def check_counts(metrics):
    check(
        isinstance(metrics, dict)
        and set(metrics) == set(METRICS)
        and all(type(v) is int and 0 <= v <= MAX_ROWS for v in metrics.values())
    )


def validate(raw, camera=None):
    check(0 < len(raw) <= MAX_MODEL)
    doc = json.loads(raw)
    check(
        isinstance(doc, dict)
        and set(doc) == {"version", "camera", "source", "metrics", "bias", "weights", "scale", "center"}
    )
    check(doc["version"] == VERSION and DIGEST.fullmatch(doc["camera"]) and DIGEST.fullmatch(doc["source"]))
    check(not camera or camera == doc["camera"], "模型不属于这台打印机")
    check(encode(doc) == raw)
    m = doc["metrics"]
    check_counts(m)
    check(
        3 <= m["trainOccupied"] <= m["train"] - 3
        and m["groups"] >= 6
        and 2 <= m["validationGroups"] <= m["validation"]
        and m["groups"] <= m["train"] + m["validation"]
        and m["falseClear"] <= m["occupied"] <= m["validation"]
        and m["occupiedGroups"] <= min(m["occupied"], m["validationGroups"])
        and m["groups"] - m["validationGroups"] <= m["train"]
        and m["groups"] > m["validationGroups"]
        and m["clearHits"] <= min(m["correct"], m["validation"] - m["occupied"])
        and m["correct"] + m["falseClear"] + m["uncertain"] <= m["validation"]
        and sum(
            m[k]
            for k in ("train", "validation", "dark", "flat", "ungrouped", "unlabeled", "similar", "conflicts")
        )
        == m["total"]
    )
    for field, minimum, maximum in (("weights", -100, 100), ("scale", 10, 255), ("center", 0, 255)):
        values = doc[field]
        check(
            isinstance(values, list)
            and len(values) == FEATURES
            and all(type(v) in (float, int) and minimum <= v <= maximum for v in values)
        )
    check(type(doc["bias"]) in (float, int) and -100 <= doc["bias"] <= 100)
    return doc


def evaluate(model, validation, metrics):
    for label, vector in validation:
        predicted = decide(model, vector, validating=True)["label"]
        metrics["occupied"] += int(label == "occupied")
        metrics["falseClear"] += int(label == "occupied" and predicted == "clear")
        metrics["correct"] += int(label == predicted)
        metrics["clearHits"] += int(label == predicted == "clear")
        metrics["uncertain"] += int(predicted == "uncertain")


def verify_result(packet, raw, camera):
    model = validate(raw, camera)
    check(model["source"] == digest(packet))
    doc = json.loads(packet)
    metrics = doc["counts"]
    _, validation = split(doc["rows"], metrics)
    evaluate(model, validation, metrics)
    check(metrics == model["metrics"])


class Trainer:
    policy = compute_policy.TRAIN
    id, name, capability, version = "bed-trainer", "清床模型训练", "bed-train", "1.0.0"

    @staticmethod
    def validate(values):
        check(set(values) == {"provider", "camera"} and DIGEST.fullmatch(values["camera"]))
        return values

    def run(self, raw, opts, report):
        check(0 < len(raw) <= 1024 * 1024)
        doc = json.loads(raw)
        check(
            set(doc) == {"version", "camera", "rows", "counts"}
            and doc["version"] == VERSION
            and doc["camera"] == opts["camera"]
        )
        metrics = doc["counts"]
        check_counts(metrics)
        check(
            all(
                metrics[k] == 0
                for k in (
                    "train",
                    "trainOccupied",
                    "validation",
                    "groups",
                    "validationGroups",
                    "occupiedGroups",
                    "occupied",
                    "falseClear",
                    "correct",
                    "uncertain",
                    "clearHits",
                    "similar",
                    "conflicts",
                )
            )
        )
        report("checking", 10)
        train, validation = split(doc["rows"], metrics)
        model = fit(train, report)
        report("validating", 88)
        evaluate(model, validation, metrics)
        data = encode(
            dict(**model, metrics=metrics, camera=doc["camera"], version=VERSION, source=digest(raw))
        )
        validate(data, doc["camera"])
        return data


class Inspector:
    policy = compute_policy.INFER
    id, name, capability, version = "bed-inspector", "清床辅助判断", "bed-infer", "1.0.0"

    def __init__(self, store):
        self.store = store

    @staticmethod
    def validate(values):
        check(
            set(values) == {"provider", "camera", "operation", "version"}
            and values["operation"] in ("install", "infer")
            and DIGEST.fullmatch(values["camera"])
            and DIGEST.fullmatch(values["version"])
        )
        return values

    def run(self, raw, opts, report):
        camera, version = opts["camera"], opts["version"]
        if opts["operation"] == "install":
            report("validating", 65)
            check(digest(raw) == version, "模型摘要不符")
            validate(raw, camera)
            # Delivery never changes which version a receiver has selected.
            self.store.put(raw, camera)
            return encode({"installed": version})
        report("inferring", 45)
        model = self.store.load(camera, version)
        return encode(infer(model, raw))
