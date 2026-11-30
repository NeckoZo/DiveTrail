import base64
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from PIL import Image

from matchlog.completeness import record_status
from matchlog.feedback_images import validated_images
from matchlog.recognition import parse_squads
from matchlog.storage import Store
from tools.extract_feedback_images import extract


class FeedbackAndSnapshotTests(unittest.TestCase):
    def test_zero_score_and_zero_kills_belong_to_the_owner(self):
        row = {'mode': 'ranked', 'account': 'owner', 'record_source': 'last_snapshot',
               'hud_rp_evidence': {'value': 0}, 'summary': {'players': [{'name': 'Other', 'kills': 2}]}}
        self.assertEqual(record_status(row, 'Owner')['code'], 'snapshot')
        row['summary']['players'].append({'name': 'Owner', 'kills': 0})
        self.assertEqual(record_status(row, 'Owner')['code'], 'recorded')
        row.pop('hud_rp_evidence')
        self.assertEqual(record_status(row, 'Owner')['code'], 'snapshot')
        self.assertEqual(parse_squads('6 剩余小队数量 17'), 6)
        self.assertIsNone(parse_squads('17 玩家 44 RP'))
        self.assertIsNone(parse_squads('26 剩余小队'))

    def test_recovery_needs_two_distinct_rank_images(self):
        base = dict(kind='rank', delta=112, progress=320, capacity=750, rank='黄金 II', tally_reason='partial')
        with TemporaryDirectory() as temp:
            s = Store(Path(temp))
            try:
                s.configure({'self_name': 'Owner'})
                r = s.journal.note_screen('settlement',100)
                ids = [s.journal.enqueue(Image.new('RGB',(32,24),color),'settlement',r,True,timestamp=t)
                       for t,color in ((100,'blue'),(103,'green'))]
                s.journal.observe(ids[0],base,'partial')
                self.assertFalse(s.journal.corroborated_rank(ids[0],base))
                self.assertTrue(s.journal.corroborated_rank(ids[1],base))
                self.assertFalse(s.journal.corroborated_rank(ids[1],{**base,'delta':72}))
                self.assertFalse(s.journal.corroborated_rank(ids[1],{**base,'tally_reason':'animation'}))
            finally:
                s.db.close()

    def test_feedback_jpeg_round_trip_and_bad_input(self):
        with self.assertRaises(ValueError):
            validated_images(['not a jpeg'])
        b = BytesIO()
        Image.new('RGB',(80,40),'navy').save(b,'JPEG',comment=b'local note')
        pictures = validated_images([base64.b64encode(b.getvalue()).decode()])
        self.assertNotIn(b'local note', base64.b64decode(pictures[0]))
        with TemporaryDirectory() as temp:
            root = Path(temp)
            receipt = '1234567890abcdef'
            src = root/'feedback.jsonl'
            src.write_text(json.dumps(dict(receipt=receipt,pictures=pictures)),encoding='utf8')
            self.assertEqual(extract(src,root/'images'),1)
            with Image.open(root/'images'/f'{receipt}-1.jpg') as pic:
                self.assertEqual(pic.size,(80,40))
