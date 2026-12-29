"""Disposable, installation-local index for a previously verified decision prefix.

SQLite supplies a consistent read view. The normal vault seals the cache, including
the digest of *every encrypted row* in the certified prefix. Never deserialize code,
copy a cache over the network, or cache a promise, pending event or live witness.
"""
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import sqlite3
import zlib

from cryptography.exceptions import InvalidTag

from studio_consensus import slot_key, valid_position
from studio_members import require
from studio_plans import Index
from studio_store import decode, encode

SCOPE = "local-replay"
KEY = "index-1"
STEP = 64
LIMIT = 32 * 1024 * 1024
CACHE_ERRORS = (ValueError, TypeError, LookupError, AttributeError, OverflowError,
                OSError, RecursionError, InvalidTag, sqlite3.Error, zlib.error)


@lru_cache(maxsize=1)
def build():
    """Don't carry decisions across changes to the validators or reducers."""
    root = Path(__file__).resolve().parent
    files = sorted(root.glob("studio*.py")) + [root / "file_folders.py"]
    release = root / "RELEASE.json"
    if release.is_file():
        files.append(release)
    digest = hashlib.sha256()
    for file in files:
        require(not file.is_symlink())
        digest.update(file.name.encode() + b"\0")
        digest.update(hashlib.sha256(file.read_bytes()).digest())
    return digest.hexdigest()


def fingerprint(vault, slot):
    """Keep row boundaries and exact keys in the digest. No decryption on a hit."""
    h = hashlib.sha256()
    n = 0
    for n, (ident, blob) in enumerate(vault.db.execute(
            "SELECT ident,value FROM records WHERE scope='log' AND ident<=? ORDER BY ident",
            (slot_key(slot),)), 1):
        require(ident == slot_key(n))
        h.update(ident.encode())
        h.update(len(blob).to_bytes(8, "big"))
        h.update(blob)
    require(n == slot)
    return h.hexdigest()


# JSON objects keep their insertion order. Only JSON arrays carry type tags,
# including arrays coming from users. No key or string can select a decoder.
def _pack(value):
    if type(value) is dict:
        if all(type(k) is str for k in value):
            return {k: _pack(v) for k, v in value.items()}
        return ["map", [[_pack(k), _pack(v)] for k, v in value.items()]]
    if type(value) in (list, tuple, set):
        return [type(value).__name__, [_pack(v) for v in value]]
    require(value is None or type(value) in (str, int, float, bool))
    return value


def _unpack(value):
    if isinstance(value, dict):
        return {k: _unpack(v) for k, v in value.items()}
    if not isinstance(value, list):
        return value
    kind, items = value
    if kind == "map":
        return {_unpack(k): _unpack(v) for k, v in items}
    return {"list": list, "set": set, "tuple": tuple}[kind](_unpack(v) for v in items)


def fields(index):
    data = vars(index).copy()
    data.pop("_file_lookup", None)  # derived from records on demand
    data["directory"] = vars(index.directory)
    return data


def capture(journal):
    """Called on a freshly reconstructed, unpublished Index within the same read."""
    index = journal.state
    require(index.slot > 0 and journal.vault.db.in_transaction)
    body = json.dumps(_pack(fields(index)), ensure_ascii=False,
                      separators=(",", ":"), allow_nan=False).encode()
    require(len(body) <= LIMIT)
    return dict(build=build(), member=journal.log.version, position=journal.position(),
                prefix=fingerprint(journal.vault, index.slot), body=encode(zlib.compress(body, 1)))


def restore(journal):
    vault, log = journal.vault, journal.log
    row = vault.db.execute("SELECT length(value) FROM records WHERE scope=? AND ident=?",
                           (SCOPE, KEY)).fetchone()
    if not row or row[0] > LIMIT:
        return
    cache = vault.get(SCOPE, KEY)
    pos = cache["position"]
    current = vault.get("system", "position")
    require(valid_position(pos) and valid_position(current) and 0 < pos[0] <= current[0]
            and cache["member"] == log.version and cache["build"] == build()
            and cache["prefix"] == fingerprint(vault, pos[0]))
    decoder = zlib.decompressobj()
    raw = decoder.decompress(decode(cache["body"]), LIMIT + 1)
    require(len(raw) <= LIMIT and decoder.eof and not decoder.unused_data)
    data = _unpack(json.loads(raw))
    state = Index(log)
    require(data.keys() == vars(state).keys() and data["group"] == log.group
            and data["founder"] == state.founder and [data["slot"], data["head"]] == pos)
    directory = data.pop("directory")
    require(directory.keys() == vars(state.directory).keys())
    vars(state.directory).update(directory)
    vars(state).update(data)
    return state


def open_journal(journal):
    vault = journal.vault
    record = None
    with vault.reading():
        journal._authorize()
        require(vault.floor == vault.get("system", "floor", [0, ""]))
        try:
            state = restore(journal)
        except CACHE_ERRORS:
            state = None
        if state is not None:
            journal.state = state
            journal.restored = state.slot
        # Errors in the real log, event heads or authorization must propagate.
        journal._replay()
        if journal.state.slot - journal.restored >= STEP:
            try:
                record = capture(journal)
            except CACHE_ERRORS:
                pass
    if record is not None:
        try:
            with vault.atomic():
                if (vault.floor == vault.get("system", "floor") and not vault.get("system", "revoked")
                        and journal.position() == vault.get("system", "position")):
                    vault.put(SCOPE, KEY, record)
        except CACHE_ERRORS:
            # Running low on space must not keep an otherwise usable board offline.
            pass
