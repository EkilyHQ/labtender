"""Signed store-and-forward chat. Only adjacent group members exchange pages."""
import base64
import json
import re
import secrets
import sqlite3
import time
from contextlib import closing

from fastapi import HTTPException, Request, Response

import studio_members as sm

SYNC = "/manage/chat/exchange"
LIMIT = 480 * 1024
CHANNELS = ("studio", "events", "board")
DOMAIN = b"chat"
ARCHIVE = b"studio-chat-history"
INVALID = sm.INVALID + (sqlite3.Error, OSError, HTTPException, AttributeError)


def valid(row, log, *, archived=False):
    sm.require(set(row) == {"group","author","name","nonce","at","channel","text","card","image","signature"})
    sm.require(row["group"] == log.group and row["author"] in (log.cards if archived else log.active))
    sm.require(re.fullmatch("[a-f0-9]{32}",row["nonce"]) and row["channel"] in CHANNELS)
    sm.require(isinstance(row["name"],str) and 0 < len(row["name"]) <= 128 and row["name"].isprintable())
    sm.require(type(row["at"]) is int and 0 < row["at"] < 10**13)
    sm.require(isinstance(row["text"],str) and len(row["text"]) <= 3000)
    pic, card = row["image"], row["card"]
    sm.require(isinstance(pic,str) and len(pic)<=380000 and (pic or card or row["text"].strip()))
    if pic:
        sm.require(base64.b64decode(pic,validate=True).startswith(b"\xff\xd8\xff"))
    if card is not None:
        sm.require(set(card)=={"type","node","device","label","key"} and
                   all(isinstance(v,str) and len(v)<=250 for v in card.values()))
        sm.require(card["type"] in ("device","task","material","file") and card["label"].strip())
        if card["type"]=="file":
            sm.require(re.fullmatch("[a-f0-9]{64}",card["key"]))
        else:
            sm.require(sm.TOKEN.fullmatch(card["device"]) and re.fullmatch("[a-f0-9]{32}",card["node"]))
            if card["type"]=="task":
                sm.require(re.fullmatch("[1-9][0-9]{0,15}",card["key"]) and int(card["key"]) < 2**53)
    sm.verify(row["author"],DOMAIN,row)


class Board:
    def __init__(self,room):
        self.room=room
        self.group=None
        self.previous={}
        self.pending=set()
        from telegram_bridge import Bridge
        self.bridge=Bridge(self)

    def active(self,pk=None):
        r=self.room
        log=r.workspace.log
        if not (log and r.key and r.path and not r.workspace.invalid):
            return False
        if self.group!=log.group or self.key is not r.key:
            self.key=r.key
            self.secret=sm.signer(r.key)
            self.me=sm.raw(self.secret).hex()
            self.path=r.path.with_name("chat-"+sm.digest(log.group)+".sqlite3")
            with self.db() as db, db:
                db.executescript("""
                CREATE TABLE IF NOT EXISTS messages(seq INTEGER PRIMARY KEY, author TEXT, nonce TEXT,
                  channel TEXT, doc BLOB, UNIQUE(author,nonce));
                CREATE INDEX IF NOT EXISTS timeline ON messages(channel,seq);
                CREATE TABLE IF NOT EXISTS history_cursors(peer TEXT PRIMARY KEY, epoch TEXT, pos INTEGER);
                CREATE TABLE IF NOT EXISTS meta(id INTEGER PRIMARY KEY, epoch TEXT);
                """)
                db.execute("INSERT OR IGNORE INTO meta VALUES(1,?)",(secrets.token_hex(16),))
                self.epoch=db.execute("SELECT epoch FROM meta").fetchone()[0]
            self.group=log.group
            self.previous.clear()
        if self.me not in log.active:
            return False
        if pk is None:
            return True
        link=r.links.get(pk,{})
        return link.get("group")==log.group and any(c["node"]==link["node"] and c["key"]==link["key"] for c in log.active.values())

    def db(self):
        return closing(sqlite3.connect(self.path,timeout=.2))

    def store(self,db,row, *, archived=False):
        valid(row,self.room.workspace.log, archived=archived)
        db.execute("INSERT OR IGNORE INTO messages(author,nonce,channel,doc) VALUES(?,?,?,?)",
                   (row["author"],row["nonce"],row["channel"],sm.canonical(row)))

    def publish(self,channel,text,card=None,image="",nonce=None):
        if not self.active():
            raise HTTPException(403,"请先加入工作室")
        row=sm.signed(self.secret,DOMAIN,dict(group=self.group,author=self.me,
            name=self.room.identity.get("name") or self.room.workspace.log.active[self.me]["name"],
            nonce=nonce or secrets.token_hex(16),at=int(time.time()*1000),
            channel=channel,text=text,card=card,image=image))
        with self.db() as db, db:
            self.store(db,row)
        return {"nonce":row["nonce"]}

    def observe(self,devices):
        try:
            if not self.active():
                self.previous.clear()
                return
            for d in devices:
                if not d.get("online"):
                    continue
                flags=set()
                if d.get("state")=="FINISH":
                    flags.add("打印完成 · "+str(d.get("task") or "未命名任务")[:128])
                if d.get("errors") or d.get("state") in ("FAILED","ERROR"):
                    flags.add("设备故障，请检查设备详情")
                for tray in d.get("materials") or []:
                    left=tray.get("remaining")
                    if isinstance(left,(int,float)) and 0<=left<=10 and tray.get("type"):
                        flags.add(f'{tray.get("label","耗材")} 余量不足（≤10%）')
                prior=self.previous.get(d["id"])
                self.previous[d["id"]]=flags
                if prior is not None:
                    for message in flags-prior:
                        self.publish("events",d["name"]+" · "+message,
                            dict(type="device",label=d["name"],node=self.room.identity["nodeId"],device=d["id"],key=""))
        except INVALID:
            pass  # Optional chat must never stop printer collection.

    def status(self,pk):
        try:
            if self.active(pk) and self.bridge.r.ready():
                with self.db() as db:
                    # A v1 cursor may have skipped an entire departed author's
                    # history. Replay once per peer with the existing nonce keys.
                    seen=db.execute("SELECT epoch,pos FROM history_cursors WHERE peer=?",(pk,)).fetchone()
                    return dict(service=self.bridge.r.status(db,pk),epoch=self.epoch,last=db.execute("SELECT coalesce(max(seq),0) FROM messages").fetchone()[0],
                                seen=list(seen or ("",0)))
        except INVALID:
            pass

    def page(self,db,seen):
        epoch,pos=seen
        sm.require(type(pos) is int and 0<=pos<2**63)
        pos=pos if epoch==self.epoch else 0
        rows=[]
        size=0
        log=self.room.workspace.log
        archived=[]
        for seq,author,doc in db.execute("SELECT seq,author,doc FROM messages WHERE seq>? ORDER BY seq LIMIT 48",(pos,)):
            if size+len(doc)>LIMIT-80000:
                break
            pos=seq
            if author in log.cards:
                row=json.loads(doc)
                if author not in log.active:
                    valid(row, log, archived=True)
                    sm.require(author == row["author"])
                    archived.append(sm.digest(row))
                rows.append(row)
                size+=len(doc)
        result=dict(epoch=self.epoch,end=pos,rows=rows)
        if archived:
            result["archive"]=sm.signed(self.secret,ARCHIVE,dict(
                group=self.group, membership=log.version, by=self.me, epoch=self.epoch,
                end=pos, digests=archived))
        return result

    def ingest(self,db,pk,data):
        epoch,end,rows=data["epoch"],data["end"],data["rows"]
        sm.require(re.fullmatch("[a-f0-9]{32}",epoch) and type(end) is int and 0<=end<2**63)
        sm.require(isinstance(rows,list) and len(rows)<=48)
        # A departed author's signature alone cannot introduce a new
        # message. Require an attestation by this exact, still-authorized
        # neighbor over its previously accepted local rows.
        log=self.room.workspace.log
        witness=data.get("archive")
        if witness is not None:
            sm.require(self.active(pk))
            author=witness["by"]
            link=self.room.links[pk]
            sm.require(author in log.active and log.active[author]["key"] == link["key"]
                       and log.active[author]["node"] == link["node"])
            sm.verify(author, ARCHIVE, witness)
            sm.require(witness["group"] == self.group and witness["membership"] == log.version
                       and witness["epoch"] == epoch and witness["end"] == end
                       and witness["digests"] == [sm.digest(r) for r in rows if r["author"] not in log.active])
        for row in rows:
            if isinstance(row,dict) and row.get("author") in log.cards and row["author"] not in log.active:
                if witness is not None:
                    self.store(db,row,archived=True)
                continue
            self.store(db,row)
        if "service" in data:
            self.bridge.r.ingest(db,pk,epoch,data["service"])
        db.execute("""INSERT INTO history_cursors VALUES(?,?,?) ON CONFLICT(peer) DO UPDATE SET
          pos=CASE WHEN epoch=excluded.epoch THEN max(pos,excluded.pos) ELSE excluded.pos END,
          epoch=excluded.epoch""",(pk,epoch,end))

    async def sync(self,pk,link,remote):
        if pk in self.pending or not isinstance(remote,dict):
            return
        self.pending.add(pk)
        try:
            local=self.status(pk)
            if not local or self.room.links.get(pk) is not link:
                return
            other=remote.get("service")
            dirty=other and (other["seen"]!=[local["epoch"],local["service"]["last"]] or
                             local["service"]["seen"]!=[remote["epoch"],other["last"]])
            if not dirty and local["seen"]==[remote["epoch"],remote["last"]] and remote["seen"]==[local["epoch"],local["last"]]:
                return
            with self.db() as db:
                packet=self.page(db,remote["seen"]) | dict(seen=local["seen"],group=self.group)
                if dirty:
                    packet.update(service=self.bridge.r.page(db,other["seen"]),serviceSeen=local["service"]["seen"])
            raw=await self.room.file_request(pk,SYNC,LIMIT,body=sm.canonical(packet))
            if self.room.links.get(pk) is link and self.active(pk) and self.group==packet["group"]:
                with self.db() as db, db:
                    self.ingest(db,pk,json.loads(raw))
        except INVALID:
            pass
        finally:
            self.pending.discard(pk)

    def install(self,admin):
        import mesh
        self.bridge.install(admin)
        @admin.post(SYNC)
        async def exchange(req:Request):
            pk=req.scope.get(mesh.CALLER)
            data=await mesh.settings_body(req,limit=LIMIT)
            if (not pk or not req.scope.get(mesh.TUNNEL,lambda:False)() or not self.active(pk)
                    or data.get("group")!=self.group or not self.bridge.r.ready()):
                raise HTTPException(403)
            try:
                with self.db() as db, db:
                    self.ingest(db,pk,data)
                    result=self.page(db,data["seen"])
                    if "serviceSeen" in data:
                        result["service"]=self.bridge.r.page(db,data["serviceSeen"])
                    return result
            except INVALID:
                raise HTTPException(400,"无法同步聊天记录") from None

        def browser(req):
            if mesh.TUNNEL in req.scope or req.scope.get("labtender.mcp"):
                raise HTTPException(403)

        @admin.get("/manage/chat")
        async def read(req:Request,channel:str="",before:int=0):
            browser(req)
            if not self.active():
                return {"enabled":False}
            with self.db() as db:
                active = tuple(self.room.workspace.log.cards)
                authors = "author IN (" + ",".join("?" for _ in active) + ")"
                result=dict(enabled=True,group=self.group,epoch=self.epoch,node=self.room.identity["nodeId"],
                            channels={},unread={},items=[])
                for name in CHANNELS:
                    since=req.query_params.get(name,"0") if req.query_params.get("epoch")==self.epoch else "0"
                    cursor=int(since) if re.fullmatch("[0-9]{1,18}",since) else 0
                    result["unread"][name]=db.execute("SELECT count(*) FROM messages WHERE channel=? AND seq>? AND (author!=? OR channel='events') AND "+authors,(name,cursor,self.me,*active)).fetchone()[0]
                    result["channels"][name]=db.execute("SELECT coalesce(max(seq),0) FROM messages WHERE channel=? AND "+authors,(name,*active)).fetchone()[0]
                if not 0<=before<2**63: raise HTTPException(400)
                if channel in CHANNELS:
                    external=self.bridge.external()
                    for seq,doc in db.execute("SELECT seq,doc FROM messages WHERE channel=? AND seq<? AND "+authors+" ORDER BY seq DESC LIMIT 41",
                                               (channel,before or 2**63-1,*active)):
                        if len(result["items"])==40:
                            result["more"]=True
                            break
                        row=json.loads(doc)
                        c=self.room.workspace.log.cards[row["author"]]
                        guest=row["nonce"] in external
                        result["items"].append(dict(seq=seq,node=c["node"],name="Telegram" if guest else row["name"],external=guest,at=row["at"],
                            text=row["text"],card=row["card"],image=bool(row["image"]),mine=not guest and row["author"]==self.me))
                return result

        @admin.get("/manage/chat/image/{seq}")
        async def image(req:Request,seq:int,epoch:str):
            browser(req)
            if self.active() and epoch==self.epoch and 0<seq<2**63:
                with self.db() as db:
                    row=db.execute("SELECT doc FROM messages WHERE seq=?",(seq,)).fetchone()
                    if row and (doc:=json.loads(row[0]))["author"] in self.room.workspace.log.cards and (pic:=doc["image"]):
                        return Response(base64.b64decode(pic),media_type="image/jpeg",headers={"X-Content-Type-Options":"nosniff"})
            raise HTTPException(404)

        @admin.post("/manage/chat")
        async def send(req:Request):
            browser(req)
            data=await mesh.settings_body(req,limit=LIMIT)
            if not self.active() or data.get("epoch")!=self.epoch:
                raise HTTPException(409,"工作室已变化，请刷新")
            try:
                sm.require(data["channel"] in ("studio","board") and re.fullmatch("[a-f0-9]{32}",data["nonce"]))
                return self.publish(data["channel"],data["text"],data.get("card"),data.get("image",""),data["nonce"])
            except INVALID:
                raise HTTPException(400,"消息或附件无效") from None
