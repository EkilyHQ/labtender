"""Read-only reconciliation of a delayed Bambu cancellation notice.

The signed journal and the printer retain their original evidence. Neither a
filename, a vote among observers nor a generic failure proves cancellation.
"""
import re
from collections import Counter

from diagnostics import FAILED, HMS_MESSAGE, number_code
from print_history import identifier, matching_counters

JOB = re.compile(r"[0-9a-f]{24}")


def alerts(row, *, failed=False):
    """Keep HMS notices. A specific printing error must never be suppressed."""
    errors = row.get("errors")
    if not isinstance(errors, list) or failed != (FAILED in errors):
        return None
    codes = set()
    for message in errors:
        if message == FAILED:
            continue
        match = isinstance(message, str) and HMS_MESSAGE.fullmatch(message)
        if not match:
            return None
        codes.add(match[1].upper())
    return codes


def corrected(record):
    """Recognize the exact database edit made by History.correct_cancel.

    The original conflict contains both signed observations from the same
    source. Require that only its terminal state and messages changed.
    """
    value = record["value"]
    pair = value.get("conflict")
    if (value.get("status") != "review" or not isinstance(pair, list) or len(pair) != 2
            or not all(isinstance(v, dict) for v in pair)):
        return None
    old, new = pair
    job = old.get("job")
    source = record.get("source")
    if (not isinstance(job, str) or not JOB.fullmatch(job) or old.get("status") != "failed"
            or not source or source != record.get("author") or source != old.get("origin")
            or not old.get("generation")
            or not old.get("physical") or value != dict(old, status="review", conflict=pair)):
        return None
    a, b = old.get("row"), new.get("row")
    if (not isinstance(a, dict) or not isinstance(b, dict) or a.get("state") != "FAILED"
            or a.get("open") is not False or not a.get("task") or not a.get("id")
            or not all(isinstance(a.get(k), (int, float)) for k in ("first", "ended", "seen"))
            or not 0 < a["first"] <= a["ended"] <= a["seen"]
            or a.get("format") or b != dict(a, state="CANCELLED", errors=b.get("errors"))):
        return None
    prior, current = alerts(a, failed=True), alerts(b)
    if prior is None or current is None or not prior <= current:
        return None
    expected = dict(old, status="cancelled", row=b)
    if (stats := old.get("stat")) is not None:
        if not isinstance(stats, dict) or stats.get("state") != "FAILED":
            return None
        expected["stat"] = dict(stats, state="CANCELLED")
    if new == expected:
        return dict(record, value=new)


def last_cancellations(events):
    """Index the latest physical run only. A reused device job ID is ambiguous."""
    latest, seen, until = {}, Counter(), {}
    for event in events:  # coalesce orders runs by their first observation
        v = event["value"]
        key, job = v["physical"], v.get("job")
        latest.pop(key, None)
        row = v["row"]
        # A different unmerged run at the same time is not an earlier run.
        previous = until.get(key, 0)
        until[key] = max(previous, row.get("ended") or row.get("seen") or row["first"])
        if not isinstance(job, str) or not JOB.fullmatch(job):
            continue
        seen[key, job] += 1
        if (row["first"] > previous and seen[key, job] == 1
                and v["status"] == "cancelled" and not event.get("review")
                and row.get("state") == "CANCELLED" and row.get("open") is False
                and row.get("ended") and not row.get("format") and alerts(row) is not None):
            latest[key] = v
    return latest


def display(row, data, last):
    """A fresh adapter may report FAILED again after dismissing the cancel code."""
    if (not last or data.get("gcode_state") != "FAILED" or number_code(data.get("print_error")) != 0
            or last["job"] != identifier(data) or alerts(row, failed=True) is None):
        return row
    prior = last["row"]
    task = data.get("subtask_name") or data.get("gcode_file")
    if (not task or task != row.get("task") or task != prior.get("task")
            or row["updated"] < prior["ended"]
            or not matching_counters(prior, row.get("layer"), row.get("layers"), row.get("progress"))):
        return row
    # A display correction cannot authorize a command or clear a live alert.
    return dict(row, state="CANCELLED", canReprint=False,
                errors=[msg for msg in row["errors"] if msg != FAILED])
