"""Captured account statistics retain their season and game-mode boundaries."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from matchlog.rank_badges import season_peak_entries
from matchlog.storage import Store


class ProfileSnapshotChoices(unittest.TestCase):
    def test_one_game_badge_defaults_to_first_split_and_second_needs_its_own_evidence(self):
        with patch('matchlog.rank_badges.profile_badge_rank',return_value='白银'):
            self.assertEqual(season_peak_entries(['badge'],{}),[
                {'badge_index':0,'rank':'白银','split':1},
            ])
            entries=season_peak_entries(['badge'],{'2':{'rank':'黄金 IV','rp':5820}})
        self.assertEqual([entry['split'] for entry in entries],[1,2])
        self.assertEqual(entries[1]['asset'],'gold-4')

    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = Store(Path(self.temp.name))
        self.addCleanup(self.store.db.close)
        self.store.configure({'self_name': 'ProfileFixture'})

    def save(self, mode, season, at, lifetime, seasonal):
        self.store.save_profile({
            'name': 'ProfileFixture', 'mode_label': mode, 'selected_season': season,
            'lifetime': lifetime, 'season': seasonal,
        }, self.store.root / f'profile-{at}.png', at)

    def test_modes_and_seasons_have_their_own_latest_values_and_cache_sources(self):
        self.save('大逃杀', 'S30', 100, {'wins': 20}, {'kills': 300})
        self.save('排位赛', 'S30', 200, {'wins': 10}, {'kills': 150})
        self.save('排位赛', 'S31', 300, {'wins': 15}, {'kills': 200})
        self.save('排位赛', 'S31', 400, {'wins': None}, {'kills': None, 'matches': 40})
        choices = self.store.profile_snapshot_choices()
        self.assertEqual(len(choices), 3)
        newest = choices[0]
        self.assertEqual((newest['profile_mode'], newest['selected_season']), ('ranked', 'S31'))
        self.assertEqual(newest['lifetime']['wins'], 15)
        self.assertEqual(newest['season']['kills'], 200)
        self.assertEqual(newest['season']['matches'], 40)
        self.assertEqual(newest['cached_fields']['season.kills'], 300)
        ranked_previous = next(row for row in choices if row['profile_mode'] == 'ranked'
                               and row['selected_season'] == 'S30')
        self.assertEqual(ranked_previous['season']['kills'], 150)
        self.assertEqual(self.store.latest_profile(), newest)
        self.store.configure({'self_name': 'AnotherProfile'})
        self.assertEqual(self.store.profile_snapshot_choices(), [])

    def test_unknown_modes_do_not_supply_fields_to_ranked_or_each_other(self):
        self.save('Unknown mode A', 'S31', 100, {'wins': 50}, {'kills': 900})
        self.save('Unknown mode B', 'S31', 200, {}, {})
        self.save('Unranked', 'S31', 300, {}, {'kills': 5})
        self.save('Ranked', 'S31', 400, {}, {'matches': 1})
        choices = self.store.profile_snapshot_choices()
        self.assertEqual(choices[0]['profile_mode'], 'ranked')
        self.assertNotIn('wins', choices[0]['lifetime'])
        self.assertNotIn('kills', choices[0]['season'])
        self.assertEqual(choices[1]['profile_mode'], 'overall')
        self.assertEqual(choices[2]['profile_mode'], 'unknown')
        self.assertEqual(choices[2]['season'], {})

    def test_peak_survives_demotion_and_uses_each_splits_own_rp(self):
        def read(rank,when):
            self.store.save_lobby_rank({'rank':rank,'progress':120,'capacity':750},
                                       'lobby.png',when)

        read('黄金 I',100)
        # The live sampler also stores past lobby reads, while this entry is the latest one.
        now=self.store.journal.scope()
        with self.store.db:
            self.store.db.execute('INSERT INTO lobby_history(scope,created,payload) VALUES(?,?,?)',
                                  (now,100,'{"rank":"黄金 I","progress":120,"capacity":750}'))
        read('黄金 III',200)
        self.store.configure({'split':'2'})
        read('黄金 II',300)
        self.store.calibrate_rp(16000)
        _,peaks=self.store.season_rank_overview(self.store.rank_progress(),[])
        self.assertEqual([peaks['S31'][split]['rank'] for split in ('1','2')],['黄金 I','黄金 II'])
        with patch('matchlog.rank_badges.profile_badge_rank',
                   side_effect=['黄金 III','白金 II',None]):
            rich=season_peak_entries(['badge-one','badge-two'],peaks['S31'])
            self.assertEqual((rich[0]['asset'],rich[0]['split']),('gold-1',1))
            self.assertEqual((rich[1]['badge_index'],rich[1]['split']),(1,2))
            self.assertEqual(season_peak_entries(['unreadable'],peaks['S31'])[0]['asset'],'gold-1')

    def test_latest_tooltip_crop_keeps_last_valid_same_season_badge(self):
        for at, season, badge in ((10,'S31','platinum'),(20,'S30','silver'),(30,'S31','tooltip')):
            self.store.save_profile({
                'name':'ProfileFixture','mode_label':'排位赛','selected_season':season,
                'peak_badges':[badge],'season':{'matches':at},
            },self.store.root/'profile.png',at)
        with patch('matchlog.rank_badges.profile_badge_rank',side_effect={'platinum':'白金 II',
                   'silver':'白银 I','tooltip':None}.get):
            recent=self.store.profile_snapshot_choices()[0]
        self.assertEqual((recent['season']['matches'],recent['peak_badges']),(30,['platinum']))
