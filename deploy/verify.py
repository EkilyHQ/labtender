"""Read-only local readiness check using the dashboard's own Python environment."""
import argparse
import asyncio

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client


async def verify(url, version):
    async with httpx.AsyncClient(trust_env=False, timeout=5) as http:
        health = (await http.get(url + "/healthz")).raise_for_status().json()
        if health.get("status") != "ok" or health.get("version") != version:
            raise ValueError("Unexpected dashboard version")
        page = (await http.get(url + "/")).raise_for_status()
        if "/assets/" not in page.text:
            raise ValueError("Dashboard UI unavailable")
        if url == "http://127.0.0.1:8080":
            status = (await http.get("http://127.0.0.1:8081/manage/software")).raise_for_status().json()
            if status.get("current") != version or status.get("supported") is not True:
                raise ValueError("Update service unavailable")
        async with (
            streamable_http_client(url + "/mcp", http_client=http) as (read, write, _),
            ClientSession(read, write) as session,
        ):
            hello = await session.initialize()
            tools = {t.name for t in (await session.list_tools()).tools}
            if (hello.serverInfo.name != "labtender-mcp" or "list_devices" not in tools
                    or tools.intersection({"prepare_job", "enqueue_job", "start_job", "move_queue_item",
                                           "remove_queue_item", "replace_queue_item", "reorder_queue"})):
                raise ValueError("Unexpected MCP endpoint or permissions")
            result = await session.call_tool("list_devices", {})
            data = result.structuredContent
            if result.isError or data["mode"] != "read" or data["demo"] is not False:
                raise ValueError("Expected live dashboard in read mode")
            count = len(data["devices"])
    # Closing the MCP session and the HTTP client are part of the probe.
    return count


def timeout_only(error):
    # An AnyIO task group can wrap a transport timeout. Never turn a
    # concurrent protocol or permissions failure into a retryable result.
    if isinstance(error, BaseExceptionGroup):
        return all(timeout_only(item) for item in error.exceptions)
    return isinstance(error, (TimeoutError, httpx.TimeoutException))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("version")
    args = parser.parse_args()
    try:
        count = asyncio.run(asyncio.wait_for(verify("http://127.0.0.1:8080", args.version), 15))
    except Exception as exc:
        if timeout_only(exc):
            parser.exit(75, "Local dashboard or read-only MCP check timed out\n")
        parser.exit(1, "Local dashboard or read-only MCP check failed\n")
    print(f"Labtender {args.version}, MCP read OK, devices={count}")


if __name__ == "__main__":
    main()
