"""Expose the last plausible, same-round personal HUD score as evidence."""

import json

from matchlog.recognition import nickname
from matchlog.rp_progress import stamp


def plausible_hud_rp(value, entry_cost):
    floor = -entry_cost if type(entry_cost) is int and 0 <= entry_cost <= 120 else -120
    return type(value) is int and floor <= value <= 3000


def near_end(match, captured, value):
    # The same-round opening HUD often shows only the entry fee. It is a valid
    # observation, but not a substitute for a missing score at settlement.
    end = stamp(match.get('round_end_at'), stamp(match.get('settled_at'), None))
    if end is None:
        return True
    at = stamp(captured, None)
    cost = match.get('entry_cost_at_start')
    max_age = 45 if type(cost) is int and cost > 0 and value == -cost else 90
    return at is not None and -3 <= end - at <= max_age


def hud_match_evidence(store, matches, config):
    owner = nickname(config['self_name'])
    if not owner:
        return {},{}
    targets = {match['id']: match for match in matches if match.get('mode') == 'ranked'}
    if not targets:
        return {},{}
    scope = json.dumps([config['season'], config['split'], owner], ensure_ascii=False)
    with store.lock:
        rows = store.db.execute("""
            SELECT h.created,h.payload,r.match_id,r.game_key
            FROM hud_backups h JOIN capture_rounds r ON r.id=json_extract(h.payload,'$.round_id')
            WHERE h.season=? AND h.split=? AND r.scope=? AND r.discarded=0
              AND json_extract(h.payload,'$.identity')='self' AND r.match_id IS NOT NULL
              AND (json_type(h.payload,'$.live_rp')='integer' OR json_type(h.payload,'$.participation')='integer')
            ORDER BY h.created DESC
        """, (config['season'], config['split'], scope)).fetchall()
    evidence = {}
    participation = {}
    for captured, raw, ident, key in rows:
        if ident not in targets or (ident in evidence and ident in participation):
            continue
        match = targets[ident]
        hud = json.loads(raw)
        value = hud.get('live_rp')
        if hud.get('account') not in (None, owner):
            continue
        if key and hud.get('game_key') not in (None, key):
            continue
        if ident not in evidence and plausible_hud_rp(value,match.get('entry_cost_at_start')) and near_end(match,captured,value):
            evidence[ident] = {'value': value, 'at': captured}
        part=hud.get('participation')
        end=stamp(match.get('round_end_at') or match.get('settled_at') or match.get('snapshot_at'),None)
        if ident not in participation and type(part) is int and 0<=part<=100 and end is not None and -3<=end-captured<=45:
            own=next((p for p in (match.get('summary') or {}).get('players',[]) if nickname(p.get('name',''))==owner),{})
            if all(own.get(k) is None or hud.get(k) in (None,own[k]) for k in ('kills','assists')):
                participation[ident]=part
    for ident, match in targets.items():
        value = match.get('snapshot_live_rp')
        if (ident not in evidence and match.get('snapshot_rp_verified')
                and plausible_hud_rp(value, match.get('entry_cost_at_start'))
                and near_end(match, match.get('snapshot_rp_at') or match.get('snapshot_at'), value)):
            evidence[ident] = {'value':value, 'at':match.get('snapshot_rp_at') or match.get('snapshot_at')}
    return evidence,participation


def hud_score_evidence(store, matches, config):
    return hud_match_evidence(store,matches,config)[0]
