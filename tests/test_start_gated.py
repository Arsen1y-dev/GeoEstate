import sys, unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tooling'))
import start_gated as g

class GateTests(unittest.TestCase):
    def run_gate(self,props=None,busy=False,pressure=None):
        calls=[]
        if props is None: props={'ActiveState':'inactive','FragmentPath':g.FRAGMENT}
        p=pressure or (5000*1024,10,1,0,45)
        status=g.run(lambda:props,lambda:busy,lambda:p,lambda _:None,lambda:calls.append(1))
        return status,calls
    def test_idle(self): self.assertEqual(self.run_gate(),('start_requested_not_health_verified',[1]))
    def test_busy(self): self.assertEqual(self.run_gate(busy=True),('busy',[]))
    def test_transient(self): self.assertEqual(self.run_gate({'ActiveState':'inactive','FragmentPath':'/run/systemd/transient/x'}),('nonpermanent_or_missing',[]))
    def test_running(self): self.assertEqual(self.run_gate({'ActiveState':'active','FragmentPath':'/run/systemd/transient/x'}),('already_active_or_transition',[]))
    def test_cpu(self): self.assertEqual(self.run_gate(pressure=(5000*1024,15,1,0,45)),('resource_guard',[]))
    def test_io(self): self.assertEqual(self.run_gate(pressure=(5000*1024,0,2,0,45)),('resource_guard',[]))
    def test_mem(self): self.assertEqual(self.run_gate(pressure=(3999*1024,0,1,0,45)),('resource_guard',[]))
    def test_swap(self): self.assertFalse(g.safe((5000*1024,0,1,0,45),(5000*1024,0,1,0,46)))
    def test_state_change(self):
        props=iter([{'ActiveState':'inactive','FragmentPath':g.FRAGMENT},{'ActiveState':'active','FragmentPath':g.FRAGMENT}]); calls=[]
        self.assertEqual(g.run(lambda:next(props),lambda:False,lambda:(5000*1024,0,1,0,45),lambda _:None,lambda:calls.append(1)),'state_changed'); self.assertEqual(calls,[])

if __name__=='__main__': unittest.main()
