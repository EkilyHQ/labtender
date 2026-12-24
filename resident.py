"""Signed service records carried by adjacent studio chat exchanges."""
from collections import Counter
import json
import re
import time

import studio_members as sm

DOMAIN = b"resident"
HISTORY = b"resident-business-history"
TERM = 60
FRESH = 24
GUARD = 3
STABLE = 90
REQUEST_WINDOW = 8
# Late renewals also work with peers that do not announce their own vote
# earlier. A stable owner can start one freshness interval before an API
# operation first needs the following term.
RENEW = 18
EARLY_RENEW = FRESH + GUARD + REQUEST_WINDOW
PAGE = 72000


def delivery(key):
    return key.startswith("tg/") and "/out/" in key


def historical(key):
    # Confirmed bot-scoped state only. Never a token grant, pending bind
    # request, electorate change, health check, lease or individual vote.
    return bool(re.fullmatch(r"tg/[0-9]{4,16}/(?:routes|cursor|in/[0-9]{1,20})", key))


def witnessed_rows(rows, log):
    # Preserve the signed electorate root on a new installation even when
    # its grant is unusable. get("telegram") still requires a current issuer.
    return [row for row in rows if row["by"] not in log.active and
            (row["key"] == "telegram" or historical(row["key"]))]


def newer_receipt(old, row):
    # A voter's acknowledgement of one reservation must never be available
    # to a different sender in this attempt. An isolated candidate may not
    # yet have seen the original reservation. Wall-clock order is immaterial.
    rank = {"": 0, "reserved": 1, "unknown": 2, "sent": 3}
    count = row.get("attempt", 0)
    value = row["data"]
    sm.require(type(count) is int and 0 <= count < 2**63 and isinstance(value, dict)
               and (not value or value.get("status") in ("reserved", "unknown", "sent")))
    if not old:
        return True
    other = old.get("attempt", 0)
    if other != count:
        return count > other and old["data"].get("status") != "sent"
    current = rank[old["data"].get("status", "")]
    incoming = rank[value.get("status", "")]
    if incoming != current:
        return incoming > current
    return incoming > 1 and (row["at"], row["by"]) > (old["at"], old["by"])


class FuturePulse(ValueError):
    """A verified heartbeat outside the accepted clock window is not a vote."""


class Records:
    def __init__(self, board):
        self.board = board
        self.group = None
        self.rows = {}
        self.next_poll = 0
        self.warning = ""

    def ready(self):
        b = self.board
        if not b.active():
            return False
        if self.group != b.group:
            with b.db() as db, db:
                db.executescript("""
                    CREATE TABLE IF NOT EXISTS services(seq INTEGER PRIMARY KEY AUTOINCREMENT,
                      id TEXT UNIQUE, document BLOB);
                    CREATE TABLE IF NOT EXISTS service_history_seen(peer TEXT PRIMARY KEY, epoch TEXT, pos INTEGER);
                    CREATE TABLE IF NOT EXISTS terms(service TEXT PRIMARY KEY, term INTEGER, choice TEXT);
                """)
                self.rows = {k:json.loads(d) for k,d in db.execute("SELECT id,document FROM services")}
            self.group = b.group
        return True

    @property
    def active(self):
        return self.board.room.workspace.log.active

    @property
    def me(self):
        return self.board.me

    def get(self, key, default=None):
        item = self.rows.get(key)
        if item and (item["by"] in self.active or
                     historical(key) and item["by"] in self.board.room.workspace.log.cards):
            return item["data"]
        return default

    def put(self, key, value):
        previous = self.rows.get(key)
        doc = dict(group=self.group, by=self.me, key=key,
                   at=max(time.time_ns(), (previous or {}).get("at",0)+1), data=value)
        if delivery(key) and previous:
            # Only the explicit, local "retry" gesture clears an unknown
            # delivery. The new attempt number travels in the signed record.
            attempt = previous.get("attempt", 0)
            if not value:
                sm.require(previous["data"].get("status") == "unknown")
                attempt += 1
            if attempt:
                doc["attempt"] = attempt
        row = sm.signed(self.board.secret, DOMAIN, doc)
        try:
            with self.board.db() as db, db:
                self.merge(db,row)
        except Exception:
            # A failure at COMMIT also rolls back the in-memory send state.
            if previous is None:
                self.rows.pop(key,None)
            else:
                self.rows[key]=previous
            raise
        return sm.digest(row)

    def merge(self, db, row, *, witnessed=False):
        by,key = row["by"],row["key"]
        council = key.startswith("tg/council/")
        if by not in self.active and not ((delivery(key) or council and key.endswith("/proof")
                                          or witnessed and (historical(key) or key == "telegram"))
                                         and by in self.board.room.workspace.log.cards):
            return
        sm.require(row["group"] == self.group and len(key)<=240 and type(row["at"]) is int
                   and len(sm.canonical(row))<PAGE//2)
        sm.verify(by,DOMAIN,row)
        if key.startswith("pulse/"):
            sm.require(key == "pulse/"+by)
            data=row["data"]
            sm.require(isinstance(data,dict) and type(data.get("time")) in (float,int)
                       and type(data.get("term")) is int and isinstance(data.get("choice"),str)
                       and all(isinstance(data.get(field, ""), str) for field in ("previous", "following"))
                       and isinstance(data.get("acks"),list) and len(data["acks"])<=64
                       and type(data.get("since")) in (float,int) and type(data.get("ok")) is bool
                       and isinstance(data.get("version"),str))
        else:
            sm.require(key=="telegram" or key.startswith("tg/"))
        timely = row["at"] < time.time_ns() + 10**10
        if not timely and key.startswith("pulse/"):
            raise FuturePulse()
        sm.require(timely)
        old = self.rows.get(key)
        if council:
            import resident_council
            resident_council.check(row, self.board.room.workspace.log.cards)
            if old and (not "/stop/" in key or old["data"]["next"] != row["data"]["next"]):
                return
        if delivery(key):
            if by not in self.active and not row["data"]:
                return
            if not newer_receipt(old, row):
                return
        elif old and (old["at"],old["by"]) >= (row["at"],by):
            return
        db.execute("INSERT OR REPLACE INTO services(id,document) VALUES(?,?)",(key,sm.canonical(row)))
        self.rows[key]=row

    def status(self,db,pk):
        # Replay v1 pages once: former authors' routes may have been skipped.
        cursor=db.execute("SELECT epoch,pos FROM service_history_seen WHERE peer=?",(pk,)).fetchone()
        return dict(last=db.execute("SELECT coalesce(max(seq),0) FROM services").fetchone()[0],
                    seen=list(cursor or ("",0)))

    def page(self,db,seen):
        epoch,pos=seen
        pos=pos if epoch==self.board.epoch else 0
        rows=[]
        size=0
        for seq,doc in db.execute("SELECT seq,document FROM services WHERE seq>? ORDER BY seq LIMIT 128",(pos,)):
            if size+len(doc)>PAGE:
                break
            rows.append(json.loads(doc))
            size+=len(doc)
            pos=seq
        packet = dict(rows=rows,end=pos)
        log = self.board.room.workspace.log
        archived = witnessed_rows(rows, log)
        if archived:
            packet["history"] = sm.signed(self.board.secret, HISTORY, dict(
                by=self.me, group=self.group, membership=log.version, epoch=self.board.epoch,
                end=pos, digest=sm.digest(archived)))
        return packet

    def ingest(self,db,pk,epoch,packet):
        sm.require(type(packet["end"]) is int and 0<=packet["end"]<2**63 and len(packet["rows"])<=128)
        witness = packet.get("history")
        if witness is not None:
            sm.require(self.board.active(pk))
            log, link = self.board.room.workspace.log, self.board.room.links[pk]
            author = witness["by"]
            sm.require(author in log.active and log.active[author]["node"] == link["node"]
                       and log.active[author]["key"] == link["key"])
            sm.verify(author, HISTORY, witness)
            archived = witnessed_rows(packet["rows"], log)
            sm.require(witness["group"] == self.group and witness["membership"] == log.version and
                       witness["epoch"] == epoch and witness["end"] == packet["end"] and
                       witness["digest"] == sm.digest(archived))
        before=self.rows.copy()
        deferred = False
        try:
            for item in packet["rows"]:
                try:
                    self.merge(db,item,witnessed=witness is not None)
                except FuturePulse:
                    # Do not install a future vote or let it starve signed chat
                    # and receipts. Retry from the same service cursor. Any
                    # other validation error still rolls the transaction back.
                    deferred = True
        except Exception:
            self.rows=before
            raise
        if not deferred:
            db.execute("INSERT OR REPLACE INTO service_history_seen VALUES(?,?,?)",(pk,epoch,packet["end"]))


class Lease:
    """One durable vote per time slot. Voters never change with reachability."""
    def __init__(self, records, service):
        self.r=records
        self.service=service
        self.success=0
        self.failures=0
        self.since=0
        self.healthy=False
        self.last=0
        self.probed=None
        self.last_ok = None
        self.isolated_miss = False

    @property
    def probe_interval(self):
        # Only check connectivity again, never repeat a delivery. A second
        # failure, restart or completed recovery restores the normal cadence.
        return 2 if self.isolated_miss and self.healthy and self.success < 2 else 6

    def health(self,ok,now,*,transient=False):
        previous = self.last
        self.last=now
        self.probed=time.monotonic()
        if ok:
            if not self.success:
                # Keep "since" strict for candidate ranking and priority failback.
                # Only the running process can attest to a single missed
                # probe between two successes less than one expiry apart.
                self.isolated_miss = (
                    self.isolated_miss and self.healthy and self.failures == 1
                    and self.last_ok < previous < now and now - self.last_ok < FRESH
                )
                self.since=now
            self.last_ok = now
            self.success+=1
            self.failures=0
            self.healthy=True
        else:
            self.isolated_miss = (
                transient and self.healthy and self.failures == 0 and self.last_ok is not None
                and self.last_ok - self.since >= FRESH and 0 < now - self.last_ok < FRESH
            )
            self.success=0
            self.failures+=1
            if self.failures>=3:
                self.healthy=False

    def members(self,cfg,now):
        for k in set(cfg["voters"]) | set(cfg["priority"]):
            p=self.r.get("pulse/"+k)
            if p and -2<=now-p["time"]<FRESH and p["version"]==cfg["version"]:
                yield k,p

    @staticmethod
    def tally(cfg, current, term):
        votes = Counter()
        for k, p in current.items():
            if k not in cfg["voters"]:
                continue
            field = {0: "choice", -1: "previous", 1: "following"}.get(term - p["term"])
            choice = p.get(field) if field else None
            if choice in cfg["priority"]:
                votes[choice] += 1
        return votes

    def winner(self,cfg,now,offset=0):
        current=dict(self.members(cfg,now))
        votes=self.tally(cfg, current, int(now//TERM) + offset)
        for k,count in votes.items():
            if count>len(cfg["voters"])//2 and current.get(k,{}).get("ok") and k in cfg["priority"]:
                return k

    def _ballots(self, cfg, term, choice, renew):
        # "terms" remains the highest durable promise, including on downgrade:
        # the old binary abstains until that slot and then repeats our vote.
        # Keep the preceding slot so a restart cannot double-vote or forget
        # the current authority while publishing its successor.
        prefix = cfg["version"] + "/"
        previous = self.service + "/previous"
        with self.r.board.db() as db, db:
            db.execute("BEGIN IMMEDIATE")
            rows = dict(db.execute("SELECT term,choice FROM terms WHERE service IN (?,?)",
                                   (self.service, previous)))
            latest = max(rows, default=-1)

            def record(slot):
                nonlocal latest
                if slot <= latest or not choice:
                    return
                if latest in rows:
                    db.execute("INSERT OR REPLACE INTO terms VALUES(?,?,?)",
                               (previous, latest, rows[latest]))
                rows[slot] = prefix + choice
                db.execute("INSERT OR REPLACE INTO terms VALUES(?,?,?)",
                           (self.service, slot, rows[slot]))
                latest = slot

            record(term)
            if renew:
                record(term + 1)
            return tuple(rows[t][len(prefix):] if rows.get(t, "").startswith(prefix) else ""
                         for t in (term - 1, term, term + 1))

    def _renew(self, cfg, current, term, now, choice, eligible):
        left = (term + 1) * TERM - now
        if not choice or left > EARLY_RENEW:
            return False
        owner = current[choice]
        if now - owner["time"] >= FRESH / 2 or self.winner(cfg, now) != choice:
            return False
        if left <= RENEW:
            return True
        # A recovering preferred host may reach its stability threshold
        # before this term ends. Keep the normal failback window open.
        if any(cfg["priority"][k] > cfg["priority"][choice]
               and now + left - current[k]["since"] >= STABLE for k in eligible):
            return False
        # Never extend a remote owner's tenure early based on a stale view
        # of its health. Wait for its signed, durable self-vote for this
        # specific next term. Every voter still requires a current majority.
        if not self._stable_owner(choice, owner, term, now):
            return False
        if choice == self.r.me:
            return not self.failures
        return owner["term"] == term and owner.get("following") == choice

    def _rechecked(self, now):
        return (self.isolated_miss and self.success >= 2 and not self.failures
                and 0 <= now - self.last < FRESH and 0 <= now - self.since < FRESH)

    def _stable_owner(self, key, owner, term, now):
        # The on-disk pulse may belong to a previous process. Its ballot
        # stays binding but its health interval cannot be inherited.
        if owner.get("failures") or (key == self.r.me and (self.failures or owner["since"] != self.since)):
            return False
        if now - owner["since"] >= FRESH:
            return True
        # A cleanly recovered incumbent can otherwise miss the round trip
        # for renewal. This is never evidence for a new candidate or term.
        if owner["term"] != term or owner["choice"] != key:
            return False
        if key == self.r.me:
            return self._rechecked(now)
        # The recovery flag by itself carries no authority. The owner must
        # also publish its durable self-vote for this exact next term.
        return owner.get("rechecked") is True and owner.get("following") == key

    def reachable(self, now):
        # Keep the same two-second slot tolerance as members(). A correction
        # to the wall clock cannot extend the running process's probe lifetime.
        return (self.healthy and -2 <= now - self.last < FRESH and self.probed is not None
                and 0 <= time.monotonic() - self.probed < FRESH)

    def pulse(self,cfg,now,acks):
        r=self.r
        term=int(now//TERM)
        current=dict(self.members(cfg,now))
        eligible=[k for k,p in current.items() if p["ok"] and k in cfg["priority"]
                  and (k != r.me or self.reachable(now))]
        choice=""
        if eligible:
            stable=[k for k in eligible if now-current[k]["since"]>=STABLE
                    and (k != r.me or current[k]["since"] == self.since)]
            votes = self.tally(cfg, current, term)
            incumbent = min((k for k in eligible if votes[k]),
                            key=lambda k:(-votes[k], -cfg["priority"][k], k), default=None)
            pool=stable or ([incumbent] if incumbent else eligible)
            choice=min(pool,key=lambda k:(-cfg["priority"][k],current[k]["since"],k))
            # A longer clean streak on a peer of equal rank need not
            # displace the current majority.
            if (incumbent and choice != incumbent and votes[incumbent] > len(cfg["voters"]) // 2
                    and cfg["priority"][incumbent] == cfg["priority"][choice]
                    and self._stable_owner(incumbent, current[incumbent], term, now)):
                choice = incumbent
        renew = self._renew(cfg, current, term, now, choice, eligible)
        previous,choice,following = self._ballots(cfg,term,choice,renew)
        r.put("pulse/"+r.me,dict(version=cfg["version"],time=now,term=term,choice=choice,council=1,
              previous=previous,following=following,rechecked=self._rechecked(now),
              ok=self.reachable(now),since=self.since,failures=self.failures,acks=acks))

    def covers(self, cfg, now, owner, seconds=0):
        # Only the *same* owner with independent majorities on both sides
        # may cross a boundary. A real handover keeps both clock guards.
        if not owner or self.winner(cfg,now) != owner or not 0 <= seconds < TERM-GUARD:
            return False
        phase = now % TERM
        return ((phase >= GUARD or self.winner(cfg,now,-1) == owner)
                and (phase + seconds < TERM-GUARD or self.winner(cfg,now,1) == owner))

    def allowed(self,cfg,now,seconds=0):
        return (self.reachable(now)
                and self.covers(cfg, now, self.r.me, seconds))
