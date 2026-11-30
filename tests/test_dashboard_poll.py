"""Check that the lightweight poll does not hide real record or clock changes."""

from contextlib import closing
import tempfile
import unittest
from unittest.mock import patch

from support import Api


class DashboardPoll(unittest.TestCase):
    def test_live_capture_status_does_not_rebuild_unchanged_records(self):
        with tempfile.TemporaryDirectory() as root:
            api = Api(root, desktop=False)
            with closing(api._store.db), patch("app.time.time", return_value=120):
                first = api.poll_state()
                self.assertIn("state", first)
                api._runtime["hotkey_error"] = "F8 暂不可用"
                with patch.object(api, "_state_snapshot", side_effect=AssertionError("unexpected full snapshot")):
                    second = api.poll_state(first["revision"])
                self.assertEqual(second["live"]["runtime"]["hotkey_error"], "F8 暂不可用")
                self.assertNotIn("state", second)

    def test_record_change_and_rolling_clock_both_get_full_snapshots(self):
        with tempfile.TemporaryDirectory() as root:
            api = Api(root, desktop=False)
            with closing(api._store.db), patch("app.time.time", return_value=120) as clock:
                first = api.poll_state()
                api._store.create_manual({
                    "time": "2026-11-05T23:00:00+08:00", "mode": "ranked", "placement": 7,
                    "players": [{"name": "PlayerOne"}],
                })
                second = api.poll_state(first["revision"])
                self.assertEqual(len(second["state"]["matches"]), 1)
                clock.return_value = 135
                third = api.poll_state(second["revision"])
                self.assertEqual(len(third["state"]["matches"]), 1)
                self.assertNotEqual(third["revision"], second["revision"])

    def test_late_hud_score_refreshes_all_panels_and_settlement_replaces_it(self):
        with tempfile.TemporaryDirectory() as root:
            api = Api(root, desktop=False)
            store = api._store
            summary = {
                'kind':'summary', 'placement':7, 'squad_kills':2,
                'players':[dict(name=name, kills=kills, assists=1, knocks=1, damage=310)
                           for name,kills in (('PlayerOne',1),('队友甲',1),('PracticePartner',0))],
            }
            with closing(store.db), patch("app.time.time", return_value=240):
                store.save_lobby_rank({'total_rp':8366}, 'lobby.png', timestamp=100)
                round_id = store.journal.note_screen('hud', 175)
                ident = store.ingest({**summary, 'mode':'ranked'}, 'summary.png', digest='summary',
                                     timestamp=220, round_id=round_id)
                previous = api.poll_state()
                self.assertIsNone(previous['state']['matches'][0]['display_rp'])
                store.save_hud_backup({'round_id':round_id, 'identity':'self', 'live_rp':71},
                                      'hud.png', timestamp=211)
                with_hud = api.poll_state(previous['revision'])
                state = with_hud['state']
                self.assertEqual(state['matches'][0]['display_rp'], 71)
                self.assertEqual(next(t for t in state['teammates'] if t['name']=='队友甲')['my_rp'], 71)
                self.assertEqual(state['rank_progress']['total_rp'], 8437)
                self.assertTrue(state['rank_progress']['current']['used_hud'])
                point = next(p for p in state['climb_points'] if p.get('match_id')==ident)
                self.assertEqual((point['delta'], point['value'], point['uncertain']), (71, 8437, True))

                store.ingest({'kind':'rank', 'delta':112, 'total_rp':8478}, 'rank.png',
                             digest='rank', timestamp=221, round_id=round_id)
                verified = api.poll_state(with_hud['revision'])['state']
                self.assertEqual(verified['matches'][0]['display_rp'], 112)
                self.assertEqual(verified['rank_progress']['total_rp'], 8478)
                self.assertFalse(verified['rank_progress']['current']['used_hud'])
                points = [p for p in verified['climb_points'] if p.get('match_id')==ident]
                self.assertEqual([(p['delta'], p['value']) for p in points], [(112, 8478)])
