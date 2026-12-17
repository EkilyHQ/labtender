import json
import unittest
from types import SimpleNamespace

from print_history import History


class Axis(unittest.TestCase):
    def test_verified_selection(self):
        h = History(":memory:")
        db = h.connection()
        self.addCleanup(db.close)
        db.execute("""INSERT INTO prints(id,device,printer,task,state,first,seen)
            VALUES(1,'a','A1','job','RUNNING',42,55)""")
        sel = dict(sha="a"*64, plate=1, items=[dict(filament=1,slot=254,tag="private")])
        db.execute("INSERT INTO run_supply(print_id,session,partial,selection) VALUES(1,'s',0,?)",
                   (json.dumps(sel),))
        info = dict(size=0,sha256=sel["sha"],plate=1,filaments=[dict(id=1,color="#FFCC66")])
        obj = SimpleNamespace(info=info)
        result = h.job_timeline("a","job",obj)
        self.assertEqual(result["start"],42)
        self.assertEqual(result["preview"], info)
        self.assertNotIn("private",str(result))
        self.assertEqual(result["filaments"][0]["slot"],254)
        info["plate"]=2
        self.assertIsNone(h.job_timeline("a","job",obj)["filaments"][0]["slot"])
