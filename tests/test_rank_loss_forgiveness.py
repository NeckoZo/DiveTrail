import unittest

from matchlog.recognition import parse_rank


def ranked_tokens(delta, *, refund=None, bonus=0, placement=0, bonus_header=True):
    def token(text, x, y):
        return {'text': text, 'x': x, 'y': y, 'right': x + .08, 'bottom': y + .018, 'score': .99}

    result = [
        token('赢得的排位点数', .44, .22), token(delta, .44, .194),
        token('战斗 RP 总计', .03, .58), token('0 RP', .27, .58),
        token('奖励', .36, .54),
        token('挑战者', .36, .62), token(f'{bonus} RP', .60, .62),
        token('前5名连胜', .36, .65), token('0 RP', .60, .65),
        token('定级 RP 总计', .69, .58), token(f'{placement - 48} RP', .92, .58),
        token('定级', .69, .62), token('第18', .87, .62), token(f'{placement} RP', .93, .62),
        token('*参赛花费', .69, .65), token('-48 RP', .92, .65),
        token('*晋级/降级加成和战败豁免不包括在天梯计分中', .36, .74),
    ]
    if bonus_header:
        result.extend([token('奖励 RP 总计', .36, .58), token(f'{bonus+(refund or 0)} RP', .60, .58)])
    if refund is not None:
        result.extend([token('*战败豁免', .36, .69), token(f'{refund} RP', .60, .69)])
    return result


class LossForgivenessTests(unittest.TestCase):
    def test_final_zero_uses_refund_exactly_once(self):
        for header in (True, False):
            with self.subTest(header=header):
                match = parse_rank(ranked_tokens('+0', refund=48, bonus_header=header))
                self.assertEqual(match['delta'], 0)
                self.assertEqual(match['breakdown']['entry_cost'], 48)
                self.assertEqual(match['breakdown']['loss_forgiveness_rp'], 48)
                self.assertEqual(match['breakdown']['bonus_rp'], 48)
                self.assertFalse(match['tally_pending'])

    def test_footnote_alone_does_not_change_gain_or_loss(self):
        for delta, bonus, placement in (('-48', 0, 0), ('+12', 12, 48)):
            with self.subTest(delta=delta):
                match = parse_rank(ranked_tokens(delta, bonus=bonus, placement=placement))
                self.assertEqual(match['delta'], int(delta))
                self.assertNotIn('loss_forgiveness_rp', match['breakdown'])
                self.assertFalse(match['tally_pending'])
