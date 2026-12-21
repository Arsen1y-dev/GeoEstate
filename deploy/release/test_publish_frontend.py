import json,tempfile,unittest
from pathlib import Path
from publish_frontend import sha,prepare,publish,restore
class Release(unittest.TestCase):
 def test_publish_rollback_preserves_runtime_asset(self):
  with tempfile.TemporaryDirectory() as d:
   root=Path(d)/'web';dist=Path(d)/'dist';release=Path(d)/'release'
   for p in (root,dist,release):p.mkdir()
   (root/'index.html').write_text('old');(root/'engels-atlas.json').write_text('live');(dist/'index.html').write_text('new');(dist/'engels-atlas.json').write_text('stale');(dist/'new.js').write_text('asset')
   (release/'SHA256SUMS.json').write_text(json.dumps(prepare(dist)))
   expected=sha(root/'index.html');s=publish(root,dist,release,expected)
   self.assertEqual((root/'index.html').read_text(),'new');self.assertEqual((root/'engels-atlas.json').read_text(),'live')
   restore(root,release,s,require_new=True);self.assertEqual((root/'index.html').read_text(),'old');self.assertTrue((root/'new.js').exists())
 def test_refuses_stale_and_modified_artifact(self):
  with tempfile.TemporaryDirectory() as d:
   root=Path(d)/'web';dist=Path(d)/'dist';release=Path(d)/'release'
   for p in (root,dist,release):p.mkdir()
   (root/'index.html').write_text('old');(dist/'index.html').write_text('new');(release/'SHA256SUMS.json').write_text(json.dumps(prepare(dist)))
   with self.assertRaises(ValueError):publish(root,dist,release,'bad')
   (dist/'index.html').write_text('changed')
   with self.assertRaises(ValueError):publish(root,dist,release,sha(root/'index.html'))
   self.assertEqual((root/'index.html').read_text(),'old')
if __name__=='__main__':unittest.main()
