"""Optional local rolling upgrade step. No listeners, printer handles or data exports.

Run with the verified candidate's interpreter while the previous service is
still running. The only write is a compare-and-swap of one encrypted cache row.
Neither the package preflight nor an independent audit invokes this command.
"""
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import sys
import time

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from studio_consensus import Journal
from studio_members import raw, require, signer
from studio_plans import check_consent
from studio_resume import KEY, SCOPE, STEP, capture
from studio_store import Store


def fence(db):
    return db.execute(
        "SELECT ident,value FROM records WHERE scope='system' "
        "AND ident IN ('anchor','floor','revoked','position','pending') ORDER BY ident"
    ).fetchall()


def prepare(home, key, log):
    # A system temporary root may itself be an alias (e.g. macOS /var).
    home = Path(home).resolve(strict=True)
    me = raw(signer(key)).hex()
    require(me in log.active and log.active[me]["key"] == raw(key).hex())
    with closing(Store(home, key, log.group, readonly=True)) as reader:
        path = reader.path
        consent = path.with_suffix(".consent")
        require(path.resolve() == path and consent.resolve() == consent)
        signed = consent.read_bytes()
        require(check_consent(json.loads(signed), log) == me)
        journal = Journal(reader, signer(key), log)
        require(journal.state.authorized(me) and not journal.pending() and not journal.restored)
        if journal.state.slot < STEP:
            return 0
        snapshot = fence(reader.db)
        sealed = reader.seal_record(SCOPE, KEY, capture(journal))
    # Open only an existing database. Do not initialize a new Store, change
    # its safety marker, attach to the running process, or wait on writers.
    with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=.1)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if snapshot != fence(db) or consent.read_bytes() != signed:
            return 0
        db.execute("INSERT OR REPLACE INTO records(scope,ident,value) VALUES(?,?,?)", (SCOPE, KEY, sealed))
    return journal.state.slot


def main():
    import mesh

    def no_configuration_writes(*args):
        raise RuntimeError("Deployment must not change the pairing")

    require(sys.flags.isolated and sys.dont_write_bytecode and sys.platform in ("darwin", "linux")
            and os.geteuid() != 0 and len(sys.argv) == 1)
    start = time.monotonic()
    home = Path.home() / ("Library/Application Support/Labtender" if sys.platform == "darwin" else ".config/labtender")
    room = mesh.Mesh(home / "mesh.json", {}, no_configuration_writes)
    require(room.key and room.workspace.log and not room.workspace.invalid)
    slots = prepare(home, room.key, room.workspace.log)
    print(json.dumps(dict(prepared=slots, elapsedMs=round(1000 * (time.monotonic() - start)))))


if __name__ == "__main__":
    main()
