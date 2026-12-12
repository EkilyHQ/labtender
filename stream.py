"""One H.264 key frame from Bambu RTSPS, interleaved TCP only."""

import base64
import hashlib
import re
import subprocess
import time


def digest(text):
    return hashlib.md5(text.encode(), usedforsecurity=False).hexdigest()


def still(sock, printer):
    url = f"rtsps://{printer.host}:322/streaming/live/1"
    seq = 0
    session = ""
    auth = ""
    deadline = time.monotonic() + 10
    with sock.makefile("rb") as stream:

        def read(n):
            if time.monotonic() > deadline:
                raise TimeoutError
            buf = stream.read(n)
            if len(buf) != n:
                raise OSError("Incomplete stream")
            return buf

        def request(method, target, extra=""):
            nonlocal seq, auth, session
            seq += 1
            headers = f"{method} {target} RTSP/1.0\r\nCSeq: {seq}\r\n{extra}"
            if auth:
                realm, nonce = auth
                response = digest(
                    f'{digest("bblp:"+realm+":"+printer.code)}:{nonce}:{digest(method+":"+target)}'
                )
                headers += f'Authorization: Digest username="bblp", realm="{realm}", nonce="{nonce}", uri="{target}", response="{response}"\r\n'
            if session:
                headers += f"Session: {session}\r\n"
            sock.sendall((headers + "\r\n").encode())
            status = stream.readline(4096)
            fields = {}
            for _ in range(64):
                line = stream.readline(4096)
                if line == b"\r\n":
                    break
                k, v = line.decode().split(":", 1)
                fields[k.lower()] = v.strip()
            length = int(fields.get("content-length", 0))
            if not 0 <= length <= 65536:
                raise ValueError
            body = read(length).decode()
            if b" 401 " in status and not auth:
                match = re.search(
                    r'realm="([^"]+)",\s*nonce="([^"]+)"',
                    fields.get("www-authenticate", ""),
                )
                if match:
                    auth = match.groups()
                    return request(method, target, extra)
            if b" 200 " not in status:
                raise OSError("RTSP " + method + " failed")
            if "session" in fields:
                session = fields["session"].split(";")[0]
            return body, fields

        sdp, fields = request("DESCRIBE", url, "Accept: application/sdp\r\n")
        video = sdp.split("m=video ", 1)[-1].split("\nm=")[0]
        track = re.search(r"a=control:([^\s]+)", video)
        if not track or "H264" not in video:
            raise OSError("Missing H264 video")
        base = fields.get("content-base", url).rstrip("/")
        target = base + "/" + track[1].split("/")[-1]
        request("SETUP", target, "Transport: RTP/AVP/TCP;unicast;interleaved=0-1\r\n")
        request("PLAY", base + "/", "Range: npt=0.000-\r\n")
        data = bytearray()
        prefix = b"\x00\x00\x00\x01"
        params = re.search(r"sprop-parameter-sets=([^;\s]+)", video)
        if params:
            for param in params[1].split(","):
                data.extend(prefix + base64.b64decode(param))
        key = False
        while len(data) < 4000000:
            header = read(4)
            if header[0] != 36:
                raise OSError("Unexpected RTSP data")
            packet = read(int.from_bytes(header[2:], "big"))
            if header[1] or len(packet) < 14:
                continue
            pos = 12 + 4 * (packet[0] & 15)
            if packet[0] & 16:
                pos += 4 + 4 * int.from_bytes(packet[pos + 2 : pos + 4], "big")
            nal = packet[pos:]
            if len(nal) < 2:
                continue
            kind = nal[0] & 31
            if kind == 28:
                kind = nal[1] & 31
                if kind not in (5, 7, 8):
                    continue
                if nal[1] & 128:
                    data.extend(prefix + bytes([(nal[0] & 224) | kind]))
                data.extend(nal[2:])
            elif kind in (5, 7, 8):
                data.extend(prefix + nal)
            elif kind == 24:
                rest = nal[1:]
                while len(rest) >= 3:
                    size = int.from_bytes(rest[:2], "big")
                    key |= (rest[2] & 31) == 5
                    data.extend(prefix + rest[2 : 2 + size])
                    rest = rest[2 + size :]
            key |= kind == 5
            if key and packet[1] & 128:
                break
        result = subprocess.run(
            [
                "ffmpeg",
                "-loglevel",
                "error",
                "-threads",
                "2",
                "-f",
                "h264",
                "-i",
                "pipe:0",
                "-frames:v",
                "1",
                "-threads",
                "2",
                "-q:v",
                "4",
                "-f",
                "mjpeg",
                "pipe:1",
            ],
            input=data,
            capture_output=True,
            timeout=7,
        )
        if not result.stdout.startswith(b"\xff\xd8"):
            raise OSError("Frame decode failed")
        return result.stdout
