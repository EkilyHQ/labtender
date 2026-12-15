"""Bounded template downloads. Only data, no redirects or client credentials."""

import asyncio
import ipaddress
import json
import re
import socket
from urllib.parse import urlsplit

import httpx

from device_templates import TemplateError

MAX_BYTES = 512 * 1024
OFFICIAL_URL = (
    "https://raw.githubusercontent.com/EkilyHQ/labtender/main/templates/registry/official.json"
)
OFFICIAL_API_URL = (
    "https://api.github.com/repos/EkilyHQ/labtender/contents/templates/registry/official.json?ref=main"
)


def unique_keys(items):
    result = dict(items)
    if len(result) != len(items):
        raise TemplateError("模板库中有重复字段")
    return result


async def document(response):
    response.raise_for_status()
    if (
        response.status_code != 200
        or response.headers.get("content-encoding", "identity") != "identity"
    ):
        raise ValueError
    raw = bytearray()
    async for block in response.aiter_raw():
        if len(raw) + len(block) > MAX_BYTES:
            raise TemplateError("模板库不能超过 512 KB")
        raw.extend(block)
    return json.loads(raw, object_pairs_hook=unique_keys)


def studio_url(value):
    invalid = TemplateError("请填写公开的 HTTPS 模板库直链，以 .json 结尾，不含凭据和查询参数")
    if (
        not isinstance(value, str)
        or not value.isascii()
        or len(value) > 512
        or not value.isprintable()
    ):
        raise invalid
    try:
        parsed = urlsplit(value)
    except ValueError:
        raise invalid from None
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.netloc.lower() not in (parsed.hostname, parsed.hostname + ":443")
        or "?" in value
        or "#" in value
        or len(parsed.hostname) > 253
        or "." not in parsed.hostname
        or not parsed.hostname.split(".")[-1][0:1].isalpha()
        or parsed.hostname.endswith((".local", ".localhost"))
        or not all(
            re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", part)
            for part in parsed.hostname.split(".")
        )
        or not re.fullmatch(r"/[A-Za-z0-9_./~-]+\.json", parsed.path)
        or any(part in ("", ".", "..") for part in parsed.path[1:].split("/"))
    ):
        raise invalid
    # A pasted GitHub file page is a common alternative to the Raw button.
    if parsed.hostname == "github.com":
        match = re.fullmatch(r"/([\w.-]+/[\w.-]+)/blob/(.+)", parsed.path)
        if not match:
            raise invalid
        return f"https://raw.githubusercontent.com/{match[1]}/{match[2]}"
    return "https://" + parsed.hostname + parsed.path


async def download(url=None):
    headers = {"Accept-Encoding": "identity"}
    extensions = {}
    if url is not None:
        dest = httpx.URL(studio_url(url))
        # Resolve once, require public unicast, and use that numeric address for
        # the connection. Keep the original hostname for TLS verification/SNI.
        records = await asyncio.get_running_loop().getaddrinfo(
            dest.host, 443, family=socket.AF_INET, type=socket.SOCK_STREAM
        )
        addresses = [ipaddress.IPv4Address(rec[4][0]) for rec in records]
        if not addresses or any(
            not ip.is_global or ip.is_multicast or ip.is_reserved for ip in addresses
        ):
            raise TemplateError("仅支持公网 HTTPS 地址，内网模板库请使用已配对主机")
        url = dest.copy_with(host=str(addresses[0]))
        headers["Host"] = dest.host
        extensions["sni_hostname"] = dest.host
    async with httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=8) as client:
        if url is None:
            # Reserve time for GitHub's other host inside the 18 s update deadline.
            # A redirect or malformed document still fails the check immediately.
            try:
                async with asyncio.timeout(6):
                    async with client.stream("GET", OFFICIAL_URL, headers=headers) as response:
                        return await document(response)
            except (TimeoutError, httpx.TransportError):
                pass
            except httpx.HTTPStatusError as exc:
                if not exc.response.is_server_error:
                    raise
            url = OFFICIAL_API_URL
            headers["Accept"] = "application/vnd.github.raw+json"
        async with client.stream("GET", url, headers=headers, extensions=extensions) as response:
            return await document(response)
