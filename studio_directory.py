"""The studio file tree and recycle bin live in the certified operation log.

Legacy trees enter once, by path. Later operations address stable folder IDs.
Removing a studio reference never unlinks the independent original on a host.
"""
from collections import Counter, defaultdict
import copy

from fastapi import HTTPException

import file_folders as ff
import studio_members as sm
from studio_plans import require

STALE = "文件夹已在其他窗口更新，请刷新后重试"
INVALID = "请重新选择文件或文件夹"
REVISION = 1 << 45  # A pre-enrolment window cannot mutate this directory.
ACTIONS = dict(create={"parent", "name"}, edit={"id", "parent", "name"}, remove={"id"},
               rename={"sha", "name"}, move={"files", "parent"}, relocate={"files", "folders", "parent"},
               empty=set(), **{a: {"files", "folders"} for a in ("pin", "unpin", "trash", "restore", "purge")})


def references(index):
    totals = defaultdict(Counter)
    archived = Counter()
    for row in index.records.values():
        if row["deleted"]:
            continue
        if row["type"] == "directory" and "holds" in row["value"]:
            for sha, flags in row["value"]["holds"].items():
                for k, n in flags.items():
                    if k == "queue":
                        owners = row["value"].get("queueHolders", {}).get(sha, {})
                        n -= sum(count for key, count in owners.items()
                                 if index.plans.get(key, {}).get("migrated"))
                    if n > 0:
                        totals[sha][k] = max(totals[sha][k], n)
        if row["type"] == "directory" and "queue" in row["value"]:
            value = row["value"]
            if not index.plans.get(value["physical"], {}).get("migrated"):
                archived.update(obj["sha"] for obj in value["originals"].values())
        if row["type"] == "history" and row["value"]["row"]["open"]:
            meta = row["value"]["row"].get("slice") or {}
            if sha := meta.get("sha256"):
                totals[sha]["printing"] = 1
    for sha, count in archived.items():
        totals[sha]["queue"] = max(totals[sha]["queue"], count)
    for task in index.tasks.values():
        if task["status"] not in ("queued", "confirmed", "uncertain"):
            continue
        phase = "queue" if task["status"] == "queued" else "pending"
        for ref in [task["file"], *task["attachments"]]:
            totals[ref["sha"]][phase] += 1
    for task in index.compute.values():
        # Analysis is a derivative of the archive and follows its lifetime.
        if task["kind"] == "analysis" or task["status"] in ("cancelled", "failed"):
            continue
        for ref in [task["input"], *task["attachments"], task.get("result")]:
            if ref:
                totals[ref["sha"]]["pending"] += 1
    return {k: dict(v) for k, v in totals.items()}


class Directory:
    def __init__(self):
        self.revision = REVISION
        self.last = 0
        self.folders, self.placements = {}, {}
        self.names, self.trash, self.hidden = {}, {}, {}
        self.pins, self.seeds, self.retired = set(), set(), {}
        self.seen_paths, self.touched = {}, set()

    def view(self):
        return dict(studio=True, revision=self.revision, folders=list(self.folders.values()),
                    placements=dict(self.placements), names=dict(self.names), hidden=dict(self.hidden),
                    trash=dict(self.trash), pins=sorted(self.pins))

    def parents(self, number):
        while number:
            require(number in self.folders, STALE)
            yield number
            number = self.folders[number]["parent"]

    def hidden_by(self, number):
        return next((i for i in self.parents(number) if i in self.hidden), None)

    def roots(self):
        folders = {i: root for i in self.folders if (root := self.hidden_by(i))}
        files = {sha: sha for sha in self.trash}
        for sha, parent in self.placements.items():
            if parent in folders:
                files.setdefault(sha, folders[parent])
        return files, folders

    def add(self, parent, name):
        require(len(self.folders) < ff.MAX_FOLDERS, "工作室文件夹数量已达上限")
        self.last += 1
        self.folders[self.last] = dict(id=self.last, parent=parent, name=ff._name(name))
        return self.last

    def import_tree(self, who, data):
        generation = data["generation"]
        require(sm.studio.NODE.fullmatch(generation) and (who, generation) not in self.seeds, STALE)
        self.seeds.add((who, generation))
        folders = {f["id"]: f for f in data["folders"]}
        ff._validate_tree(folders)
        paths = ff._paths(folders)
        mapping = {0: 0}

        def match(number):
            if number not in mapping:
                f = folders[number]
                parent = match(f["parent"])
                path = paths[number]
                if path not in self.seen_paths:
                    existing = next((i for i, row in self.folders.items()
                                     if row["parent"] == parent and row["name"].casefold() ==
                                     f["name"].casefold()), None)
                    self.seen_paths[path] = existing or self.add(parent, f["name"])
                found = self.seen_paths[path]
                mapping[number] = found if found in self.folders else 0
            return mapping[number]

        for number in sorted(folders):
            match(number)
        for key, stamp in data["hidden"].items():
            if folder := mapping[int(key)]:
                if folder not in self.touched:
                    self.hidden.setdefault(folder, int(stamp))
        for sha, item in data["entries"].items():
            require(ff._keys([sha]))
            if sha in self.touched or sha in self.retired:
                continue
            if item.get("folder") and (parent := mapping[item["folder"]]):
                self.placements.setdefault(sha, parent)
            if item.get("trash"):
                self.trash.setdefault(sha, int(item["trash"]))
            if item.get("name"):
                self.names.setdefault(sha, ff._name(item["name"], 180))
        for k in data["pins"]:
            if k.startswith("folder-"):
                if (i := mapping.get(int(k[7:]))) and i not in self.touched:
                    self.pins.add(f"folder-{i}")
            elif ff._keys([k]) and k not in self.touched:
                self.pins.add(k)

    def purge(self, index, targets, stamp, local):
        roots, tree = self.roots()
        require(targets <= self.trash.keys() | self.hidden.keys(), STALE)
        refs = references(index)
        for sha, values in local.items():
            if sha in roots:
                refs.setdefault(sha, {}).update(values)
        blocked = {s: refs[s] for s, k in roots.items() if k in targets and s in refs}
        keep = {roots[s] for s in blocked}
        # A selected folder remains intact if any descendant has a live
        # reference or is still in an independently timed recycle unit.
        for i in set(self.hidden) - targets | (keep & self.hidden.keys()):
            keep.update(targets.intersection(self.parents(i)))
        for sha in (set(self.trash) - targets) | (keep & self.trash.keys()):
            keep.update(targets.intersection(self.parents(self.placements.get(sha))))
        remove = targets - keep
        deleted = {sha for sha, root in roots.items() if root in remove}
        for sha in deleted:
            self.retired[sha] = stamp
            self.names.pop(sha, None)
            self.trash.pop(sha, None)
            self.placements.pop(sha, None)
            self.pins.discard(sha)
        for i, root in tree.items():
            if root in remove:
                self.folders.pop(i)
                self.hidden.pop(i, None)
                self.pins.discard(f"folder-{i}")
        if deleted:
            index.records = index.records.copy()
            for key, row in index.records.items():
                if (row["type"] in ("file", "attachment") and not row["deleted"] and
                        row["value"]["file"]["sha256"] in deleted):
                    index.records[key] = dict(row, deleted=True, revision=row["revision"]+1, observed=stamp)
        return dict(deleted=len(deleted), removed=len(remove), skipped=len(keep), protected=blocked)

    def edit(self, index, body, stamp, local):
        action = body["action"]
        require(action in ACTIONS and set(body) == ACTIONS[action] | {"action", "revision"}
                and type(body["revision"]) is int and body["revision"] == self.revision, STALE)
        parent, item = body.get("parent", 0), body.get("id")
        dirs, files = body.get("folders", []), body.get("files", [])
        require(type(parent) is int and (not parent or parent in self.folders)
                and ("id" not in body or type(item) is int and item in self.folders)
                and ff._keys(files) and isinstance(dirs, list)
                and all(type(i) is int and i in self.folders for i in dirs), INVALID)
        if "files" in body:
            require(1 <= len(files)+len(dirs) <= 512, INVALID)
        if action == "rename":
            files = [body["sha"]]
            require(ff._keys(files), INVALID)
        files, dirs = set(files), set(dirs)
        if item:
            dirs.add(item)
        require(not files.intersection(self.retired), STALE)
        self.touched.update(dirs | files)
        if action in ("purge", "empty"):
            targets = files | dirs if action == "purge" else self.trash.keys() | self.hidden.keys()
            return self.purge(index, targets, stamp, local)
        if action == "restore":
            require(files <= self.trash.keys() and dirs <= self.hidden.keys(), STALE)
            for i in dirs:
                del self.hidden[i]
            for i in dirs:
                if self.hidden_by(i):
                    self.folders[i]["parent"] = 0
            for sha in files:
                del self.trash[sha]
                if self.hidden_by(self.placements.get(sha)):
                    self.placements.pop(sha)
            return
        require(not any(self.hidden_by(i) for i in dirs | {parent})
                and not any(sha in self.trash or self.hidden_by(self.placements.get(sha)) for sha in files),
                "请先从回收站恢复")
        if action in ("trash", "move", "relocate"):
            files = {s for s in files if not dirs.intersection(self.parents(self.placements.get(s)))}
            dirs = {i for i in dirs if not dirs.intersection(self.parents(self.folders[i]["parent"]))}
        if action == "create":
            self.add(parent, body["name"])
        elif action == "edit":
            self.folders[item].update(parent=parent, name=ff._name(body["name"]))
        elif action == "rename":
            self.names[body["sha"]] = ff._name(body["name"], 180)
        elif action == "remove":
            require(not any(f["parent"] == item for f in self.folders.values()), "请先移出子文件夹")
            parent = self.folders.pop(item)["parent"]
            self.pins.discard(f"folder-{item}")
            for sha, location in list(self.placements.items()):
                if location == item:
                    self.touched.add(sha)
                    if parent:
                        self.placements[sha] = parent
                    else:
                        self.placements.pop(sha)
        elif action in ("pin", "unpin"):
            keys = files | {f"folder-{i}" for i in dirs}
            (self.pins.update if action == "pin" else self.pins.difference_update)(keys)
        elif action == "trash":
            self.trash.update(dict.fromkeys(files, stamp))
            self.hidden.update(dict.fromkeys(dirs, stamp))
        else:
            for i in dirs:
                self.folders[i]["parent"] = parent
            for sha in files:
                if parent:
                    self.placements[sha] = parent
                else:
                    self.placements.pop(sha, None)

    def apply(self, index, cmd):
        data = cmd["data"]
        tree = copy.deepcopy(self)
        cleanup = None
        try:
            if cmd["kind"] == "seed":
                tree.import_tree(cmd["by"], data)
            else:
                cleanup = tree.edit(index, data["body"], cmd["at"], data["holds"])
            ff._validate_tree(tree.folders)
        except HTTPException as exc:
            require(False, exc.detail)
        # An empty or duplicate import advances the source cursor only. A
        # user editing an unchanged tree should not have to redo that edit.
        if cmd["kind"] != "seed" or tree.view() != self.view():
            tree.revision += 1
        index.directory = tree
        return dict(revision=tree.revision, cleanup=cleanup)
