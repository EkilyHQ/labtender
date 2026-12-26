"""Loopback-only TLS/MQTT printer simulator. Never forwards I/O to a printer."""
import asyncio
import contextlib
import datetime as dt
import hashlib
import ipaddress
import json
import secrets
import ssl

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID


def fixtures(count=3, *, loopback=False):
    """Ephemeral lab CA, one signed test leaf per simulated device."""
    ca = ec.generate_private_key(ec.SECP256R1())
    issuer = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'Labtender simulation')])
    now = dt.datetime.now(dt.timezone.utc)
    builder = (x509.CertificateBuilder().issuer_name(issuer)
               .not_valid_before(now - dt.timedelta(hours=1)).not_valid_after(now + dt.timedelta(days=2))
               .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca.public_key()), False))
    root = (builder.subject_name(issuer).public_key(ca.public_key()).serial_number(x509.random_serial_number())
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), True)
            .add_extension(x509.KeyUsage(True, False, False, False, False, True, True, False, False), True)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(ca.public_key()), False)
            .sign(ca, hashes.SHA256()))
    pem = serialization.Encoding.PEM
    serials = {}
    for i in range(count):
        key = ec.generate_private_key(ec.SECP256R1())
        serial = f"QADEMOA1{i:03d}"
        names = [x509.DNSName(serial)]
        if loopback:
            names.append(x509.IPAddress(ipaddress.ip_address("127.0.0.1")))
        cert = (builder.subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, serial)]))
                .public_key(key.public_key()).serial_number(x509.random_serial_number())
                .add_extension(x509.SubjectAlternativeName(names), False)
                .add_extension(x509.BasicConstraints(ca=False, path_length=None), True).sign(ca, hashes.SHA256()))
        serials[serial] = dict(leaf=cert.public_bytes(pem).decode(),
            pin=hashlib.sha256(cert.public_bytes(serialization.Encoding.DER)).hexdigest(),
            key=key.private_bytes(pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode(),
            ip=f"192.0.2.{i+12}", code=secrets.token_hex(4))
    return dict(ca=root.public_bytes(pem).decode(), serials=serials)


def packet(kind, data):
    remaining = len(data)
    header = bytearray([kind])
    while remaining > 127:
        header.append((remaining & 127) | 128)
        remaining >>= 7
    header.append(remaining)
    return bytes(header) + data


async def read_packet(reader):
    kind = (await reader.readexactly(1))[0] >> 4
    size = 0
    for shift in (0, 7, 14, 21):
        value = (await reader.readexactly(1))[0]
        size |= (value & 127) << shift
        if value <= 127:
            if size > 65536:
                raise ValueError
            return kind, await reader.readexactly(size)
    raise ValueError


class Broker:
    def __init__(self, serial, identity):
        self.serial = serial
        self.identity = identity
        self.writers = set()
        self.commands = []
        self.accepted = self.attempts = 0
        self.ack = "success"
        self.marker = 22
        self.data = dict(gcode_state="IDLE", sdcard=True, nozzle_diameter="0.4",
            ams=dict(ams=[dict(id="0", info="11001103", tray=[
                dict(id="0", tray_type="PLA", tray_color="FFFFFFFF", tray_info_idx="GFA00",
                     tray_id_name="A00-W1", tray_uuid="a"*32),
                dict(id="1", tray_type="PETG", tray_color="000000FF"),
                dict(id="2", tray_type="PLA", tray_color="3F8E43FF", tray_uuid="b"*32),
            ])], tray_exist_bits="7", tray_reading_bits="0"),
            upgrade_state=dict(status="IDLE"), print_error=0, hms=[], mc_percent=0)

    async def start(self, folder):
        cert = folder / (self.serial + ".crt")
        key = folder / (self.serial + ".key")
        cert.write_text(self.identity["leaf"])
        key.write_text(self.identity["key"])
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(cert, key)
        self.server = await asyncio.start_server(self.handle, "127.0.0.1", 0, ssl=ctx)
        self.port = self.server.sockets[0].getsockname()[1]

    def report(self, writer, data):
        topic = f"device/{self.serial}/report".encode()
        body = len(topic).to_bytes(2, "big") + topic + json.dumps(dict(print=data)).encode()
        writer.write(packet(0x30, body))

    def push(self):
        for writer in list(self.writers):
            self.report(writer, dict(self.data, nozzle_temper=self.marker))

    async def handle(self, reader, writer):
        try:
            while True:
                kind, data = await read_packet(reader)
                if kind == 1:
                    self.attempts += 1
                    ok = data.endswith(b"\x00\x04bblp\x00\x08" + self.identity["code"].encode())
                    writer.write(packet(0x20, b"\x00\x00" if ok else b"\x00\x05"))
                    if not ok:
                        return
                    self.accepted += 1
                elif kind == 8:
                    writer.write(packet(0x90, data[:2] + b"\x00"))
                    self.writers.add(writer)
                    self.push()
                elif kind == 12:
                    writer.write(packet(0xD0, b""))
                elif kind == 14:
                    return
                elif kind == 3:
                    body = json.loads(data[2 + int.from_bytes(data[:2], "big"):])
                    if "pushing" in body:
                        self.push()
                    else:
                        item = next(iter(body.values()))
                        self.commands.append((item.get("command"), item.get("sequence_id")))
                        if self.ack:
                            self.report(writer, {k: item[k] for k in ("command", "sequence_id")} | dict(result=self.ack))
                await writer.drain()
        except (OSError, asyncio.IncompleteReadError, ValueError):
            pass
        finally:
            self.writers.discard(writer)
            writer.close()
            with contextlib.suppress(OSError):
                await writer.wait_closed()

    async def stop(self):
        for writer in list(self.writers):
            writer.close()
        self.server.close()
        await self.server.wait_closed()
