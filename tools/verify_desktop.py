"""Smoke-test the native window in a separate data directory."""

import argparse
from contextlib import closing
import ctypes as C
from ctypes import wintypes as W
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import app


def wait_for(predicate, attempts=50):
    for _ in range(attempts):
        if predicate():
            return True
        time.sleep(0.1)
    return False


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    database = parser.add_mutually_exclusive_group()
    database.add_argument(
        "--empty",
        action="store_true",
        help="Use a new database without copying existing records.",
    )
    database.add_argument(
        "--overview",
        action="store_true",
        help="Verify the overview and logs with synthetic matches.",
    )
    parser.add_argument(
        "--tray",
        action="store_true",
        help="Exercise the native notification area menu.",
    )
    args = parser.parse_args()
    output = ROOT / "output"
    output.mkdir(exist_ok=True)
    data = Path(tempfile.mkdtemp(prefix="native-probe-", dir=output))
    report = output / "native-window.json"
    expected_version = json.loads(
        (ROOT / "ui/changelog.json").read_text(encoding="utf-8")
    )["version"]
    source_path = ROOT / "data/matches.sqlite3"
    if not args.empty and not args.overview and source_path.exists():
        with (
            closing(
                sqlite3.connect(source_path.as_uri() + "?mode=ro", uri=True)
            ) as source,
            closing(sqlite3.connect(data / "matches.sqlite3")) as target,
        ):
            source.backup(target)

    result: dict[str, object] = {}
    shutdown_complete = threading.Event()

    class ProbeApi(app.Api):
        def __init__(self):
            super().__init__(data, desktop=True)
            self._title = "MatchLog Verification"
            self._running = False
            self._probe_state_ready = threading.Event()
            self._store.configure(
                {
                    "auto_cleanup": False,
                    "debug_mode": False,
                    "start_on_login": False,
                    "auto_switch": False,
                }
            )
            if args.overview:
                self._seed_overview()

        def _seed_overview(self):
            from matchlog.community import Community

            self._network_attempts = []
            self._community_clock = time.time() - 3 * 3600

            def forbid_network(path, _body, _headers):
                self._network_attempts.append(path)
                raise AssertionError(
                    "Network access is disabled in the native smoke test"
                )

            self._community = Community(
                data, send=forbid_network, clock=lambda: self._community_clock
            )
            self._store.configure(
                {
                    "self_name": "Overview Probe",
                    "friends": ["Probe A", "Probe B"],
                    "season": "S31",
                    "split": "1",
                    "auto_season": False,
                }
            )
            for index, place in enumerate((1, 4, 9)):
                at = datetime.fromtimestamp(
                    time.time() - 4500 - 300 * index, timezone.utc
                )
                self._store.create_manual(
                    {
                        "time": at.isoformat(),
                        "placement": place,
                        **(
                            {"mode": "event"}
                            if index == 1
                            else {"delta": 85 - 30 * index}
                        ),
                        "players": [
                            {
                                "name": "Overview Probe",
                                "hero": ("万蒂奇", "命脉", "探路者")[index],
                                "kills": 3,
                                "assists": 2,
                                "knocks": 4,
                                "damage": 915,
                            },
                            {
                                "name": "Probe A",
                                "hero": "Lifeline",
                                "kills": 2,
                                "assists": 1,
                                "knocks": 2,
                                "damage": 555,
                            },
                            {
                                "name": "Probe B",
                                "hero": "Pathfinder",
                                "kills": 1,
                                "assists": 1,
                                "knocks": 1,
                                "damage": 389,
                            },
                        ],
                    }
                )
            for season, kd in (("S29", 1.05), ("S31", 1.38)):
                for label, bonus in (("排位", 0), ("赛季主题", 0.2)):
                    self._store.save_profile(
                        {
                            "name": "Overview Probe",
                            "mode_label": label,
                            "selected_season": season,
                            "season": {
                                "matches": 101,
                                "kd": kd + bonus,
                                "wins": 8,
                                "average_damage": 521,
                            },
                            "lifetime": {
                                "damage": 4654603,
                                "highest_damage": 5230,
                                "kills": 9587,
                            },
                        },
                        data / "profile-fixture.png",
                    )
            self._store.save_profile(
                {
                    "name": "Overview Probe",
                    "mode_label": "排位",
                    "selected_season": "S30",
                    "season": {"matches": 0, "wins": 0, "top5": 0},
                    "lifetime": {"damage": 4654603},
                },
                data / "profile-no-games.png",
            )
            self._store.save_lobby_rank(
                {"rank": "黄金 I", "progress": 210, "capacity": 750},
                data / "lobby-fixture.png",
                time.time() - 3900,
            )

        def state(self):
            payload = super().state()
            self._probe_state_ready.set()
            return payload

        def poll_state(self, revision=None, include_recovery=False):
            packet = super().poll_state(revision, include_recovery)
            if "live" in packet:
                self._probe_state_ready.set()
            return packet

        def _start(self):
            super()._start()
            threading.Thread(target=self.probe, daemon=True).start()

        def _shutdown(self):
            super()._shutdown()
            shutdown_complete.set()

        def probe_tray(self):
            from System import Action

            form = self._window.native
            tray = self._tray
            menu = tray._notification.ContextMenuStrip

            def click(index):
                form.Invoke(Action(lambda: menu.Items[index].PerformClick()))

            # The default probe opens minimized. Restore through the native tray menu.
            click(0)
            click(1)
            started = wait_for(lambda: self._running and not tray._changing.locked())
            user32 = C.WinDLL("user32")
            user32.IsWindowVisible.argtypes = [W.HWND]
            user32.IsWindowVisible.restype = W.BOOL
            hwnd = form.Handle.ToInt64()
            self._window.evaluate_js(
                "document.querySelector('[data-window=close]').click()"
            )
            result["tray_keeps_recording"] = bool(
                started
                and wait_for(lambda: not user32.IsWindowVisible(hwnd))
                and self._running
            )
            click(1)
            result["tray_pauses"] = wait_for(
                lambda: not self._running and not tray._changing.locked()
            )
            click(0)
            result["tray_reopens"] = wait_for(lambda: user32.IsWindowVisible(hwnd))
            result["ok"] = bool(
                result["ok"]
                and all(
                    result[key]
                    for key in ("tray_keeps_recording", "tray_pauses", "tray_reopens")
                )
            )
            click(2)

        def probe_overview(self):
            evaluate = self._window.evaluate_js
            evaluate("document.querySelector('#capture-diagnostics-dialog').close()")
            if not wait_for(
                lambda: evaluate(
                    "document.querySelectorAll('#recent-table tbody tr').length === 3"
                )
            ):
                raise RuntimeError(
                    "The overview did not load all three synthetic records"
                )
            result["overview_viewport"] = evaluate("""(() => {
                const rows = Array.from(document.querySelectorAll('#recent-table tbody tr'), row => {
                    const {top, bottom, left, right} = row.getBoundingClientRect();
                    return {top, bottom, left, right};
                });
                const blocks = Object.fromEntries(['.topbar','.content','#page-title','#profile-notice',
                    '#profile-change-notice','.overview-tools','.hero-grid','.rank-card','.trend-panel',
                    '#chart','#metrics','.section-title','#recent-table'].map(selector => {
                    const el = document.querySelector(selector);
                    const {y,height} = el.getBoundingClientRect();
                    return [selector, [Math.round(y), Math.round(height), getComputedStyle(el).display]];
                }));
                return {width: innerWidth, height: innerHeight, dpi: devicePixelRatio, rows, blocks,
                        visibleRows: rows.filter(r => r.top >= 0 && r.bottom <= innerHeight &&
                                                     r.left >= 0 && r.right <= innerWidth).length};
            })()""")
            # Below 820 CSS pixels the dashboard deliberately stacks its two
            # panels. In that layout the list must be reachable by scrolling.
            if result["overview_viewport"]["width"] <= 820:
                result["compact_rows_reachable"] = evaluate("""(() => {
                    const list=document.querySelector('#recent-table');
                    list.scrollIntoView({block:'center',behavior:'instant'});
                    const doc=document.documentElement;
                    const visible=[...list.querySelectorAll('tbody tr')].every(row=>{
                        const r=row.getBoundingClientRect();
                        return r.top>=0 && r.bottom<=innerHeight && r.left>=0 && r.right<=doc.clientWidth+1;
                    });
                    window.scrollTo({top:0,behavior:'instant'});
                    return visible && doc.scrollWidth<=doc.clientWidth+1;
                })()""")
            evaluate("document.querySelector('#settings-btn').click()")
            result["settings_fit"] = evaluate("""(() => {
                const el=s=>document.querySelector(s);
                const footer=el('#settings-dialog .dialog-footer');
                const columns=el('.settings-columns');
                const buttons=[...el('.settings-categories').children];
                const initial=columns.dataset.activeCategory;
                const compact=getComputedStyle(el('.settings-categories')).display!=='none';
                const heights=(compact?buttons:[null]).map(button=>{
                    if(button)button.click();
                    return [columns.clientHeight,columns.scrollHeight];
                });
                if(compact)buttons.find(button=>button.dataset.settingsCategory===initial).click();
                const box=footer.getBoundingClientRect();
                return {compact,heights,bottom:box.bottom,viewport:innerHeight,ok:
                    footer.querySelector('#check-update-btn')?.nextElementSibling?.textContent==='完成' &&
                    box.bottom<innerHeight && heights.every(([client,scroll])=>scroll<=client+1)};
            })()""")
            evaluate("document.querySelector('#settings-dialog').close()")
            # Compare actual cell edges in the WebView. The last combination has no rows.
            result["match_columns"] = evaluate("""(() => {
                const el = s => document.querySelector(s);
                const edges = id => [...el(id).querySelectorAll('thead th')].map(th => {
                    const r=th.getBoundingClientRect();return [r.left,r.width];
                });
                const home = edges('#recent-table');
                el('[data-all-matches]').click();
                const reports = [];
                for (const mode of ['all','ranked','event']) {
                    el('#mode-filter').value=mode;
                    el('#mode-filter').dispatchEvent(new Event('change'));
                    for (const kind of ['all','wins','top5']) {
                        el('[data-filter='+kind+']').click();
                        const current = edges('#matches-table');
                        const searchWidth = el('.match-toolbar .search-field').getBoundingClientRect().width;
                        reports.push({mode,kind,searchWidth,rows:el('#matches-table').querySelectorAll('[data-match]').length,
                            drift:current.length===8&&home.length===8?Math.max(...current.flatMap((pair,i)=>
                                pair.map((v,j)=>Math.abs(v-home[i][j])))):999});
                    }
                }
                return reports;
            })()""")
            expected = [3, 1, 2, 2, 1, 1, 1, 0, 1]
            columns_ok = all(
                r["drift"] <= 1 and r["rows"] == n
                for r, n in zip(result["match_columns"], expected, strict=True)
            )

            def measure_search():
                return evaluate("""(() => {
                    const w = () => document.querySelector('.match-toolbar .search-field').getBoundingClientRect().width;
                    const widths = ['all','wins'].map(kind => {
                        document.querySelector(`[data-filter=${kind}]`).click();
                        return w();
                    });
                    const doc = document.documentElement;
                    return {viewport:innerWidth, widths, fits:doc.scrollWidth <= doc.clientWidth + 1};
                })()""")

            initial = measure_search()
            self._window.maximize()
            try:
                # Wait for the native maximize animation and resulting WebView resize.
                wait_for(
                    lambda: evaluate("innerWidth") > initial["viewport"], attempts=15
                )
                maximized = measure_search()
            finally:
                self._window.restore()
                wait_for(lambda: abs(evaluate("innerWidth") - initial["viewport"]) <= 1)
            result["search_layout"] = [initial, maximized]
            widths = [r["searchWidth"] for r in result["match_columns"]]
            widths.extend(
                w for layout in result["search_layout"] for w in layout["widths"]
            )
            search_ok = (
                all(s["fits"] for s in result["search_layout"])
                and 120 <= min(widths)
                and max(widths) <= 240
                and max(widths) - min(widths) <= 1
            )
            menus_ok = True
            for selector in ("#custom-time", ".supplement-actions"):
                evaluate(f"document.querySelector('{selector} summary').click()")
                menus_ok &= wait_for(
                    lambda: evaluate(f"""(() => {{
                    const menu=document.querySelector('{selector} .panel');
                    const r=menu.getBoundingClientRect(), doc=document.documentElement;
                    return menu.style.maxHeight && r.width>90 && r.left>=0 && r.top>=0 &&
                        r.right<=doc.clientWidth+1 && r.bottom<=doc.clientHeight+1 && doc.scrollWidth<=doc.clientWidth+1;
                }})()""")
                )
                evaluate(f"document.querySelector('{selector}').open=false")
            result["filter_menus_in_window"] = menus_ok
            result["ok"] = bool(result["ok"] and columns_ok and search_ok and menus_ok)
            evaluate("document.querySelector('[data-nav=overview]').click()")
            result["usage_guide"] = evaluate("""(() => {
                document.querySelector('#usage-btn').click();
                const dialog = document.querySelector('#usage-dialog');
                const actions = dialog.querySelectorAll('.dialog-footer button');
                const text = dialog.textContent;
                const ready = dialog.open && actions.length === 1 &&
                    actions[0].textContent === '返回' && text.includes('全自动识别') &&
                    text.includes('F8') && text.includes('提示音');
                dialog.close();
                return ready;
            })()""")
            evaluate("document.querySelector('#settings-btn').click()")
            result["recording_in_settings"] = bool(
                evaluate("""
                document.querySelector('#settings-dialog').open &&
                document.querySelector('#settings-dialog #record-control').textContent === '继续记录'
            """)
            )
            if result["recording_in_settings"]:
                evaluate("document.querySelector('#record-control').click()")
                resumed = wait_for(
                    lambda: evaluate(
                        "document.querySelector('#record-control').textContent === '暂停记录'"
                    )
                )
                if resumed:
                    evaluate("document.querySelector('#record-control').click()")
                result["recording_in_settings"] = resumed and wait_for(
                    lambda: evaluate(
                        "document.querySelector('#record-control').textContent === '继续记录'"
                    )
                )
            evaluate("document.querySelector('#settings-dialog').close()")
            result["profile_layout"] = evaluate("""(() => {
                const el=s=>document.querySelector(s);
                const profile=el('#profile-panel');
                const charts=Array.from(document.querySelectorAll('#profile-history .season-trend-chart'));
                const list=el('#profile-history-list');
                const summary=list.querySelector('summary');
                summary.click();
                const collapsed=!list.open;
                summary.click();
                el('[data-season-sort="matches"]').click();
                return profile.querySelector('.panel-heading #profile-season-select')!==null &&
                    el('#profile-career h2').textContent==='生涯数据' && el('#profile-career').textContent.includes('4,654,603') &&
                    charts.length===3 && charts.every(chart=>chart.querySelector('.season-zero')) &&
                    Boolean(charts[2].querySelector('.season-kd-reference')) && collapsed &&
                    el('#profile-history-list').open &&
                    el('[data-season-sort="matches"]').closest('th').getAttribute('aria-sort')==='descending' &&
                    el('.profile-peaks').textContent.includes('黄金 I');
            })()""")
            result["rank_hover"] = evaluate("""(() => {
                const el=s=>document.querySelector(s);
                const svg=el('#chart svg');
                const point=svg.querySelector('.chart-point');
                const matrix=svg.getScreenCTM();
                const x=+point.getAttribute('cx');
                for(const offset of [8,52]){
                    const pos=new DOMPoint(x,offset).matrixTransform(matrix);
                    svg.dispatchEvent(new PointerEvent('pointermove',{bubbles:true,clientX:pos.x,clientY:pos.y}));
                    const rule=el('.chart-hover-rule');
                    if(rule.hasAttribute('hidden')||+rule.getAttribute('x1')!==x)return false;
                }
                document.querySelector('[data-overview-range="24"]').click();
                const animated=Boolean(el('#chart .chart-range-lines'));
                el('[data-overview-range="12"]').click();
                return animated;
            })()""")
            measure = lambda: evaluate("""(() => {
                const content=document.querySelector('.content').getBoundingClientRect();
                return [innerWidth,innerHeight,content.left,content.right,
                  getComputedStyle(document.querySelector('.content')).paddingInlineStart];
            })()""")
            initial = measure()
            native = self._window.native
            width, height = native.Width, native.Height
            result["resize_stable"] = False
            try:
                self._window.resize(width, height + 265)
                if wait_for(lambda: abs(measure()[1] - initial[1]) > 30):
                    enlarged = measure()
                    result["resize_stable"] = (
                        initial[0] == enlarged[0] and initial[2:] == enlarged[2:]
                    )
            finally:
                self._window.resize(width, height)
                wait_for(lambda: abs(measure()[1] - initial[1]) <= 5)
            result["header_sorting"] = evaluate("""(() => {
                const el=s=>document.querySelector(s);
                el('[data-nav="teammates"]').click();
                const header=el('.topbar'),map=el('#ranked-map-caption');
                const center=node=>{const r=node.getBoundingClientRect();return r.x+r.width/2;};
                const sort=()=>el('[data-hero-sort="damage"]');
                const key=() =>sort()?.closest('th').getAttribute('aria-sort');
                sort()?.click();
                const descending=key()==='descending';
                sort()?.click();
                const ascending=key()==='ascending';
                const compactRows=!el('#player-hero-table tbody small') && el('.hero-stat-best') &&
                    [...header.ownerDocument.querySelectorAll('.hero-column-heading')].every(node=>node.scrollWidth<=node.parentElement.clientWidth);
                const heading=el('.topbar h1').textContent.trim()==='玩家档案';
                el('[data-nav="overview"]').click();
                return heading && Math.abs(center(header)-center(map))<2 && descending && ascending && compactRows;
            })()""")
            result["share"] = evaluate("""(() => {
                document.querySelector('#share-overview-btn').click();
                const canvas = document.querySelector('#share-card');
                const pixel = canvas.getContext('2d').getImageData(4, 4, 1, 1).data;
                const dialog = document.querySelector('#share-overview-dialog');
                const ready = dialog.open && document.querySelector('#share-hide-names').checked && pixel[3] > 0;
                dialog.close();
                return ready;
            })()""")
            self._community_clock = time.time() + 1
            self._diagnostics.add("reading", phase="rank")
            evaluate("document.querySelector('#capture-diagnostics-btn').click()")
            result["anonymous_can_submit_directly"] = wait_for(
                lambda: evaluate("""
                document.querySelector('#capture-diagnostics-dialog').open &&
                document.querySelector('#diagnostics-range input:checked').value === '24h' &&
                !document.querySelector('#diagnostics-submit').disabled &&
                document.querySelector('#diagnostics-upload-status').textContent.includes('匿名')
            """)
            )
            evaluate("document.querySelector('#diagnostics-preview').click()")
            result["anonymous_preview"] = wait_for(
                lambda: evaluate("""
                !document.querySelector('#diagnostics-submit').disabled &&
                document.querySelector('#diagnostics-upload-status').textContent.includes('匿名事件')
            """)
            )
            result["anonymous_network_attempts"] = len(self._network_attempts)
            evaluate("document.querySelector('#capture-diagnostics-dialog').close()")
            result["borderless_layout"] = evaluate("""(() => {
                const handles=[...document.querySelectorAll('.window-resize-handles [data-resize-edge]')];
                const outline=getComputedStyle(document.body,'::after');
                return outline.content==='none' && handles.length===8 && handles.every(grip=>{
                    const bounds=grip.getBoundingClientRect();
                    const x=bounds.left+bounds.width/2,y=bounds.top+bounds.height/2;
                    return bounds.width>0 && bounds.height>0 && document.elementFromPoint(x,y)===grip;
                });
            })()""")
            from matchlog.window_frame import (
                FRAME_SURFACES,
                GWL_STYLE,
                WM_NCHITTEST,
                WS_THICKFRAME,
            )

            prior_theme = self._store.settings()["theme"]
            result["frame_themes"] = {}
            try:
                for theme in FRAME_SURFACES:
                    self.settings({"theme": theme})
                    css = wait_for(
                        lambda: evaluate(
                            f"""document.documentElement.dataset.theme==='{theme}' &&
                        getComputedStyle(document.documentElement).getPropertyValue('--sidebar').trim()==='{FRAME_SURFACES[theme]}'"""
                        )
                    )
                    color = native.BackColor
                    actual = f"#{color.R:02x}{color.G:02x}{color.B:02x}"
                    result["frame_themes"][theme] = bool(
                        css and actual == FRAME_SURFACES[theme]
                    )
            finally:
                self.settings({"theme": prior_theme})
                wait_for(
                    lambda: evaluate(
                        f"document.documentElement.dataset.theme==='{prior_theme}'"
                    )
                )

            handle = W.HWND(self._window.native.Handle.ToInt64())
            user32 = C.WinDLL("user32")
            user32.GetWindowLongW.argtypes = [W.HWND, C.c_int]
            dwm = C.WinDLL("dwmapi")
            border = W.DWORD()
            code = dwm.DwmGetWindowAttribute(
                handle, 34, C.byref(border), C.sizeof(border)
            )
            result["window_frame"] = {
                "resizable": bool(
                    user32.GetWindowLongW(handle, GWL_STYLE) & WS_THICKFRAME
                ),
                "padding": native.Padding.All,
                "dwm_result": code,
                "border_color": hex(border.value) if code == 0 else None,
            }
            user32.GetWindowRect.argtypes = [W.HWND, C.POINTER(W.RECT)]
            user32.GetClientRect.argtypes = [W.HWND, C.POINTER(W.RECT)]
            user32.SendMessageW.argtypes = [W.HWND, W.UINT, W.WPARAM, W.LPARAM]
            user32.SendMessageW.restype = C.c_ssize_t
            whole = W.RECT()
            client = W.RECT()
            user32.GetWindowRect(handle, C.byref(whole))
            user32.GetClientRect(handle, C.byref(client))
            result["window_frame"]["full_client"] = (
                client.right == whole.right - whole.left
                and client.bottom == whole.bottom - whole.top
            )
            mid_x, mid_y = (
                (whole.left + whole.right) // 2,
                (whole.top + whole.bottom) // 2,
            )
            result["window_frame"]["resize_edges"] = [
                user32.SendMessageW(
                    handle, WM_NCHITTEST, 0, (x & 0xFFFF) | ((y & 0xFFFF) << 16)
                )
                for x, y in (
                    (whole.left + 1, mid_y),
                    (whole.right - 2, mid_y),
                    (mid_x, whole.top + 1),
                    (mid_x, whole.bottom - 2),
                )
            ]
            user32.GetForegroundWindow.restype = W.HWND
            from System import Action

            if self._window.focus:
                native.Invoke(Action(native.Activate))
                wait_for(
                    lambda: user32.GetForegroundWindow() == handle.value, attempts=5
                )
            if user32.GetForegroundWindow() == handle.value:
                bounds = W.RECT()
                if (
                    dwm.DwmGetWindowAttribute(
                        handle, 9, C.byref(bounds), C.sizeof(bounds)
                    )
                    == 0
                ):
                    from collections import Counter
                    from PIL import ImageGrab

                    middle = (bounds.left + bounds.right) // 2
                    sample = ImageGrab.grab(
                        (middle - 95, bounds.top, middle + 95, bounds.top + 8),
                        all_screens=True,
                    )
                    vivid = sum(
                        max(pixel[:3]) - min(pixel[:3]) > 90
                        for pixel in sample.getdata()
                    )
                    result["window_frame"]["accent_pixels"] = vivid
                    result["window_frame"]["top_edge_colors"] = [
                        Counter(
                            sample.crop((0, row, sample.width, row + 1)).getdata()
                        ).most_common(1)[0][0]
                        for row in range(sample.height)
                    ]
            result["ok"] = bool(
                result["ok"]
                and (
                    result["overview_viewport"]["visibleRows"] == 3
                    or result.get("compact_rows_reachable")
                )
                and result["usage_guide"]
                and result["recording_in_settings"]
                and result["settings_fit"]["ok"]
                and result["profile_layout"]
                and result["rank_hover"]
                and result["header_sorting"]
                and result["resize_stable"]
                and result["borderless_layout"]
                and result["window_frame"]["resizable"]
                and result["window_frame"]["padding"] == 0
                and result["window_frame"]["full_client"]
                and result["window_frame"]["resize_edges"] == [10, 11, 12, 15]
                and all(result["frame_themes"].values())
                and result["window_frame"].get("accent_pixels", 0) < 190
                and not any(
                    min(pixel[:3]) >= 250
                    for pixel in result["window_frame"].get("top_edge_colors", [])
                )
                and result["share"]
                and result["anonymous_can_submit_directly"]
                and result["anonymous_preview"]
                and not self._network_attempts
            )

        def probe(self):
            exiting_via_tray = False
            try:
                for _ in range(60):
                    time.sleep(0.25)
                    if not self._probe_state_ready.is_set():
                        continue
                    raw = self._window.evaluate_js(
                        """JSON.stringify({
                            bridge: !!window.pywebview?.api,
                            version: document.querySelector('#changelog-btn')?.textContent,
                            profile: document.querySelector('#profile-name')?.textContent,
                            setup: document.querySelector('#profile-notice')?.hidden === false
                                && document.querySelector('#profile-setup')?.hidden === false,
                            message: document.querySelector('#profile-notice-message')?.textContent,
                            theme: document.documentElement.dataset.theme
                        })"""
                    )
                    if not raw:
                        continue
                    page = json.loads(raw) if isinstance(raw, str) else raw
                    if not (
                        page.get("bridge") and page.get("version") == expected_version
                    ):
                        continue
                    if args.empty and not (
                        page.get("setup")
                        and "昵称" in (page.get("message") or "")
                        and page.get("profile") == "待设置"
                    ):
                        continue
                    result.update(page)
                    break
                if not result:
                    raise RuntimeError(
                        "Timed out waiting for the WebView bridge and expected setup state"
                    )
                if args.empty:
                    result["first_run_guide"] = bool(
                        self._window.evaluate_js("""
                        document.querySelector('#usage-dialog').open &&
                        !document.querySelector('#profile-setup-dialog').open
                    """)
                    )
                    if result["first_run_guide"]:
                        self._window.evaluate_js(
                            "document.querySelector('#usage-return').click()"
                        )
                    result["setup_dialog"] = bool(
                        self._window.evaluate_js(
                            "document.querySelector('#profile-setup-dialog').open"
                        )
                    )
                    self._window.evaluate_js(
                        "document.querySelector('#profile-setup-dialog').close()"
                    )
                else:
                    result["whats_new"] = bool(
                        self._window.evaluate_js(
                            "document.querySelector('#changelog-dialog').open"
                        )
                    )
                    self._window.evaluate_js(
                        "document.querySelector('#changelog-dialog').close()"
                    )
                self._window.evaluate_js(
                    "document.querySelector('#capture-diagnostics-btn').click()"
                )
                for _ in range(20):
                    time.sleep(0.15)
                    if self._window.evaluate_js(
                        """document.querySelector('#capture-diagnostics-dialog').open &&
                            document.querySelector('#capture-diagnostics-text').readOnly &&
                            document.querySelector('#capture-diagnostics-text').value.includes('采集日志')"""
                    ):
                        result["diagnostics"] = True
                        break
                user32 = C.WinDLL("user32")
                user32.FindWindowW.argtypes = [W.LPCWSTR, W.LPCWSTR]
                user32.FindWindowW.restype = W.HWND
                result["native_window"] = bool(user32.FindWindowW(None, self._title))
                if args.empty:
                    settings = self._store.settings()
                    result["clean_profile"] = (
                        not settings["self_name"]
                        and not settings["friends"]
                        and not self._store.all()
                    )
                result["ok"] = bool(
                    result["native_window"]
                    and result.get("diagnostics")
                    and (
                        not args.empty
                        or (
                            result.get("clean_profile")
                            and result.get("first_run_guide")
                            and result.get("setup_dialog")
                        )
                    )
                )
                if args.overview:
                    self.probe_overview()
                if args.tray:
                    self.probe_tray()
                    exiting_via_tray = True
            except Exception as error:
                result.update(ok=False, error=str(error))
            finally:
                if not exiting_via_tray:
                    self._window.destroy()

    app.Api = ProbeApi
    sys.argv = ["app.py"] if args.overview else ["app.py", "--startup"]
    try:
        app.main(instance_name=r"Local\MatchLogVerification")
    except Exception as error:
        result.update(ok=False, error=str(error))
    if not result:
        result.update(ok=False, error="Verification window did not open")
    if args.tray and result.get("ok"):
        result["tray_shutdown"] = shutdown_complete.wait(timeout=10)
        result["ok"] = result["tray_shutdown"]
    report.write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(result, ensure_ascii=False))
    return int(not result.get("ok"))


if __name__ == "__main__":
    raise SystemExit(main())
