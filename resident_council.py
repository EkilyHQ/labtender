"""Certified service handover to the studio electorate.

The original Telegram grant stays encrypted for its own candidates. Service
voters sign a durable stop for a *single* successor of the current roster.
Both majorities must attest to the same delivery ledger. No ordinary device
grant, heartbeat, or live host count can create or change an electorate. The
legacy manual transition remains available for standalone messaging groups.
"""
import time

from fastapi import HTTPException

import studio_members as sm
from resident import DOMAIN, FRESH, GUARD, REQUEST_WINDOW

PREFIX = "tg/council/"
# Include the entire freshness window, an in-flight call, both clocks'
# tolerances and the guard at the end of an old term.
DRAIN = FRESH + REQUEST_WINDOW + 2 * GUARD + 2
MAX_VOTERS = 32


def valid(keys):
    return (isinstance(keys, list) and 1 <= len(keys) <= MAX_VOTERS
            and all(isinstance(k, str) and sm.studio.SEAL.fullmatch(k) for k in keys)
            and keys == sorted(set(keys)))


def joint(old, new, signing):
    return all(2 * len(set(v) & signing) > len(v) for v in (old, new))


def suffix(parent):
    return PREFIX + parent + "/"


def check(row, known):
    """Validate a transport record before letting it occupy an immutable key."""
    parent, kind, *tail = row["key"][len(PREFIX):].split("/")
    by, doc = row["by"], row["data"]
    sm.require(sm.studio.SEAL.fullmatch(parent) and by in known)
    if kind == "proof":
        sm.require(not tail)
        verify(row["group"], parent, doc, known)
        return
    sm.require(tail == [by] and kind in ("request", "stop"))
    if kind == "request":
        sm.require(valid(doc["voters"]) and isinstance(doc["version"], str))
    else:
        sm.require(all(sm.studio.SEAL.fullmatch(doc[k]) for k in ("next", "inventory")))


def verify(group, parent, doc, known):
    old, new, stops = doc["old"], doc["voters"], doc["stops"]
    sm.require(valid(old) and valid(new) and new != old and set(new + old) <= known.keys())
    sm.require(isinstance(stops, list) and len(stops) <= 2 * MAX_VOTERS)
    who = set()
    value = dict(next=sm.digest([parent, new]), inventory=doc["inventory"])
    sm.require(sm.studio.SEAL.fullmatch(value["inventory"]))
    for row in stops:
        key = row["by"]
        sm.require(key in old + new and key not in who and row["group"] == group
                   and row["key"] == suffix(parent)+"stop/"+key and row["data"] == value
                   and type(row["at"]) is int and row["at"] + (DRAIN - 4) * 10**9 <= time.time_ns())
        sm.verify(key, DOMAIN, row)
        who.add(key)
    sm.require(joint(old, new, who))


def election(r, grant):
    """Follow the proof chain. Its root never changes on token rotation."""
    voters = sorted(grant["voters"])
    parent = sm.digest([r.group, "telegram", voters])
    council = voters
    while row := r.rows.get(suffix(parent)+"proof"):
        doc = row["data"]
        sm.require(doc["old"] == council)
        council = doc["voters"]
        parent = sm.digest([parent, council])
    return parent, council


def resolve(r, grant):
    if not grant:
        return
    parent, voters = election(r, grant)
    root = sm.digest([r.group, "telegram", sorted(grant["voters"])])
    if parent == root:
        return grant
    # The envelope is bound to the original version. Leases are deliberately
    # bound to a different version after every transition, including A→B→A.
    return dict(grant, voters=voters, grant=grant["version"],
                version=sm.digest([grant["version"], parent]))


def draining_retired(r, parent, old, new):
    """Finish a signed stop that raced a controlled retirement.

    The earlier successor is immutable. Its missing seats still count in
    both denominators, but only current members can contribute a stop.
    Never start this transition on the strength of a stale request alone.
    """
    c = getattr(r.board.room, "center", None)
    missing = set(new) - r.active.keys()
    if (not missing or not target(r) or not missing <= c.state.retirements.keys()
            or not joint(old, new, r.active.keys())):
        return False
    successor = sm.digest([parent, new])
    base = suffix(parent) + "stop/"
    return any((stop := r.get(base + k)) and stop["next"] == successor
               for k in set(old + new) & r.active.keys())


def plan(r, cfg):
    if not cfg:
        return
    parent, old = election(r, r.rows["telegram"]["data"])
    base = suffix(parent)
    # A local stop remains effective even if the proposer leaves or a
    # concurrent issuer changes the grant. Never silently return to old votes.
    locked = r.rows.get(base+"stop/"+r.me)
    requests = []
    for who in cfg["priority"]:
        row = r.rows.get(base+"request/"+who)
        if row and who in r.active and row["data"]["version"] == (cfg.get("pausedElection") or cfg["version"]):
            voters = row["data"]["voters"]
            if voters != old and (set(voters) <= r.active.keys()
                                  or draining_retired(r, parent, old, voters)):
                requests.append(voters)
    if not requests and not locked:
        return
    target = locked and locked["data"]["next"]
    new = next((v for v in sorted(requests) if not target or sm.digest([parent, v]) == target), [])
    return parent, old, new


def propose(r, cfg, data):
    if (not cfg or r.me not in cfg["priority"] or not cfg["enabled"]
            or cfg["version"] != data.get("version") or plan(r, cfg)):
        raise HTTPException(409, "请在当前获授权的候选主机上重新核对服务")
    parent, old = election(r, r.rows["telegram"]["data"])
    new = data.get("voters")
    if (not valid(new) or new == old or len(new) < 3 or not set(new) <= r.active.keys()
            or len(old) > MAX_VOTERS or data.get("confirm") is not True):
        raise HTTPException(400, "请核对至少三名工作室投票成员")
    ready = participants(r, cfg)
    if not joint(old, new, ready):
        raise HTTPException(409, "新旧名单都需要过半成员已升级并在线")
    # The candidate explicitly confirming this change keeps the previously
    # authorized routes and cursor alive if their author is retired later.
    # Pending bind codes and future grants must not follow them.
    for field in ("routes", "cursor"):
        key = "tg/" + cfg["bot"] + "/" + field
        value = r.get(key)
        if value is not None and r.rows[key]["by"] != r.me:
            r.put(key, value)
    r.put(suffix(parent)+"request/"+r.me, dict(version=cfg["version"], voters=new))


def linked(r):
    center = getattr(r.board.room, "center", None)
    return bool(center and center.journal and center.log.group == r.group and center.state.streams
                and len(center.state.voters) >= 3)


def target(r):
    """Read the *committed* electorate. Never select a reachable subset."""
    center = getattr(r.board.room, "center", None)
    if (linked(r) and center.clean()
            and set(center.state.voters) <= r.active.keys()):
        return center.state.voters


def handover(r, cfg):
    """A granted candidate requests the normal drain, never a new grant.

    Wait for the same signed, caught-up configuration at the proposer and
    fresh service participants on both sides. Existing routes, cursor and
    receipts retain their signatures. No token, binding or priority changes.
    """
    if not cfg or not cfg["enabled"] or r.me not in cfg["priority"]:
        return
    new = target(r)
    if not new or new == cfg["voters"] or plan(r, cfg):
        return
    c = r.board.room.center
    if c.journal.pending() or not c.placement.settled():
        return
    parent, old = election(r, r.rows["telegram"]["data"])
    base = suffix(parent) + "request/"
    ready = participants(r, cfg)
    # A replication page can end after an obsolete request but before its
    # immutable stop. Require fresh pulses *after* that request on both
    # sides before another candidate can propose a different successor.
    obsolete = [row["at"] for k in cfg["priority"].keys() & r.active.keys()
                if (row := r.rows.get(base+k)) and row["data"]["version"] == cfg["version"]]
    if obsolete:
        cutoff = max(obsolete) + GUARD * 10**9
        ready = {k for k in ready if r.rows["pulse/"+k]["at"] > cutoff}
    if not joint(cfg["voters"], new, ready) or r.me not in ready:
        return
    # Each candidate can sign exactly one request for this parent. An
    # obsolete proposal without any stops may have consumed that slot.
    # Let another granted candidate propose the committed successor.
    candidates = sorted(k for k in ready & cfg["priority"].keys() if base+k not in r.rows)
    if candidates and r.me == candidates[0] and old == cfg["voters"]:
        return base+r.me, dict(version=cfg["version"], voters=new)


async def follow(r, cfg):
    request = handover(r, cfg)
    if not request:
        return
    center = r.board.room.center
    if not center.can_edit():
        # A newly admitted voter may have received the certified decision
        # before the first survey of the new electorate. Probe once, then
        # recheck every grant, joint pulse, candidate and revision guard.
        await center.recovery.check_electorate()
        if (not r.ready() or r.board.room.center is not center
                or resolve(r, r.get("telegram")) != cfg or handover(r, cfg) != request):
            return
    if center.can_edit():
        r.put(*request)


def participants(r, cfg):
    now = time.time()
    return {k for k in r.active if (p := r.get("pulse/"+k)) and p["version"] == cfg["version"]
            and p.get("council") == 1 and -2 <= now - p["time"] < FRESH}


def inventory(r, cfg):
    # Compare actual decisions, not host clocks or page cursors. Every
    # acknowledged reservation intersects the original stopping majority.
    root = "tg/" + cfg["bot"] + "/"
    return sm.digest({k: [row.get("attempt", 0), row["data"]] for k, row in r.rows.items()
                      if k in (root+"routes", root+"cursor") or k.startswith(root+"out/")})


def advance(r, cfg, pending):
    parent, old, new = pending
    if not new:
        return
    base = suffix(parent)
    payload = dict(next=sm.digest([parent, new]), inventory=inventory(r, cfg))
    if r.me in old+new:
        own = r.rows.get(base+"stop/"+r.me)
        if own and own["data"]["next"] != payload["next"]:
            return
        if not own or own["data"] != payload:
            r.put(base+"stop/"+r.me, payload)
    stop = {}
    for k in sorted(set(old+new) & r.active.keys()):
        row = r.rows.get(base+"stop/"+k)
        if row and row["data"] == payload and row["at"] + DRAIN * 10**9 <= time.time_ns():
            stop[k] = row
        if joint(old, new, stop.keys()):
            # Persist the certificate as a single independently verifiable
            # record. Later removal of a voter cannot roll it back.
            r.put(base+"proof", dict(old=old, voters=new, inventory=payload["inventory"],
                                     stops=list(stop.values())))
            return
