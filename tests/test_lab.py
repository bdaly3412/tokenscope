import secrets, sqlite3, tempfile, unittest
from pathlib import Path
from tokenscope.lab.artifacts import Artifacts
from tokenscope.lab.analysis import Part,analyse,route

class Lab(unittest.TestCase):
    def setUp(self):
        d=tempfile.TemporaryDirectory(); self.addCleanup(d.cleanup); self.p=Path(d.name)/'db'; self.k=secrets.token_bytes(32); self.s=Artifacts(self.p,('project','profile','task'),self.k)
    def test_scope(self):
        i=self.s.put(b'text',approved=True)['artifact']; other=Artifacts(self.p,('project','other','task'),self.k)
        with self.assertRaises(KeyError):other.get(i)
        self.assertNotEqual(i,other.put(b'text',approved=True)['artifact'])
    def test_integrity_and_paths(self):
        i=self.s.put(b'good',approved=True)['artifact']
        from contextlib import closing
        with closing(sqlite3.connect(self.p)) as c, c:c.execute('update blobs set body=?',(b'bad',))
        with self.assertRaises(ValueError):self.s.get(i)
        with self.assertRaises(KeyError):self.s.get('../private')
    def test_preserve(self):
        raw=b'hi\r\nsrc/a.py:7 ERROR 108\r\nend'; record=self.s.put(raw,approved=True); i=record['artifact']; self.assertEqual(self.s.get(i),raw); self.assertIn((2,'src/a.py:7 ERROR 108'),record['excerpt']); self.assertEqual(self.s.search(i,'108'),[(2,'src/a.py:7 ERROR 108')]); self.assertEqual(self.s.lines(i,2,2),['src/a.py:7 ERROR 108'])
    def test_structured(self):
        j=self.s.put(b'{"items":[7]}',kind='json',approved=True); self.assertTrue(j['abstain']); self.assertEqual(self.s.json_path(j['artifact'],['items',0]),7); c=self.s.put(b'id,name\n1,"foo, bar"',kind='csv',approved=True); self.assertEqual(self.s.fields(c['artifact'],['name']),[{'name':'foo, bar'}])
    def test_deny(self):
        with self.assertRaises(PermissionError):self.s.put(b'raw')
        with self.assertRaises(PermissionError):self.s.put(b'raw',kind='approval',approved=True)
    def test_debt(self):
        a,b=Part('aaa','CCE',8),Part('bbb','memory',7); r=analyse([[a,b],[a,a]], [2,4],5); x=r['components'][0]; self.assertEqual((x['initial_estimate'],x['repeated_estimate'],x['net_token_equivalent']),(8,16,43)); self.assertEqual(r['prefix_changes'][0]['first_changed_index'],1); self.assertIsNone(r['measured_savings'])
    def test_route(self):
        row=dict(name='a',capabilities=['json'],budget_ok=True,trials=24,successes=20,tokens_all_attempts=420)
        self.assertEqual('a',route([row],allowed=['a'],required=['json'])['route']); self.assertEqual('user',route([],allowed=[],required=[],manual='user')['route']); self.assertIsNone(route([row],allowed=[],required=[])['route']); self.assertIsNone(route([dict(row,budget_ok=None)],allowed=['a'],required=[])['route'])
