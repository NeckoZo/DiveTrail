"""Values shared by match details, aggregate panels and CSV. Never mutate OCR evidence."""
from matchlog.completeness import summary_complete
from matchlog.recognition import nickname


def display_score(match):
    if match.get('mode') == 'ranked':
        rank = match.get('rank') or {}
        value = rank.get('delta')
        manual = match.get('rp_manual') or match.get('record_origin') == 'manual'
        if type(value) is int and -3000 <= value <= 3000:
            if manual:
                return value, '手动'
            if rank.get('delta_source') == 'anchors':
                return value, '校准'
            if not rank.get('tally_pending') or rank.get('delta_source') == 'breakdown':
                return value, '已记分'
        if not manual:
            value = (match.get('hud_rp_evidence') or {}).get('value')
            if type(value) is int and -3000 <= value <= 3000:
                return value, '最后快照'
    return None, ''


def display_rp(match):
    return display_score(match)[0]


def display_match(match, owner, hud_participation=None):
    score, source = display_score(match)
    row = {**match, 'display_rp': score, 'display_rp_source': source}
    summary = match.get('summary') or {}
    players = summary.get('players') or []
    stat = ((match.get('rank') or {}).get('combat_counts') or {}).get('participation')
    source='rank'
    if type(stat) is not int or not 0<=stat<=100:
        stat,source=hud_participation,'hud_snapshot'
    if (stat is None and match.get('mode')=='ranked' and match.get('record_source')=='settlement'
            and type(summary.get('squad_kills')) is int and summary['squad_kills']==0
            and summary_complete(summary,owner)
            and all(p['kills']==0 and p['assists']==0 for p in players)):
        stat,source=0,'summary_zero_kills'
    key = nickname(owner)
    locks = (match.get('manual_fields') or {}).get('players', {}).get(key, [])
    if (key and match.get('mode') == 'ranked' and type(stat) is int and 0 <= stat <= 100
            and 'participation' not in locks and sum(nickname(p.get('name') or '') == key for p in players) == 1):
        row['summary'] = {**summary, 'players': [
            {**p,'participation':stat,'participation_source':source}
            if nickname(p.get('name') or '')==key and (p.get('participation') is None
                or source=='rank' and p.get('participation_source')=='hud_snapshot') else p
            for p in players]}
    return row
