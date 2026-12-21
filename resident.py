"""Signed service records carried by adjacent studio chat exchanges."""
from collections import Counter
import json
import time

import studio_members as sm

DOMAIN = b"resident"
TERM = 60
FRESH = 24
GUARD = 3
PAGE = 72000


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
                    CREATE TABLE IF NOT EXISTS service_seen(peer TEXT PRIMARY KEY, epoch TEXT, pos INTEGER);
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
        if item and item["by"] in self.active:
            return item["data"]
        return default

    def put(self, key, value):
        row = sm.signed(self.board.secret, DOMAIN, dict(group=self.group, by=self.me, key=key,
            at=max(time.time_ns(), self.rows.get(key,{}).get("at",0)+1), data=value))
        previous = self.rows.get(key)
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

    def merge(self, db, row):
        by,key = row["by"],row["key"]
        if by not in self.active:
            return
        sm.require(row["group"] == self.group and len(key)<=240 and type(row["at"]) is int
                   and row["at"] < time.time_ns()+10**10 and len(sm.canonical(row))<PAGE//2)
        sm.verify(by,DOMAIN,row)
        if key.startswith("pulse/"):
            sm.require(key == "pulse/"+by)
            data=row["data"]
            sm.require(isinstance(data,dict) and type(data.get("time")) in (float,int)
                       and type(data.get("term")) is int and isinstance(data.get("choice"),str)
                       and isinstance(data.get("acks"),list) and len(data["acks"])<=64
                       and type(data.get("since")) in (float,int) and type(data.get("ok")) is bool
                       and isinstance(data.get("version"),str))
        else:
            sm.require(key=="telegram" or key.startswith("tg/"))
        old = self.rows.get(key)
        if old and (old["at"],old["by"]) >= (row["at"],by):
            return
        db.execute("INSERT OR REPLACE INTO services(id,document) VALUES(?,?)",(key,sm.canonical(row)))
        self.rows[key]=row

    def status(self,db,pk):
        cursor=db.execute("SELECT epoch,pos FROM service_seen WHERE peer=?",(pk,)).fetchone()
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
        return dict(rows=rows,end=pos)

    def ingest(self,db,pk,epoch,packet):
        sm.require(type(packet["end"]) is int and 0<=packet["end"]<2**63 and len(packet["rows"])<=128)
        before=self.rows.copy()
        try:
            for item in packet["rows"]:
                self.merge(db,item)
        except Exception:
            self.rows=before
            raise
        db.execute("INSERT OR REPLACE INTO service_seen VALUES(?,?,?)",(pk,epoch,packet["end"]))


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

    def health(self,ok,now):
        self.last=now
        if ok:
            if not self.success:
                self.since=now
            self.success+=1
            self.failures=0
            self.healthy=True
        else:
            self.success=0
            self.failures+=1
            if self.failures>=3:
                self.healthy=False

    def members(self,cfg,now):
        for k in set(cfg["voters"]) | set(cfg["priority"]):
            p=self.r.get("pulse/"+k)
            if p and -2<=now-p["time"]<FRESH and p["version"]==cfg["version"]:
                yield k,p

    def winner(self,cfg,now):
        current=dict(self.members(cfg,now))
        votes=Counter(p["choice"] for k,p in current.items() if k in cfg["voters"] and p["term"]==int(now//TERM))
        for k,count in votes.items():
            if count>len(cfg["voters"])//2 and current.get(k,{}).get("ok") and k in cfg["priority"]:
                return k

    def pulse(self,cfg,now,acks):
        r=self.r
        term=int(now//TERM)
        current=dict(self.members(cfg,now))
        eligible=[k for k,p in current.items() if p["ok"] and k in cfg["priority"]]
        choice=""
        if eligible:
            stable=[k for k in eligible if now-current[k]["since"]>=90]
            incumbent=next((p["choice"] for p in current.values() if p["choice"] in eligible),None)
            pool=stable or ([incumbent] if incumbent else eligible)
            choice=min(pool,key=lambda k:(-cfg["priority"][k],current[k]["since"],k))
        with r.board.db() as db,db:
            db.execute("BEGIN IMMEDIATE")
            old=db.execute("SELECT term,choice FROM terms WHERE service=?",(self.service,)).fetchone()
            token=cfg["version"]+"/"+choice
            if old and old[0]>=term:
                choice=old[1].split("/")[-1] if old[0]==term and old[1].startswith(cfg["version"]+"/") else ""
            elif choice:
                db.execute("INSERT OR REPLACE INTO terms VALUES(?,?,?)",(self.service,term,token))
        r.put("pulse/"+r.me,dict(version=cfg["version"],time=now,term=term,choice=choice,
              ok=self.healthy and now-self.last<FRESH,since=self.since,failures=self.failures,acks=acks))

    def allowed(self,cfg,now,seconds=0):
        return (self.healthy and now-self.last<FRESH and GUARD<=now%TERM<TERM-GUARD-seconds
                and self.winner(cfg,now)==self.r.me)
