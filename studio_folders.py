"""Paired directory metadata. Local folder numbers and recycle state never travel."""
import json
import re
import uuid
import file_folders as ff

PATH = "/manage/studio-directories"
UID = re.compile("[a-f0-9]{32}")


def capture(db, state):
    folders = {r["id"]: r for r in db.execute("SELECT * FROM file_folders")}
    paths = ff._paths(folders)
    ids = state["ids"]
    for i in folders:
        if str(i) not in ids:
            # Match legacy trees by path only on first import. After that a move
            # or rename never changes identity, even when a path is reused.
            ids[str(i)] = uuid.uuid4().hex if "base" in state else paths[i][2:34]
    values = {}
    for i, f in folders.items():
        uid = ids[str(i)]
        values["d"+uid] = f["name"]
        values["p"+uid] = ids.get(str(f["parent"]), "")
    for sha, parent in db.execute("SELECT sha,folder FROM file_placements"):
        if str(parent) in ids:
            values["f"+sha] = ids[str(parent)]
    for sha, name in db.execute("SELECT sha,name FROM file_info WHERE name<>''"):
        values["n"+sha] = name
    return values


def check(remote):
    if not isinstance(remote, dict) or len(remote) > 65536:
        raise ValueError
    for k, row in remote.items():
        if (not isinstance(k, str) or not re.fullmatch(r"(?:[dp][a-f0-9]{32}|[fn][a-f0-9]{64})", k)
                or not isinstance(row, list) or len(row) != 3):
            raise ValueError
        clock, origin, v = row
        if (type(clock) is not int or not 0 <= clock < 2**53 or not isinstance(origin, str)
                or not UID.fullmatch(origin) or not isinstance(v, str)):
            raise ValueError
        if v and (not UID.fullmatch(v) if k[0] in "pf" else ff._name(v, 64 if k[0]=="d" else 180) != v):
            raise ValueError


def project(db, state):
    rows = state["rows"]
    ids = state["ids"]
    index = {uid:int(i) for i, uid in ids.items()}
    current = {r["id"]:dict(r) for r in db.execute("SELECT * FROM file_folders")}
    trash, hidden = ff._roots(db, current)
    occupied = {ids[str(i)] for i in hidden}
    active = sorted(k[1:] for k, row in rows.items() if k.startswith("d") and row[2] and k[1:] not in occupied)
    if len(active)+len(hidden) > ff.MAX_FOLDERS:
        raise ValueError("Too many studio folders")
    next_id = max([0,*index.values(),db.execute("SELECT revision FROM folder_revision").fetchone()[0]])
    for uid in active:
        if uid not in index:
            next_id += 1
            index[uid] = next_id
            ids[str(next_id)] = uid
    def value(k):
        return rows.get(k, (0,"",""))[2]
    # Deterministic conflict resolution, including concurrent A->B and B->A.
    tree = {i: current[i] for i in hidden}
    names = {(f["parent"],f["name"].casefold()) for f in tree.values()}
    parents = {uid:value("p"+uid) for uid in active}
    for uid in active:
        seen = {uid}
        at = parents[uid]
        while at in parents:
            if at in seen or len(seen) >= ff.MAX_DEPTH:
                parents[uid] = ""
                break
            seen.add(at)
            at = parents[at]
        parent = index[parents[uid]] if parents[uid] in parents else 0
        name = value("d"+uid)
        suffix = 1
        while (parent,name.casefold()) in names:
            suffix += 1
            name = value("d"+uid)[:57]+" ("+str(suffix)+")"
        names.add((parent,name.casefold()))
        i = index[uid]
        tree[i] = dict(id=i,parent=parent,name=name)
    for i in hidden:
        if tree[i]["parent"] not in tree:
            tree[i] = dict(tree[i],parent=0)
    ff._validate_tree(tree)
    for i in current.keys()-tree.keys():
        db.execute("DELETE FROM file_folders WHERE id=?", (i,))
        db.execute("DELETE FROM file_placements WHERE folder=?", (i,))
    for i, f in tree.items():
        if current.get(i) != f:
            db.execute("INSERT OR REPLACE INTO file_folders VALUES(:id,:parent,:name)", f)
    for k, (_, _, v) in rows.items():
        if k[1:] in trash:
            continue
        if k.startswith("f"):
            ff._place(db, [k[1:]], index[v] if v in parents else 0)
        elif k.startswith("n") and v:
            db.execute("INSERT INTO file_info(sha,name) VALUES(?,?) ON CONFLICT(sha) DO UPDATE SET name=excluded.name",
                       (k[1:], v))


def exchange(history, remote=None):
    if remote is not None:
        check(remote)
    with history.lock, history.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS directory_sync(id INTEGER PRIMARY KEY, data TEXT NOT NULL)")
        stored = db.execute("SELECT data FROM directory_sync WHERE id=1").fetchone()
        state = json.loads(stored[0]) if stored else dict(ids={}, rows={}, origin=uuid.uuid4().hex)
        rows = state["rows"]
        live = capture(db, state)
        base = state.get("base", {})
        clock = max((r[0] for r in rows.values()), default=0)+1 if stored else 0
        for k in live.keys() | base.keys():
            if live.get(k) != base.get(k):
                rows[k] = [clock,state["origin"],live.get(k,"")]
        state["base"] = live
        changed = False
        for k, row in (remote or {}).items():
            if k not in rows or row > rows[k]:
                rows[k] = row
                changed = True
        if changed:
            project(db, state)
            state["base"] = capture(db, state)
            db.execute("UPDATE folder_revision SET revision=revision+1 WHERE id=1")
        raw = json.dumps(state,sort_keys=True,ensure_ascii=False)
        if not stored or stored[0] != raw:
            db.execute("INSERT OR REPLACE INTO directory_sync VALUES(1,?)",(raw,))
        return rows
