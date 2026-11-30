import csv
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock
from types import SimpleNamespace

from PIL import Image

from app import Api
from matchlog.display_values import display_match
from matchlog.hud_score import near_end
from matchlog.player_stats import player_hero_stats
from matchlog.recognition import Recognizer
from matchlog.storage import teammate_stats


class DisplayConsistencyTests(TestCase):
    def test_zero_team_kills_on_the_final_summary_can_confirm_zero_participation(self):
        players=[dict(name=name,kills=0,assists=0,knocks=0,damage=178)
                 for name in ('Alpha','Bravo','Charlie')]
        summary={'squad_kills':0,'placement':15,'players':players}
        match={'mode':'ranked','record_source':'settlement','summary':summary}

        def own_for(**overrides):
            return display_match({**match,**overrides},'Alpha')['summary']['players'][0]

        own=own_for()
        self.assertEqual((own['participation'],own['participation_source']),(0,'summary_zero_kills'))
        self.assertNotIn('participation',players[0])
        self.assertNotIn('participation',own_for(summary={**summary,'squad_kills':None}))
        self.assertNotIn('participation',own_for(summary={**summary,'squad_kills':1,
                         'players':[players[0],{**players[1],'kills':1},players[2]]}))
        self.assertNotIn('participation',own_for(summary={**summary,'players':players[:2]}))
        self.assertNotIn('participation',own_for(record_source='last_snapshot'))
        self.assertNotIn('participation',own_for(manual_fields={'players':{'alpha':['participation']}}))
        self.assertEqual(own_for(rank={'combat_counts':{'participation':2}})['participation'],2)

    def test_rank_participation_wins_over_the_hud_and_preserves_knocks(self):
        player={'name':'Alpha','knocks':7,'participation':1,'participation_source':'hud_snapshot'}
        base={'mode':'ranked','summary':{'players':[player]}}
        provisional=display_match(base,'Alpha',1)['summary']['players'][0]
        self.assertEqual((provisional['knocks'],provisional['participation']),(7,1))
        final=display_match({**base,'rank':{'combat_counts':{'participation':0}}},'Alpha',1)
        self.assertEqual(final['summary']['players'][0]['participation'],0)
        self.assertEqual(final['summary']['players'][0]['knocks'],7)
        base['summary']['players']=[{'name':'Alpha','knocks':7}]
        fallback=display_match(base,'Alpha',1)['summary']['players'][0]
        self.assertEqual(fallback['participation_source'],'hud_snapshot')
        self.assertEqual(fallback['participation'],1)

    def test_score_zero_missing_mode_and_participation_are_shared_with_export(self):
        config = {'self_name': 'Alpha', 'friends': ['Bravo']}
        players = [{'name': 'Alpha', 'kills': 0}, {'name': 'Bravo', 'damage': 0}]
        base = dict(time='2026-11-18T23:00:00+08:00', season='S31', split='1',
                    mode='ranked', summary={'players': players}, rank={'combat_counts': {'participation': 0}})
        hud = {'value': 13}
        matches = [dict(base, id='hud', hud_rp_evidence=hud),
                   dict(base, id='zero', rank={'delta': 0}, hud_rp_evidence=hud),
                   dict(base, id='cleared', rp_manual=True, hud_rp_evidence=hud),
                   dict(base, id='event', mode='event', rank={'delta': 78}, hud_rp_evidence=hud)]
        def project():
            return [display_match(m, 'Alpha') for m in matches]
        rows = project()
        self.assertEqual([m['display_rp'] for m in rows], [13, 0, None, None])
        self.assertEqual(rows[0]['summary']['players'][0]['participation'], 0)
        self.assertNotIn('participation', rows[0]['summary']['players'][1])
        self.assertNotIn('participation', players[0])
        self.assertNotIn('participation', display_match(dict(base, manual_fields={
            'players': {'alpha': ['participation']}}), 'Alpha')['summary']['players'][0])
        def totals():
            friend = teammate_stats(project(), config)[0]
            own = player_hero_stats(project(), config)[0]
            return friend['my_rp'], own['net_rp'], friend['rp_games'], own['rp_games']
        self.assertEqual(totals(), (13, 13, 2, 2))
        with TemporaryDirectory() as temp:
            api = Api(Path(temp), desktop=False)
            with closing(api._store.db):
                path = Path(temp) / 'scope.csv'
                api.state = lambda: {'matches': project()}
                api._window = Mock()
                api._window.create_file_dialog.return_value = str(path)
                self.assertEqual(api.export(['hud', 'event'])['count'], 2)
                with path.open(encoding='utf-8-sig', newline='') as f:
                    data = list(csv.DictReader(f))
                self.assertEqual([(p['本局RP'], p['参与'], p['RP 来源']) for p in data if p['昵称']=='Alpha'],
                                 [('', '', ''), ('13', '0', '最后快照')])
        matches[0]['mode'] = 'event'
        self.assertEqual(totals(), (0, 0, 1, 1))

    def test_only_near_end_own_score_can_substitute_for_settlement(self):
        match = {'settled_at': 1000, 'entry_cost_at_start': 38}
        self.assertFalse(near_end(match, 130, 15))
        self.assertFalse(near_end(match, 940, -38))
        self.assertTrue(near_end(match, 940, 0))
        self.assertTrue(near_end(match, 980, -38))
        self.assertFalse(near_end(match, 1010, 10))

    def test_squad_face_learning_requires_unique_own_slot_or_approved_alias(self):
        reader = Recognizer()
        reader._initialize = Mock()
        reader._heroes = Mock()
        reader._heroes.observe.return_value = {'hero': '探路者'}
        boxes = [[(0, slot*70+4)]*4 for slot in range(3)]
        for names, expected in [(['A','B','Owner'], True), (['A','B','Old'], True),
                                (['A','B','Stranger'], False), (['Owner','B','Old'], False),
                                (['Owner','B','Owner'], False), (['Old','B','Old'], False)]:
            reader._detect_text = Mock(return_value=SimpleNamespace(txts=names, boxes=boxes))
            rows = reader.read_squad(Image.new('RGB',(640,360)), 'Owner', approved_names={'old'})
            self.assertEqual([bool(row.get('hero_candidate')) for row in rows], [expected]*3, names)
