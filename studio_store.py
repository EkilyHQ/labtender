"""Private per-installation storage and one-recipient studio messages.

Nothing in this directory is a portable identity or an export.  A vault is
opened only with this installation's transport key and its signed group ID.
SQLite transactions include the acceptor's promise and the committed log.
"""
import base64
import contextlib
import hashlib
import json
import os
import secrets
import sqlite3
import time
import zlib
import tempfile
import threading
import functools
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

import studio_members as sm

RPC = "/manage/studio/exchange"
BLOCK = 256 * 1024
LIMIT = 1024 * 1024
MAX_MESSAGE = 680 * 1024
DOMAIN = b"studio-exchange-v1"
DATA = b"studio-vault-v1"


def encode(raw):
    return base64.b64encode(raw).decode("ascii")


def decode(value):
    return base64.b64decode(value, validate=True)


def pack_page(page):
    """Compress an opted-in read reply before encryption, never a ballot."""
    raw = sm.canonical(page)
    sm.require(len(raw) <= MAX_MESSAGE)
    if len(raw) >= 4096:
        compressed = encode(zlib.compress(raw, 1))
        if len(compressed) + 32 < len(raw):
            return {"zlib": compressed}
    return page


def unpack_page(page):
    """Only after the sealed response, sender, request nonce and purpose match."""
    if not isinstance(page, dict) or "zlib" not in page:
        return page
    sm.require(set(page) == {"zlib"} and isinstance(page["zlib"], str) and len(page["zlib"]) <= MAX_MESSAGE)
    decoder = zlib.decompressobj()
    try:
        raw = decoder.decompress(decode(page["zlib"]), MAX_MESSAGE + 1)
    except zlib.error as exc:
        raise ValueError("Invalid compressed page") from exc
    sm.require(len(raw) <= MAX_MESSAGE and decoder.eof and not decoder.unused_data)
    result = json.loads(raw)
    sm.require(isinstance(result, dict) and "zlib" not in result)
    return result


def seal(key, aad, raw):
    nonce = secrets.token_bytes(12)
    return nonce + AESGCM(key).encrypt(nonce, raw, aad)


def unseal(key, aad, box):
    return AESGCM(key).decrypt(box[:12], box[12:], aad)


def exchange_key(private, public, context):
    shared = private.exchange(X25519PublicKey.from_public_bytes(bytes.fromhex(public)))
    return sm.derive(shared, DOMAIN + hashlib.sha256(context).digest())


class Channel:
    """Mesh authenticates hops. This layer also protects data from the relay."""

    def __init__(self, key, ledger):
        self.key = key
        self.signer = sm.signer(key)
        self.me = sm.raw(self.signer).hex()
        self.log = ledger
        sm.require(self.me in ledger.active and ledger.active[self.me]["key"] == sm.raw(key).hex())
        self.seen = {}

    def packet(self, to, purpose, value, reply=""):
        sm.require(self.me != to and to in self.log.active)
        header = dict(group=self.log.group, membership=self.log.version, sender=self.me,
                      to=to, purpose=purpose, nonce=secrets.token_hex(16),
                      at=int(time.time()), reply=reply)
        aad = sm.canonical(header)
        raw = sm.canonical(value)
        sm.require(len(raw) <= MAX_MESSAGE)
        key = exchange_key(self.key, self.log.active[to]["key"], aad)
        packet = sm.signed(self.signer, DOMAIN, dict(**header, box=encode(seal(key, aad, raw))))
        return sm.canonical(packet), header["nonce"]

    def verified_envelope(self, sender, to, packet, *, reply="", purpose=None):
        """Check the sender and intended recipient without opening the payload.

        Relays may check a sealed reading. Only open() accepts it for use,
        after checking the local recipient, authentication tag and replay cache.
        """
        sm.require(len(packet) <= LIMIT and sender in self.log.active and sender != to)
        row = json.loads(packet)
        now = time.time()
        sm.require(set(row) == {"group", "membership", "sender", "to", "purpose", "at",
                                "nonce", "reply", "box", "signature"}
                   and row["group"] == self.log.group and row["membership"] == self.log.version
                   and row["sender"] == sender and row["to"] == to
                   and row["reply"] == reply and (purpose is None or row["purpose"] == purpose)
                   and isinstance(row["purpose"], str) and len(row["purpose"]) <= 32
                   and isinstance(row["at"], int) and abs(now - row["at"]) < 90
                   and sm.studio.NODE.fullmatch(row["nonce"]))
        sm.verify(sender, DOMAIN, row)
        return row

    def open(self, sender, packet, *, reply="", purpose=None):
        row = self.verified_envelope(sender, self.me, packet, reply=reply, purpose=purpose)
        now = time.time()
        row.pop("signature")
        box = decode(row.pop("box"))
        aad = sm.canonical(row)
        key = exchange_key(self.key, self.log.active[sender]["key"], aad)
        value = json.loads(unseal(key, aad, box))
        if len(self.seen) >= 512:
            self.seen = {k: v for k, v in self.seen.items() if v > now}
        token = sender, row["nonce"]
        sm.require(token not in self.seen and len(self.seen) < 16384)
        self.seen[token] = now + 181
        return row["purpose"], value, row["nonce"]


def synchronized(fn):
    @functools.wraps(fn)
    def guarded(self, *args, **kwargs):
        with self.mutex:
            if not self.db:
                raise ValueError("Closed studio")
            return fn(self, *args, **kwargs)
    return guarded


class Store:
    """Append-only decisions, encrypted projections and content-addressed blocks.

    The shared bytes are never stored in the ordinary library database.  A
    changed identity cannot open this database. Clearing a borrowed scope never
    removes a local independent original.
    """
    def __init__(self, directory, private, group, *, readonly=False):
        sm.require(sm.studio.SEAL.fullmatch(group))
        self.mutex = threading.RLock()
        self.unsafe = False
        self.readonly = readonly
        self.group = group
        self.owner = sm.raw(sm.signer(private)).hex()
        self.salt = sm.derive(private.private_bytes_raw(), DATA + bytes.fromhex(group))
        self.root = Path(directory) / "studio" / group
        self.path = self.root / (self.owner + ".sqlite3")
        self.marker = self.root / (self.owner + ".floor")
        self.keys = {}
        if readonly:
            # Verify an independent cold open without modifying the running
            # vault or relying on cached decrypted records.
            self.db = sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True, isolation_level=None)
            try:
                self.db.execute("BEGIN")
                self.floor = self.get("system", "floor")
                known = json.loads(unseal(self.key("floor"), b"advance", self.marker.read_bytes()))
                sm.require(self.floor and self.floor == known and self.get("system", "anchor") ==
                           dict(group=group, owner=self.owner))
            except BaseException:
                self.close()
                raise
            return
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path, isolation_level=None, timeout=2, check_same_thread=False)
        if os.name != "nt":
            self.path.chmod(0o600)
        self.db.executescript("""
            PRAGMA journal_mode=WAL;
            PRAGMA synchronous=FULL;
            PRAGMA secure_delete=ON;
            CREATE TABLE IF NOT EXISTS records(
                scope TEXT, ident TEXT, value BLOB NOT NULL, PRIMARY KEY(scope, ident)
            ) WITHOUT ROWID;
            CREATE TABLE IF NOT EXISTS pieces(
                sha TEXT, part INTEGER, value BLOB NOT NULL, PRIMARY KEY(sha, part)
            ) WITHOUT ROWID;
        """)
        try:
            with self.atomic():
                anchor = dict(group=group, owner=self.owner)
                if self.get("system", "anchor") is None:
                    sm.require(not self.marker.exists() and
                               not self.db.execute("SELECT 1 FROM records LIMIT 1").fetchone())
                    self.put("system", "anchor", anchor)
                sm.require(self.get("system", "anchor") == anchor)
            self.floor = self.get("system", "floor", [0, ""])
            if self.marker.exists():
                known = json.loads(unseal(self.key("floor"), b"advance", self.marker.read_bytes()))
                sm.require(self.floor == known or self.floor[0] > known[0])
                if self.floor != known:
                    self.mark(self.floor)
            else:
                sm.require(self.floor[0] <= 1)
                self.mark(self.floor)
        except BaseException:
            self.close()
            raise

    def mark(self, state):
        """An old database file cannot silently reinstate an earlier acceptor.

        The database is committed first. If interrupted during the rename,
        only a strictly newer durable state can repair the external marker.
        Never acknowledge a vote before both stores are durable.
        """
        self.unsafe = True
        raw = seal(self.key("floor"), b"advance", sm.canonical(state))
        fd, filename = tempfile.mkstemp(dir=self.root)
        try:
            with os.fdopen(fd, "wb") as output:
                output.write(raw)
                output.flush()
                os.fsync(output.fileno())
            os.replace(filename, self.marker)
            if os.name == "posix":
                fd = os.open(self.root, os.O_RDONLY)
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)
        finally:
            Path(filename).unlink(missing_ok=True)
        self.floor = state
        self.unsafe = False

    @contextlib.contextmanager
    def decision(self):
        with self.mutex:
            with self.atomic():
                sm.require(not self.unsafe and self.floor == self.get("system", "floor", [0, ""]))
                yield
                next_floor = [self.floor[0]+1, secrets.token_hex(16)]
                self.put("system", "floor", next_floor)
            self.mark(next_floor)

    @contextlib.contextmanager
    def atomic(self):
        with self.mutex:
            sm.require(self.db and not self.unsafe)
            self.db.execute("BEGIN IMMEDIATE")
            try:
                yield
                self.db.commit()
            except BaseException:
                self.db.rollback()
                raise

    def close(self):
        with self.mutex:
            if self.db is not None:
                self.db.close()
                self.db = None
                self.keys.clear()
                self.salt = None

    def key(self, scope):
        if scope not in self.keys:
            self.keys[scope] = sm.derive(self.salt, DATA + scope.encode())
        return self.keys[scope]

    def seal_record(self, scope, ident, value):
        return seal(self.key(scope), ident.encode(), sm.canonical(value))

    @synchronized
    def put(self, scope, ident, value):
        blob = self.seal_record(scope, ident, value)
        self.db.execute("INSERT OR REPLACE INTO records VALUES(?,?,?)", (scope, ident, blob))

    @synchronized
    def get(self, scope, ident, default=None):
        row = self.db.execute("SELECT value FROM records WHERE scope=? AND ident=?", (scope, ident)).fetchone()
        return json.loads(unseal(self.key(scope), ident.encode(), row[0])) if row else default

    @contextlib.contextmanager
    def reading(self):
        """Pin one SQLite snapshot across prefix validation, replay and event checks."""
        with self.mutex:
            sm.require(self.db and not self.unsafe)
            if self.db.in_transaction:
                yield
                return
            self.db.execute("BEGIN")
            try:
                yield
            finally:
                self.db.rollback()

    def items(self, scope, *, after=None):
        with self.mutex:
            sm.require(self.db)
            sql, args = "SELECT ident,value FROM records WHERE scope=?", (scope,)
            if after is not None:
                sql += " AND ident>?"
                args += (after,)
            for ident, blob in self.db.execute(sql + " ORDER BY ident", args):
                yield ident, json.loads(unseal(self.key(scope), ident.encode(), blob))

    @synchronized
    def drop(self, scope, ident=None):
        if ident is None:
            self.db.execute("DELETE FROM records WHERE scope=?", (scope,))
        else:
            self.db.execute("DELETE FROM records WHERE scope=? AND ident=?", (scope, ident))

    @synchronized
    def piece(self, sha, index):
        row = self.db.execute("SELECT value FROM pieces WHERE sha=? AND part=?", (sha, index)).fetchone()
        if row:
            return unseal(self.key("pieces"), sm.canonical([sha, index]), row[0])

    @synchronized
    def stage(self, sha, index, block):
        sm.require(sm.studio.SEAL.fullmatch(sha) and type(index) is int and 0 <= index < 32768
                   and 0 < len(block) <= BLOCK)
        if self.has(sha):
            return
        blob = seal(self.key("pieces"), sm.canonical([sha, index]), block)
        self.db.execute("INSERT OR REPLACE INTO pieces VALUES(?,?,?)", (sha, index, blob))

    @synchronized
    def parts(self, sha):
        return [row[0] for row in self.db.execute(
            "SELECT part FROM pieces WHERE sha=? ORDER BY part", (sha,))]

    @synchronized
    def has(self, sha):
        return self.get("verified", sha) is not None

    @synchronized
    def local_candidates(self):
        """Scheduling hints only. Admission still requires verification of every block."""
        return {r[0] for r in self.db.execute("SELECT ident FROM records WHERE scope='verified'")}

    def blocks(self, sha, size):
        sm.require(type(size) is int and 0 < size <= 32768 * BLOCK and sm.studio.SEAL.fullmatch(sha))
        for index in range((size + BLOCK - 1) // BLOCK):
            block = self.piece(sha, index)
            sm.require(block is not None and len(block) == min(BLOCK, size - index * BLOCK))
            yield block

    @synchronized
    def verify(self, sha, size):
        h = hashlib.sha256()
        for block in self.blocks(sha, size):
            h.update(block)
        sm.require(h.hexdigest() == sha)
        self.put("verified", sha, size)

    @synchronized
    def save(self, raw):
        sha = hashlib.sha256(raw).hexdigest()
        if not self.has(sha):
            with self.atomic():
                for offset in range(0, len(raw), BLOCK):
                    self.stage(sha, offset // BLOCK, raw[offset:offset + BLOCK])
                self.verify(sha, len(raw))
        return dict(sha=sha, size=len(raw))

    @synchronized
    def read(self, sha):
        size = self.get("verified", sha)
        sm.require(size is not None)
        raw = b"".join(self.blocks(sha, size))
        sm.require(hashlib.sha256(raw).hexdigest() == sha)
        return raw

    @synchronized
    def discard(self, sha):
        self.drop("verified", sha)
        self.db.execute("DELETE FROM pieces WHERE sha=?", (sha,))

    @synchronized
    def revoke(self):
        # Leave only irreversible safety fences outside this borrowed vault.
        with self.decision():
            self.db.execute("DELETE FROM pieces")
            self.db.execute("DELETE FROM records WHERE scope!='system'")
            self.drop("system", "pending")
            self.put("system", "revoked", True)
        self.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        self.close()
