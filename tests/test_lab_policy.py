import unittest
from tokenscope.lab.policy import allocate,inspect

class PolicyTests(unittest.TestCase):
    def test_monthly(self):
        a=allocate('30','GBP',{'a':2,'failed_task':1}); self.assertEqual(a['allocated_estimate'],{'a':'20','failed_task':'10'}); self.assertIsNone(a['actual_marginal']); self.assertEqual(allocate('30','GBP',{})['unallocated'],'30')
    def test_scope_warnings(self):
        row=dict(profile='p',task='t',tool='read',args_hmac='a',result_hmac='r',state_version='v',failed=True,tokens=8); rows=[row]*3+[dict(row,state_version='v2',tokens=None)]
        r=inspect(rows,{('task','t'):23,('global','*'):99}); self.assertEqual(len(r['loop_findings']),1); self.assertEqual([b['status'] for b in r['budgets']],['warning','partial']); self.assertTrue(all(not b['enforcement'] for b in r['budgets']))
    def test_no_mutable_reuse(self):
        rows=[dict(profile='p',task='t',tool='search',args_hmac='a',result_hmac='r',state_version=str(i),failed=True) for i in range(8)]; self.assertFalse(inspect(rows,{})['loop_findings'])
