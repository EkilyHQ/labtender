import unittest
from unittest.mock import AsyncMock, patch
from labtender_mcp.bridge import Bridge
from labtender_mcp.client import JobError, Endpoint


class Routes(unittest.IsolatedAsyncioTestCase):
    def test_reject_remote_before_any_probe(self):
        with patch("http.client.HTTPConnection") as client:
            for url in ("http://lab.local:8080", "http://100.70.1.1:8080", "http://10.0.0.3"):
                with self.assertRaises(JobError):
                    Endpoint(url)
            client.assert_not_called()

    async def test_uncertain_start_only_reads_back_same_device(self):
        local = Endpoint("http://127.0.0.1:8080")
        device = "@"+"b"*32+":test"
        plan = "x"*24
        local.catalog = {name:dict(annotations=dict(readOnlyHint=name=="get_job_status"))
                         for name in ("prepare_job","start_job","get_job_status","list_files")}
        local.sid = "original"
        local.discover = AsyncMock()
        local.rpc = AsyncMock(side_effect=[
            {"structuredContent":{"plan_id":plan}},
            {"structuredContent":{"status":"uncertain"}},
            {"structuredContent":{"id":device,"state":"IDLE"}}
        ])
        with patch("labtender_mcp.bridge.current",return_value=(local,"print",[])):
            b=Bridge(plugin=True)
            await b.call("prepare_job",dict(device=device,entry=1),None)
            reply=await b.call("start_job",dict(plan_id=plan),None)
            self.assertEqual(reply["structuredContent"]["status"],"uncertain")
            self.assertIn("IDLE",reply["content"][0]["text"])
            self.assertEqual([c.args[1]["name"] for c in local.rpc.await_args_list],
                             ["prepare_job","start_job","get_job_status"])
