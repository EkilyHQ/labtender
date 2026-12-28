"""Telegram bridge. External messages are data only, never device commands."""
import asyncio
from contextlib import closing
import base64
import io
import json
import re
import secrets
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta

import httpx
import telegram_cards
from PIL import Image
from fastapi import HTTPException, Request

import studio_members as sm
import resident_council as council
from resident import Records, Lease, TERM, FRESH, REQUEST_WINDOW


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def request(token, method, data, image=None):
    # Build the multipart body without making a logged httpx request.
    base="https://api.telegram.org/"
    download=method.startswith("photos/")
    if not download and method not in ("sendMessage","sendPhoto","getUpdates","getMe","getFile"):
        raise ValueError()
    if download:
        if not re.fullmatch(r"photos/[a-zA-Z0-9_.-]+",method):
            raise ValueError()
        req=urllib.request.Request(base+"file/bot"+token+"/"+method)
    else:
        form=httpx.Request("POST","https://localhost",data=data,
             files={"photo":("photo.jpg",image,"image/jpeg")} if image else None)
        req=urllib.request.Request(base+"bot"+token+"/"+method,form.read(),
             {"Content-Type":form.headers.get("Content-Type","application/x-www-form-urlencoded")})
    with urllib.request.build_opener(NoRedirect).open(req,timeout=6) as res:
        raw=res.read(2_000_001)
        if len(raw)>2_000_000:
            raise ValueError()
        if download:
            with Image.open(io.BytesIO(raw)) as pic:
                if pic.width*pic.height>12000000:
                    raise ValueError()
                pic.thumbnail((1000,1000))
                out=io.BytesIO()
                pic.convert("RGB").save(out,"JPEG",quality=70)
                if out.tell()>280000:
                    raise ValueError()
                return base64.b64encode(out.getvalue()).decode()
        reply=json.loads(raw)
        if reply["ok"]:
            return reply["result"]
        raise ValueError()


class Bridge:
    def __init__(self,board):
        self.board=board
        self.r=Records(board)
        self.lease=Lease(self.r,"telegram")
        self.version=None
        self.report=None
        self.card_details=None
        self.error=""
        self.last_poll=0

    def config(self):
        if not self.r.ready():
            return None
        return council.resolve(self.r, self.r.get("telegram"))

    def configure(self,token,priority,daily):
        r=self.r
        old=r.rows.get("telegram",{}).get("data")
        if not (isinstance(token,str) and re.fullmatch(r"[0-9]{4,16}:[A-Za-z0-9_-]{25,80}",token)
                and isinstance(priority,dict) and 1<=len(priority)<=32
                and all(k in r.active and type(v) is int and 0<=v<=100 for k,v in priority.items())):
            raise HTTPException(400,"请检查 Token 和候选主机")
        voters=old["voters"] if old else council.target(r) or sorted(r.active)
        resolved = council.election(r, old)[1] if old else voters
        if len(set(resolved)&r.active.keys())<=len(resolved)//2:
            raise HTTPException(409,"原投票成员不足多数")
        version=secrets.token_hex(16)
        boxes={k:sm.envelope_key(self.board.key,r.active[k]["key"]).encrypt(
            sm.canonical(dict(token=token,version=version,recipient=k))).decode() for k in priority}
        r.put("telegram",dict(version=version,priority=priority,voters=voters,boxes=boxes,
              bot=token.split(":")[0],daily=daily is True,enabled=True))

    def secret(self,cfg):
        r=self.r
        author=r.rows["telegram"]["by"]
        raw=sm.envelope_key(self.board.key,r.active[author]["key"]).decrypt(cfg["boxes"][r.me].encode())
        doc=json.loads(raw)
        sm.require(doc["recipient"]==r.me and doc["version"]==cfg.get("grant", cfg["version"]))
        sm.require(re.fullmatch(r"[0-9]{4,16}:[A-Za-z0-9_-]{25,80}",doc["token"]))
        return doc["token"]

    def live(self,cfg,seconds=0):
        return (cfg==self.config() and cfg["enabled"] and self.r.me in cfg["priority"]
                and not council.plan(self.r, cfg) and self.lease.allowed(cfg,time.time(),seconds))

    async def api(self,cfg,method,data,image=None):
        if method!="getMe" and not self.live(cfg,REQUEST_WINDOW):
            raise PermissionError()
        token=self.secret(cfg)
        result=await asyncio.wait_for(asyncio.to_thread(request,token,method,data,image),7)
        # Persist an already accepted send even if the lease expired in flight.
        if method not in ("getMe","sendPhoto","sendMessage") and not self.live(cfg):
            raise PermissionError()
        return result

    def prefix(self,cfg):
        return "tg/"+cfg["bot"]+"/"

    def acks(self,cfg):
        prefix=self.prefix(cfg)
        cursor=self.r.get(prefix+"cursor")
        excluded=set()
        if cursor:
            incoming=self.r.get(prefix+"in/"+str(cursor-1))
            if incoming:
                with self.board.db() as db:
                    if not db.execute("SELECT 1 FROM messages WHERE nonce=?",(incoming["nonce"],)).fetchone():
                        excluded.add(prefix+"cursor")
        return [sm.digest(self.r.rows[k]) for k in sorted(
            (k for k in self.r.rows if k.startswith(prefix) and k not in excluded and self.r.get(k)),
            key=lambda k:(k==prefix+"cursor",self.r.rows[k]["at"]),reverse=True)[:64]]

    def receipt(self,key):
        # A revoked sender's last receipt must still prevent automatic replay.
        return self.r.rows.get(key,{}).get("data",{})

    def committed(self,cfg,key):
        h=sm.digest(self.r.rows[key])
        return sum(h in p["acks"] for k,p in self.lease.members(cfg,time.time()) if k in cfg["voters"])>len(cfg["voters"])//2

    def routes(self,cfg):
        return self.r.get(self.prefix(cfg)+"routes",{})

    async def incoming(self,cfg,update):
        r=self.r
        root=self.prefix(cfg)
        uid=update["update_id"]
        m=update.get("message",{})
        chat=m.get("chat",{})
        if chat.get("type") not in ("group","supergroup") or m.get("from",{}).get("is_bot"):
            return
        dest=dict(chat_id=chat["id"],message_thread_id=m.get("message_thread_id",0))
        text=(m.get("text") or m.get("caption") or "")[:2700]
        if text.startswith("/bind "):
            code=r.get(root+"binding",{})
            if code.get("expires",0)>time.time() and secrets.compare_digest(
                    sm.digest(text[6:].strip()),code.get("digest","")):
                r.put(root+"binding",dict(dest=dest,title=str(chat.get("title",""))[:80],
                      channel=code["channel"],expires=code["expires"]))
            return
        for channel,binding in self.routes(cfg).items():
            if binding["dest"]!=dest or not binding["incoming"]:
                continue
            name=str(m.get("from",{}).get("first_name","访客"))[:50]
            pic=""
            if m.get("photo"):
                photos=[x for x in m["photo"] if x.get("file_size",0)<1800000]
                if photos:
                    file=await self.api(cfg,"getFile",{"file_id":photos[-1]["file_id"]})
                    pic=await self.api(cfg,file["file_path"],{})
            if text or pic:
                nonce=sm.digest([cfg["bot"],uid])[:32]
                if not self.live(cfg):
                    return
                with self.board.db() as db:
                    duplicate=db.execute("SELECT 1 FROM messages WHERE nonce=?", (nonce,)).fetchone()
                if not duplicate:
                    self.board.publish(channel,"[Telegram] "+name+" · "+text,image=pic,nonce=nonce)
                r.put(root+"in/"+str(uid),dict(nonce=nonce,message=m.get("message_id"),dest=dest))
            break

    def external(self):
        return {row["data"]["nonce"] for k,row in self.r.rows.items()
                if k.startswith("tg/") and "/in/" in k and isinstance(row["data"],dict)
                and "nonce" in row["data"]}

    async def poll(self,cfg):
        key=self.prefix(cfg)+"cursor"
        prior=self.r.get(key)
        if prior and not self.committed(cfg,key):
            return
        updates=await self.api(cfg,"getUpdates",dict(offset=prior or 0,timeout=3,limit=1,
            allowed_updates='["message"]'))
        if updates:
            update=updates[0]
            if update["update_id"]>=(prior or 0):
                await self.incoming(cfg,update)
                if self.live(cfg):
                    self.r.put(key,update["update_id"]+1)

    async def deliver(self,cfg,key,dest,text,pic,card=None):
        item=self.receipt(key)
        if not item:
            # Leave room for quorum propagation, enrichment and the Bot API.
            if not self.live(cfg,22):
                return
            self.r.put(key,dict(status="reserved",owner=self.r.me,term=int(time.time()//TERM),dest=dest))
            return
        if item["status"]!="reserved":
            return
        now = time.time()
        term = int(now//TERM)
        # A reservation has never hit Telegram. It may finish across a
        # continuous renewal on the same installation only. The pre-send
        # "unknown" write below is still terminal under every handover.
        continuous = (item["term"] == term-1 and self.lease.winner(cfg, now, -1) == self.r.me
                      and self.live(cfg, REQUEST_WINDOW))
        if item["owner"]!=self.r.me or (item["term"]!=term and not continuous):
            self.r.put(key,dict(status="unknown",dest=dest,reason="reservation_expired"))
            return
        if not self.committed(cfg,key) or not self.live(cfg,REQUEST_WINDOW):
            return
        payload={k:v for k,v in dest.items() if v}
        image=base64.b64decode(pic) if pic else None
        if card:
            detail={}
            def allowed():
                return card["type"]=="file" or any(m["node"]==card["node"] for m in self.r.active.values())
            if allowed() and self.card_details and card["type"]!="file":
                try:
                    await asyncio.wait_for(self.card_details(card,detail,not image),2)
                except Exception:
                    pass  # Optional metadata must not block a signed chat reference.
            if not self.live(cfg,REQUEST_WINDOW):
                return
            if not allowed():
                detail={}
            ip=telegram_cards.remote(self.board.room,self.r.active)
            image=image or detail.get("photo")
            payload.update(telegram_cards.render(card,text,detail,ip,bool(image)))
        else:
            payload["caption" if pic else "text"]=text[:1024 if pic else 4096]
        if not self.live(cfg,REQUEST_WINDOW) or self.receipt(key)!=item or not self.committed(cfg,key):
            return
        # Only a confirmed Bad Request permits changing the payload and sending again.
        while True:
            method="sendPhoto" if image else "sendMessage"
            pending=dict(status="unknown",dest=dest,method=method,reason="waiting")
            self.r.put(key,pending)
            try:
                result=await self.api(cfg,method,payload,image)
            except urllib.error.HTTPError as error:
                reason=error.read(2048).lower() if error.code==400 else b""
                buttons=(b"button_url_invalid" in reason or
                         (b"button url" in reason and b"invalid" in reason))
                bad_photo=any(v in reason for v in (b"photo_invalid",b"image_process_failed",
                    b"photo_ext_invalid",b"photo_invalid_dimensions",b"wrong file identifier"))
                if card and buttons and "reply_markup" in payload and self.live(cfg,REQUEST_WINDOW):
                    rows=json.loads(payload.pop("reply_markup"))["inline_keyboard"]
                    field="caption" if image else "text"
                    links="\n".join(b["url"] for b in rows[0])
                    if len(links)+len(payload[field])<(1024 if image else 4096):
                        payload[field]+="\n"+links
                    continue
                if bad_photo and card and image and not pic and self.live(cfg,REQUEST_WINDOW):
                    image=None
                    payload["text"]=payload.pop("caption")
                    continue
                self.r.put(key,dict(pending,reason="HTTP "+str(error.code)))
                raise
            except Exception as exc:
                self.r.put(key,dict(pending,reason=type(exc).__name__))
                raise
            self.r.put(key,dict(status="sent",dest=dest,message=result["message_id"],method=method))
            return

    async def outbound(self,cfg):
        r=self.r
        for channel,binding in self.routes(cfg).items():
            if not binding["outgoing"]:
                continue
            dest=binding["dest"]
            prefix=self.prefix(cfg)+"out/"+sm.digest([channel,dest])[:16]+"/"
            now=datetime.now().astimezone()
            if cfg["daily"] and channel=="board" and now.hour>=9 and self.report:
                day=now.date()-timedelta(days=1)
                key=prefix+str(day)
                if self.receipt(key).get("status") not in ("sent","unknown"):
                    text=await self.report(day)
                    await self.deliver(cfg,key,dest,text,None)
                    return
            # A partially consumed cursor holds SQLite's read lock even after
            # connection.close(). Finalize it before committing a reservation.
            with self.board.db() as db, closing(db.execute(
                    "SELECT doc FROM messages WHERE channel=? ORDER BY seq",(channel,))) as cursor:
                for (raw,) in cursor:
                    row=json.loads(raw)
                    if (row["at"]<binding["start"] or row["author"] not in r.active
                            or row["text"].startswith("[Telegram] ")):
                        continue
                    key=prefix+sm.digest([row["author"],row["nonce"]])
                    if self.receipt(key).get("status") in ("sent","unknown"):
                        continue
                    text=row["name"]+" · "+row["text"]
                    break
                else:
                    continue
            await self.deliver(cfg,key,dest,text,row["image"],row["card"])
            return

    def current(self):
        cfg=self.config()
        if not cfg or not cfg["enabled"] or council.plan(self.r, cfg):
            return
        if cfg["version"]!=self.version:
            self.lease=Lease(self.r,"telegram")
            self.version=cfg["version"]
            self.io_failures=0
            self.retry_after=0
            self.error=""
        return cfg

    async def probe(self):
        cfg = self.current()
        lease = self.lease
        now = time.time()
        tick = time.monotonic()
        if (not cfg or self.r.me not in cfg["priority"] or tick < self.retry_after
                or (lease.probed is not None and 0 <= tick - lease.probed < lease.probe_interval
                    and -2 <= now - lease.last < lease.probe_interval)):
            return
        transient = False
        try:
            info = await self.api(cfg, "getMe", {})
            ok = str(info["id"]) == cfg["bot"]
        except Exception as exc:
            ok = False
            transient = (isinstance(exc, (TimeoutError, ConnectionError, urllib.error.URLError))
                         and not isinstance(exc, urllib.error.HTTPError))
        if cfg == self.config() and self.lease is lease and time.monotonic() >= self.retry_after:
            lease.health(ok, time.time(), transient=transient)

    async def heartbeat(self):
        cfg = self.config()
        await council.follow(self.r, cfg)
        cfg = self.config()
        if pending := council.plan(self.r, cfg):
            council.advance(self.r, cfg, pending)
            return
        cfg = self.current()
        if cfg:
            self.lease.pulse(cfg, time.time(), self.acks(cfg))

    async def tick(self):
        cfg=self.current()
        if not cfg:
            return
        if self.live(cfg,REQUEST_WINDOW):
            try:
                await self.outbound(cfg)
                if self.live(cfg,REQUEST_WINDOW):
                    await self.poll(cfg)
                if cfg != self.config():
                    return
                self.io_failures=0
                self.error=""
            except PermissionError:
                return
            except Exception:
                if cfg != self.config():
                    return
                self.error="Telegram 请求失败，请检查网络与权限"
                self.io_failures+=1
                if self.io_failures>=3:
                    self.retry_after=time.monotonic()+90
                    self.lease.healthy=False
                    self.lease.success=0
                    self.lease.failures=self.io_failures
                    if cfg==self.config():
                        self.lease.pulse(cfg,time.time(),self.acks(cfg))

    async def _repeat(self, operation, interval):
        while True:
            try:
                await operation()
            except Exception:
                self.error="服务暂停，请检查成员和本地存储"
            await asyncio.sleep(interval)

    async def run(self):
        # A slow network probe or long poll cannot hold up voting and durable
        # acknowledgements. Only one worker ever issues delivery/poll requests.
        await asyncio.gather(self._repeat(self.heartbeat, 2), self._repeat(self.probe, 2),
                             self._repeat(self.tick, 2))

    def status(self):
        cfg=self.config()
        r=self.r
        if not r.ready():
            return dict(members=[],enabled=False)
        now=time.time()
        pulses=dict(self.lease.members(cfg,now)) if cfg else {}
        online={h["node"]:h["name"] for h in self.board.room.topology()["peers"] if h.get("connected")}
        winner=self.lease.winner(cfg,now) if cfg and cfg["enabled"] else None
        voters = cfg["voters"] if cfg else list(r.active)
        quorum = len(voters)//2+1
        fresh = len(pulses.keys() & set(voters))
        votes = self.lease.tally(cfg, pulses, int(now//TERM)) if cfg else {}
        candidates = sum(k in cfg["priority"] and p["ok"] for k,p in pulses.items())
        pending = council.plan(r, cfg)
        serving = bool(not pending and winner and (self.lease.allowed(cfg, now, REQUEST_WINDOW)
                       if winner == r.me else self.lease.covers(cfg, now, winner, REQUEST_WINDOW)))
        phase = ("changing" if pending else "disabled" if not cfg or not cfg["enabled"] else
                 "running" if serving else "quorum" if fresh < quorum else
                 "unreachable" if not candidates else "handoff" if winner else "election")
        binding=r.get(self.prefix(cfg)+"binding",{}) if cfg else {}
        members=[]
        participants = council.participants(r, cfg) if cfg else set()
        for k,c in r.active.items():
            pulse=pulses.get(k,{})
            members.append(dict(key=k,name=self.board.room.identity.get("name",c["name"]) if k==r.me else online.get(c["node"],c["name"]),
                priority=cfg["priority"].get(k) if cfg else None,voter=not cfg or k in cfg["voters"],
                voterReady=k in participants,online=k==r.me or c["node"] in online,reachable=pulse.get("ok"),failures=pulse.get("failures",0)))
        linked = council.linked(r)
        return dict(enabled=bool(cfg and cfg["enabled"]),daily=bool(cfg and cfg["daily"]),members=members,
            studioVoters=bool(linked),
            canChange=bool(not linked and cfg and cfg["enabled"] and not pending and r.me in cfg["priority"]),
            version=cfg["version"] if cfg else None, changing=pending[2] if pending else None,
            owner=winner if not pending else None,term=int(now//TERM),quorum=quorum,phase=phase,serving=serving,
            voters=len(voters),fresh=fresh,ballots=sum(votes.values()),candidates=candidates,
            votes=max(votes.values(),default=0),
            binding=binding if binding.get("expires",0)>now and "dest" in binding else None,
            routes=self.routes(cfg) if cfg else {},error=self.error,
            deliveryErrors={k:v["data"].get("reason","unknown") for k,v in r.rows.items()
                            if cfg and k.startswith(self.prefix(cfg)+"out/") and v["data"].get("status")=="unknown"},
            uncertain=[k for k,v in r.rows.items() if cfg and k.startswith(self.prefix(cfg)+"out/")
                       and v["data"].get("status")=="unknown"][:20])

    def change(self,d):
        r=self.r
        cfg=self.config()
        if not r.ready():
            raise HTTPException(403)
        action=d.get("action")
        if council.plan(r, cfg) and action != "stop":
            raise HTTPException(409, "投票成员正在交接，暂时不能修改服务")
        if action == "voters":
            if council.linked(r):
                raise HTTPException(409, "常驻服务跟随工作室，请在工作室运行状况中调整投票成员")
            council.propose(r, cfg, d)
            return {}
        if action=="configure":
            self.configure(d.get("token"),d.get("priority"),d.get("daily"))
            return {}
        if not cfg:
            raise HTTPException(409,"请先配置 Bot")
        root=self.prefix(cfg)
        if action=="stop":
            proposal = (cfg.get("pausedElection") or cfg["version"]) if council.plan(r, cfg) else None
            r.put("telegram",dict(r.rows["telegram"]["data"],enabled=False,boxes={},
                                  pausedElection=proposal,version=secrets.token_hex(16)))
        elif action=="code" and d.get("channel") in ("studio","board","events"):
            code=secrets.token_hex(8)
            r.put(root+"binding",dict(channel=d["channel"],digest=sm.digest(code),expires=time.time()+600))
            return {"code":code}
        elif action=="confirm":
            b=r.get(root+"binding",{})
            if "dest" not in b or b["expires"]<=time.time() or b!=d.get("binding"):
                raise HTTPException(409,"请重新核对群组")
            routes=self.routes(cfg).copy()
            routes[b["channel"]]=dict(dest=b["dest"],title=b["title"],start=int(time.time()*1000),
                incoming=d.get("incoming") is True and b["channel"]=="studio",outgoing=d.get("outgoing") is True)
            r.put(root+"routes",routes)
            r.put(root+"binding",{})
        elif action=="unlink":
            routes=self.routes(cfg).copy()
            routes.pop(d.get("channel"),None)
            r.put(root+"routes",routes)
        elif action=="retry" and d.get("key") in self.status()["uncertain"]:
            r.put(d["key"],{})
        else:
            raise HTTPException(400,"不支持的服务操作")
        return {}

    def install(self,admin):
        import mesh
        @admin.api_route("/manage/resident",methods=["GET","POST"])
        async def resident(req:Request):
            if mesh.TUNNEL in req.scope or req.scope.get("labtender.mcp"):
                raise HTTPException(403)
            if req.method=="GET":
                return self.status()
            return self.change(await mesh.settings_body(req,limit=8192))
