"""Ignore retired bindings without changing the stored rows or their history.

Never guess from a user-visible name, host address or local device ID. Old
hosts may still send these rows through a relay or a saved snapshot.
"""

import hashlib
import json


def retired_template(spec):
    return isinstance(spec, dict) and (
        spec.get("driver") == "udp-status" or spec.get("profile") == "makera-cnc"
    )


def retired(row):
    if not isinstance(row, dict):
        return False  # Leave invalid input for the caller's normal validation.
    key = row.get("templateId")
    return (row.get("kind") == "cnc" or row.get("model") == "Makera CNC"
            or retired_template(row)
            or isinstance(key, str) and key.split("@", 1)[0].split(":")[-1] == "makera-cnc")


def devices(rows):
    """Filter the display copy. Wire deltas still index the full list."""
    return [row for row in rows if not retired(row)]


def versioned_id(slug, spec):
    encoded = json.dumps(spec, sort_keys=True, separators=(",", ":")).encode()
    return slug + "@" + hashlib.sha256(encoded).hexdigest()[:24]


def archived_bindings(config):
    """A subscription can reuse a slug. Only its exact retired revision is inert."""
    hidden = {}

    def collect(library, prefix=""):
        specs = library.get("templates") if isinstance(library, dict) else None
        if isinstance(specs, dict):
            for slug, spec in specs.items():
                if isinstance(slug, str) and retired_template(spec):
                    hidden[versioned_id(prefix + slug, spec)] = spec

    collect(config.get("officialCatalog"))
    sources = config.get("templateSubscriptions")
    if isinstance(sources, dict):
        for sid, source in sources.items():
            if isinstance(sid, str) and isinstance(source, dict):
                collect(source.get("catalog"), sid + ":")
    return hidden


def configured(config):
    """Return original row objects. Writers still persist the full original list."""
    rows = config.get("devices", [])
    if not rows:
        return []
    hidden = set(archived_bindings(config))
    for library in (config.get("templates"), config.get("retainedTemplates")):
        if isinstance(library, dict):
            hidden.update(k for k, v in library.items() if retired_template(v))

    return [row for row in rows if not retired(row)
            and not (isinstance(row.get("templateId"), str) and row["templateId"] in hidden)]


def counts(rows, total):
    online = sum(bool(row.get("online")) for row in rows)
    issues = sum(
        bool(row.get("errors")) or row.get("state") in ("FAILED", "STOPPED")
        or row.get("accepting") is False
        for row in rows if row.get("online")
    )
    return dict(configured=total, online=online, offline=len(rows) - online,
                disabled=max(0, total - len(rows)), issues=issues)
