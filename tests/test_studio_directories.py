import unittest
import file_folders as ff
from studio_folders import exchange
from print_history import History
from test_feed_tracker import ft, sr, A, B, BLUE, RED, supply_records


class Directories(unittest.TestCase):
    def setUp(self):
        self.a, self.b = History(":memory:"), History(":memory:")
        for host in (self.a,self.b):
            self.addCleanup(host.connection().close)

    def edit(self, h, action, **kw):
        return ff.change(h, dict(revision=ff.read(h)["revision"],action=action,**kw))

    def sync(self):
        exchange(self.a, exchange(self.b))
        exchange(self.b, exchange(self.a))

    def test_offline_and_concurrent(self):
        a,b=self.a,self.b
        sha="a"*64
        for h,n in [(a,"one"),(b,"two")]:
            self.edit(h,"create",name=n,parent=0)
        self.edit(a,"create",name="empty",parent=1)
        self.edit(a,"move",files=[sha],parent=1)
        self.sync()
        self.assertEqual(len(ff.read(b)["folders"]),3)
        num=ff.read(b)["placements"][sha]
        self.assertNotEqual(num,1)
        self.edit(b,"edit",id=num,name="changed",parent=1)
        self.edit(a,"rename",sha=sha,name="new.step")
        self.sync()
        self.assertEqual(ff.read(a)["folders"][0]["name"],"changed")
        self.assertEqual(ff.read(b)["names"][sha],"new.step")
        self.edit(a,"move",files=[sha],parent=0)
        for h,name in [(a,"left"),(b,"right")]:
            self.edit(h,"rename",sha=sha,name=name)
        self.sync()
        self.assertEqual(ff.read(a)["names"],ff.read(b)["names"])
        self.assertFalse(ff.read(b)["placements"])
        stable=ff.read(a)
        self.sync()
        self.assertEqual(stable,ff.read(a))

    def test_empty_and_trash(self):
        a,b=self.a,self.b
        self.edit(a,"create",name="nested",parent=0)
        self.sync()
        self.edit(a,"trash",files=[],folders=[1])
        self.edit(b,"edit",id=1,name="elsewhere",parent=0)
        self.sync()
        self.assertIn(1,ff.read(a)["hidden"])
        self.assertNotIn("hidden",ff.read(b))
        with self.assertRaises(ValueError):
            exchange(a,{"bad":[]})


class Prices(unittest.TestCase):
    def test_incomplete(self):
        m=sr.Material(filament=1,nozzle=1,grams=1.89,kind="PLA",rgb="FF9016")
        one=BLUE.model_copy(update=dict(rgb=m.rgb))
        def estimate(rows, prices={B:56.33}, materials=[m]):
            parts=ft.cost_portions(materials,ft.Track(partial=True,observed=rows))
            return supply_records.estimate(dict(finished=True,planned=materials,tracked=True,parts=[
                dict(filament=p.filament,inferred=True,cost=p.grams*prices[p.feed.tag]/1000 if p.feed.tag in prices else None) for p in parts]),prices)
        self.assertEqual(round(estimate([one,one])["amount"],2),.11)
        self.assertTrue(estimate([one])["inferred"])
        self.assertIsNone(estimate([one],{}))
        for diff in (dict(tag=A),dict(nozzle=2),dict(rgb="000000"),dict(tag=""),dict(filament=2)):
            self.assertIsNone(estimate([one,one.model_copy(update=diff)]))
        two=m.model_copy(update=dict(filament=2,rgb="000000"))
        self.assertIsNone(estimate([one],materials=[m,two]))
        self.assertTrue(estimate([one.model_copy(update=dict(filament=1))],materials=[m,two])["partial"])
