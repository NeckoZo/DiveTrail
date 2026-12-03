"""Validate rank divisions against visible Roman-numeral badges."""

from functools import lru_cache
from pathlib import Path


TIERS = {'新秀': 'rookie', '青铜': 'bronze', '白银': 'silver', '黄金': 'gold',
         '白金': 'platinum', '钻石': 'diamond'}
ROMAN = {1: 'I', 2: 'II', 3: 'III', 4: 'IV'}
ASSETS = Path(__file__).resolve().parents[1] / 'ui' / 'assets' / 'ranks'


@lru_cache(maxsize=512)
def _template(tier, division, width):
    import numpy as np
    from PIL import Image

    with Image.open(ASSETS / f'{tier}-{division}.png') as source:
        icon = source.convert('RGBA')
    icon = icon.crop(icon.getchannel('A').getbbox())
    height = round(width * icon.height / icon.width)
    pixels = np.asarray(icon.resize((width, height), Image.Resampling.LANCZOS))
    mask = (pixels[..., 3] >= 220).astype(np.float32)
    # Adjacent divisions share the shield, but their Roman numerals differ.
    mask[:round(height * .76)] *= .25
    return np.ascontiguousarray(pixels[..., :3]), mask


def _division(image, bounds, tier, *, reference_width=None):
    import cv2
    import numpy as np

    box = tuple(round(value * image.size[i % 2]) for i, value in enumerate(bounds))
    if box[0] < 0 or box[1] < 0 or box[2] > image.width or box[3] > image.height:
        return None
    crop = np.asarray(image.crop(box).convert('RGB'))
    search = cv2.resize(crop, None, fx=.5, fy=.5, interpolation=cv2.INTER_AREA)
    widths = sorted({round(scale * (reference_width or image.width) * .5) for scale in np.linspace(.036, .066, 18)})
    results = []
    for division in ROMAN:
        scores = []
        for width in widths:
            template, mask = _template(tier, division, width)
            if template.shape[0] > search.shape[0] or template.shape[1] > search.shape[1]:
                continue
            comparison = cv2.matchTemplate(search, template, cv2.TM_SQDIFF_NORMED, mask=mask)
            finite = comparison[np.isfinite(comparison)]
            if finite.size:
                scores.append(float(finite.min()))
        if scores:
            results.append((min(scores), division))
    results.sort()
    if len(results) >= 2 and results[0][0] <= .35 and results[1][0] - results[0][0] >= .10:
        return results[0][1]
    return None


def confirm(image, label, rank):
    """Resolve a doubtful numeral only when two adjacent badge templates agree."""
    from matchlog.rp_progress import rank_total

    if rank.get('rank_anchor_status') != 'ambiguous' or image.width < 800 or not label:
        return rank
    prefix = (rank.get('rank') or '').split(' ', 1)[0]
    if prefix not in TIERS or not (rank.get('next_rank') or '').startswith(prefix):
        return rank
    x, y, right, bottom = (label[field] for field in ('x', 'y', 'right', 'bottom'))
    try:
        before = _division(image, (x - .107, y - .085, x - .006, bottom + .076), TIERS[prefix])
        after = _division(image, (right + .002, y - .065, right + .135, bottom + .09), TIERS[prefix])
        if before is None or after != before - 1:
            def visual_division(bounds):
                box=tuple(round(value*image.size[i%2]) for i,value in enumerate(bounds))
                crop=image.crop(box)
                crop.thumbnail((95,95))
                photographed=_rank_from_features(_badge_features(crop),_profile_badge_templates())
                return next((n for n,roman in ROMAN.items() if photographed==f'{prefix} {roman}'),None)
            before=visual_division((x-.073,y-.023,x-.004,bottom+.061))
            after=visual_division((right+.054,y+.004,right+.106,bottom+.057))
    except OSError:
        return rank
    if before is None or after != before - 1:
        return rank
    candidate = {**rank, 'rank': f'{prefix} {ROMAN[before]}', 'next_rank': f'{prefix} {ROMAN[after]}',
                 'rank_anchor_status': 'badge'}
    return candidate if rank_total(candidate) is not None else rank


def lobby_badge_rank(crop, rank):
    """Return an independently matched division on the left side of the lobby card."""
    tier = str(rank or '').split(' ', 1)[0].replace('铂金', '白金')
    if tier not in TIERS or crop.width < 160:
        return None
    numeral=_lobby_numeral(crop)
    try:
        division = _division(crop, (0, 0, .275, 1), TIERS[tier], reference_width=crop.width * 5)
    except OSError:
        division = None
    # The shield is nearly identical across divisions. Read its isolated I
    # strokes first, and avoid a large uncorroborated overwrite of legible text.
    if numeral is not None:
        division=numeral
    elif division is not None:
        shown=next((value for value,label in ROMAN.items() if str(rank).split()[-1]==label),None)
        if shown is not None and abs(shown-division)>1:
            return None
    return f'{tier} {ROMAN[division]}' if division else None


def _lobby_numeral(card):
    """Count aligned white I glyphs when scaled badge artwork loses template margin."""
    import cv2
    import numpy as np

    x, y = card.size
    glyph = card.crop((round(x*.105), round(y*.64), round(x*.21), round(y*.87)))
    pixels = np.asarray(glyph.convert('RGB'))
    white = ((pixels.min(axis=2)>145) & (np.ptp(pixels,axis=2)<65)).astype(np.uint8)
    _, _, stats, _ = cv2.connectedComponentsWithStats(white)
    strokes = sorted(tuple(map(int,row)) for row in stats[1:] if row[3]>=glyph.height*.40)
    if not 1<=len(strokes)<=3:
        return None
    if any(not .18<=w/h<=.74 or not .42<=area/(w*h)<=.95 for _,_,w,h,area in strokes):
        return None
    start, top, _, height, _ = strokes[0]
    if any(abs(line_y-top)>2 or abs(line_h-height)>2 for _,line_y,_,line_h,_ in strokes):
        return None
    if any(b[0]-a[0]-a[2] > height*.45 for a,b in zip(strokes,strokes[1:])):
        return None
    center = (round(x*.105)+(start+strokes[-1][0]+strokes[-1][2])/2)/x
    return len(strokes) if .143<=center<=.177 else None


def profile_peak_badges(image):
    """Keep the actual ranked season badges, including their Roman numerals."""
    import base64
    from io import BytesIO
    import numpy as np
    from PIL import Image, ImageDraw
    w,h=image.size
    def badge(center):
        # Black background between the seasonal totals and the split captions.
        crop=image.crop((round((center-.041)*w),round(.294*h),round((center+.041)*w),round(.390*h))).convert('RGB')
        pixels=np.asarray(crop)
        mask=pixels.max(axis=2)>65
        ys,xs=np.where(mask)
        if (len(xs)<30 or not .028*w<np.ptp(xs)<.080*w or not .034*h<np.ptp(ys)<.096*h
                or not .12<mask.mean()<.8):return None
        icon=crop.crop((max(0,int(xs.min())-2),max(0,int(ys.min())-2),
                        min(crop.width,int(xs.max())+3),min(crop.height,int(ys.max())+3))).convert('RGBA')
        for corner in ((0,0),(0,icon.height-1),(icon.width-1,0),(icon.width-1,icon.height-1)):
            if max(icon.getpixel(corner)[:3])<30:ImageDraw.floodfill(icon,corner,(0,0,0,0),thresh=30)
        icon.thumbnail((92,92),Image.Resampling.LANCZOS)
        out=BytesIO();icon.save(out,format='WEBP',lossless=True)
        return base64.b64encode(out.getvalue()).decode('ascii')
    pair=verified_profile_badges([badge(.748),badge(.891)])
    if any(pair):return pair
    return verified_profile_badges([badge(.82)])


def _badge_features(image):
    import cv2
    import numpy as np
    from PIL import Image

    rgba=image.convert('RGBA')
    bounds=rgba.getchannel('A').getbbox()
    if not bounds:return None
    pixels=np.asarray(rgba.crop(bounds).resize((96,96),Image.Resampling.LANCZOS))
    rgb=pixels[:,:,:3].copy()
    top=rgb[2:70]* (pixels[2:70,:,3:]/255)
    luminance=top.mean(axis=2).ravel()
    luminance-=luminance.mean()
    length=np.linalg.norm(luminance)
    if length<1:return None

    hsv=cv2.cvtColor(rgb,cv2.COLOR_RGB2HSV)[10:68,16:80].reshape(-1,3)
    chromatic=(hsv[:,2]>120)&(hsv[:,1]>55)&(hsv[:,2]>hsv[:,1]*.6)
    hue=float(np.median(hsv[chromatic,0])) if chromatic.sum()>90 else None

    numeral=rgb[73:96,32:64]
    white=(numeral.min(axis=2)>142)&(np.ptp(numeral,axis=2)<75)
    _,labels,stats,_=cv2.connectedComponentsWithStats(white.astype(np.uint8))
    valid=[i for i,(x,y,w,h,area) in enumerate(stats) if i and 4<=h<=19 and area>=4
           and 2<x+w/2<30 and 0<y+h/2<21]
    mask=np.isin(labels,valid)
    ys,xs=np.where(mask)
    glyph=None
    if len(xs)>=7:
        crop=mask[ys.min():ys.max()+1,xs.min():xs.max()+1]
        glyph=(cv2.resize(crop.astype(np.float32),(24,24)),crop.shape[1]/crop.shape[0])
    return luminance/length,hue,glyph


_PROFILE_TIERS={**TIERS,'大师':'master','猎杀者':'apexpredator'}


@lru_cache(maxsize=1)
def _profile_badge_templates():
    from PIL import Image

    result={}
    for tier,slug in _PROFILE_TIERS.items():
        for division in ROMAN if tier in TIERS else (1,):
            with Image.open(ASSETS/f'{slug}-{division}.png') as source:
                features=_badge_features(source)
                if features:result[tier,division]=features
    return result


@lru_cache(maxsize=192)
def profile_badge_rank(encoded):
    """Return a confident tier even if an older badge's numeral is unclear."""
    import base64
    from io import BytesIO
    from PIL import Image

    if not isinstance(encoded,str) or len(encoded)>100000:return None
    try:
        with Image.open(BytesIO(base64.b64decode(encoded,validate=True))) as image:
            if max(image.size)>128:return None
            features=_badge_features(image)
        templates=_profile_badge_templates()
    except (OSError,ValueError,Image.DecompressionBombError):
        return None
    return _rank_from_features(features,templates)


def _rank_from_features(features,templates):
    import numpy as np

    if not features:return None
    signature,hue,glyph=features
    scores=[]
    for (tier,division),(template,reference_hue,_) in templates.items():
        if division!=1:continue
        shape=float(np.dot(signature,template))
        if hue is None or reference_hue is None:
            penalty=.24 if hue!=reference_hue else 0
        else:
            distance=abs(hue-reference_hue)
            penalty=min(distance,180-distance)/42
        scores.append((shape-penalty,shape,tier))
    scores.sort(reverse=True)
    score,shape,tier=scores[0]
    minimum_gap=.055 if hue is None and tier in ('新秀','白银') else .085
    if shape<.34 or score-scores[1][0]<minimum_gap:return None
    if tier not in TIERS:return tier
    if glyph is None:return tier
    mask,ratio=glyph
    numerals=[]
    for division in ROMAN:
        reference=templates[tier,division][2]
        if reference:
            diff=float(np.abs(mask-reference[0]).mean())+.33*abs(ratio-reference[1])
            numerals.append((diff,division))
    numerals.sort()
    if len(numerals)<2 or numerals[0][0]>.52 or numerals[1][0]-numerals[0][0]<.10:return tier
    return f'{tier} {ROMAN[numerals[0][1]]}'


def verified_profile_badges(badges):
    """Retain the split positions while discarding tooltip and text crops."""
    slots=[badge if isinstance(badge,str) and profile_badge_rank(badge) else None for badge in badges[:2]]
    return slots if any(slots) else []


def season_peak_entries(badges,observed):
    from matchlog.rp_progress import rank_level

    def entry(index,badge,peak,split=None):
        badge=badge if isinstance(badge,str) else None
        photographed=profile_badge_rank(badge) if badge else None
        photographed_level=rank_level(photographed)
        if photographed in TIERS:photographed_level=rank_level(f'{photographed} I')
        if peak and (not photographed or rank_level(peak['rank'])>photographed_level):
            tier,*division=peak['rank'].split()
            numeral=next((n for n,roman in ROMAN.items() if division==[roman]),1)
            return {**peak,'split':split,'asset':f'{_PROFILE_TIERS[tier]}-{numeral}'}
        if photographed:
            result={'badge_index':index,'split':split,'rank':photographed}
            if peak and photographed==peak['rank']:result['rp']=peak['rp']
            return result
        return None

    if len(badges)==1:
        rows=[entry(0,badges[0],observed.get('1'),1),entry(0,None,observed.get('2'),2)]
    elif badges:
        rows=[entry(index,badge,observed.get(str(index+1)),index+1) for index,badge in enumerate(badges)]
    else:
        rows=[entry(0,None,peak,int(split)) for split,peak in sorted(observed.items()) if split in ('1','2')]
    return [row for row in rows if row]
