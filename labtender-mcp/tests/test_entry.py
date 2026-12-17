import unittest
from unittest.mock import AsyncMock, patch
from labtender_mcp.bridge import Bridge
from labtender_mcp.client import JobError, prefer_local, Endpoint, LOCAL


class Routes(unittest.IsolatedAsyncioTestCase):
    def test_legacy_and_proof(self):
        pi = "http://lab.local:8080"
        for replies, expected in [
            ([{}],False),
            ([dict(node="a"*32),{}],False),
            ([dict(node="a"*32),dict(node="b"*32,tag="f"*64),{}],False),
            ([dict(node="a"*32),dict(node="b"*32,tag="f"*64),dict(verified="b"*32)],True)
        ]:
            with patch("labtender_mcp.client.route_probe",side_effect=replies):
                self.assertEqual(prefer_local(pi),expected)

    async def test_switch_recover_and_lost_write(self):
        pi, local = Endpoint("http://lab.local:8080"), Endpoint(LOCAL)
        for endpoint in [pi,local]:
            endpoint.catalog = {name:dict(annotations=dict(readOnlyHint=name!="remove_queue_item"))
                                for name in ("list_devices","list_files","get_job_status","remove_queue_item")}
            endpoint.rpc = AsyncMock(return_value=endpoint.url)
            endpoint.connect = AsyncMock()
            endpoint.close = AsyncMock()
        settings = pi,"queue",[]
        with patch("labtender_mcp.bridge.current",return_value=settings) as config, \
             patch("labtender_mcp.bridge.Endpoint",return_value=local), \
             patch("labtender_mcp.bridge.prefer_local",return_value=True) as prefer:
            b=Bridge(plugin=True)
            self.assertEqual(await b.call("list_devices",{},None),LOCAL)
            prefer.return_value=False
            self.assertEqual(await b.call("list_devices",{},None),pi.url)
            prefer.return_value=True
            self.assertEqual(await b.call("list_devices",{},None),LOCAL)
            local.rpc.side_effect=JobError("中断")
            prefer.side_effect=[True,False]
            pi.rpc.return_value = dict(structuredContent={"id":"@"+"b"*32+":test","printQueue":{"revision":2,"items":[]}})
            with self.assertRaisesRegex(JobError,"勿自动重试"):
                await b.call("remove_queue_item",dict(device="@"+"b"*32+":test",revision=1,entry=1),None)
            self.assertEqual(pi.rpc.await_count,2)
            self.assertEqual(pi.rpc.await_args.args[1]["name"],"get_job_status")
            prefer.side_effect=None
            self.assertEqual(local.rpc.await_count,3)
            config.return_value=pi,"read",[]
            prefer.return_value=False
            pi.catalog={}
            with self.assertRaises(JobError):
                await b.call("remove_queue_item",{},None)
            self.assertEqual(pi.rpc.await_count,2)

    async def test_plan_stays_on_pi_after_local_recovery_and_uncertain_start(self):
        pi, local = Endpoint("http://lab.local:8080"), Endpoint(LOCAL)
        device = "@"+"b"*32+":test"
        plan = "x"*24
        for endpoint in [pi,local]:
            endpoint.catalog = {name:dict(annotations=dict(readOnlyHint=name=="get_job_status"))
                                for name in ("prepare_job","start_job","get_job_status","list_files")}
            endpoint.rpc = AsyncMock()
            endpoint.discover = AsyncMock()
            endpoint.connect = AsyncMock()
        pi.sid = "original"
        pi.rpc.side_effect = [{"structuredContent":{"plan_id":plan}},{"structuredContent":{"status":"uncertain"}}]
        local.rpc.return_value = {"structuredContent":{"id":device,"state":"IDLE"}}
        with patch("labtender_mcp.bridge.current",return_value=(pi,"print",[])), \
             patch("labtender_mcp.bridge.Endpoint",return_value=local), \
             patch("labtender_mcp.bridge.prefer_local",side_effect=[False,True,True]):
            b=Bridge(plugin=True)
            await b.call("prepare_job",dict(device=device,entry=1),None)
            reply=await b.call("start_job",dict(plan_id=plan),None)
            self.assertEqual(reply["structuredContent"]["status"],"uncertain")
            self.assertIn("IDLE",reply["content"][0]["text"])
            self.assertEqual([c.args[1]["name"] for c in pi.rpc.await_args_list],["prepare_job","start_job"])
            local.rpc.assert_awaited_once()
            self.assertEqual(local.rpc.await_args.args[1]["name"],"get_job_status")
