(() => {
  let lastDisplay='';
  const updateMinimum=()=>{
    const bridge=window.pywebview?.api;
    if(!bridge?.window_apply_minimum||document.hidden)return;
    const display=[devicePixelRatio,screen.availWidth,screen.availHeight].join(':');
    if(display===lastDisplay)return;
    lastDisplay=display;
    bridge.window_apply_minimum().then(result=>{
      if(!result?.ok&&lastDisplay===display)lastDisplay='';
    }).catch(()=>{
      if(lastDisplay===display)lastDisplay='';
    });
  };
  window.addEventListener('pywebviewready',updateMinimum);
  window.addEventListener('resize',updateMinimum);
  document.addEventListener('visibilitychange',updateMinimum);
  updateMinimum();
})();

document.querySelector('.window-resize-handles')?.addEventListener('pointerdown', event=>{
  const edge=event.target.dataset.resizeEdge;
  const resize=window.pywebview?.api?.window_begin_resize;
  if(!edge||event.button!==0||!resize)return;
  event.preventDefault();
  resize(edge).catch(()=>{});
});

// Keep both record menus inside the available content and visible viewport.
// Coordinates stay relative to the toolbar, including during the page transition.
(() => {
  const bar = document.querySelector('.match-toolbar');
  if (!bar) return;
  const menus = [...bar.querySelectorAll('details')];
  const place = details => {
    if (!details.open || !bar.getClientRects().length) return;
    const panel = details.querySelector('.panel');
    const anchor = details.querySelector('summary').getBoundingClientRect();
    const bounds = bar.getBoundingClientRect();
    const originX = bounds.left + bar.clientLeft, originY = bounds.top + bar.clientTop;
    const gutter = 8, gap = 6, top = Math.max(gutter, document.querySelector('.topbar')?.getBoundingClientRect().bottom || 0);
    const bottom = document.documentElement.clientHeight - gutter;
    if (anchor.bottom <= top || anchor.top >= bottom) { details.open = false; return; }
    const left = Math.max(originX, gutter), right = Math.min(bounds.right - bar.clientLeft, document.documentElement.clientWidth - gutter);
    panel.style.maxWidth = Math.max(0,right - left) + 'px';
    const above = Math.max(0,anchor.top - top - gap), below = Math.max(0,bottom - anchor.bottom - gap);
    const up = below < panel.scrollHeight + 2 && above > below;
    panel.style.maxHeight = (up ? above : below) + 'px';
    const rect = panel.getBoundingClientRect();
    panel.style.right = 'auto';
    panel.style.left = (Math.max(left, Math.min(anchor.left, right - rect.width)) - originX) + 'px';
    panel.style.top = ((up ? anchor.top - gap - rect.height : anchor.bottom + gap) - originY) + 'px';
  };
  const sync = () => menus.forEach(place);
  menus.forEach(details => details.addEventListener('toggle', () => {
    if (!details.open) return;
    menus.forEach(other => { if (other !== details) other.open = false; });
    place(details);
  }));
  document.addEventListener('pointerdown', e => {
    menus.forEach(d => { if (d.open && !d.contains(e.target)) d.open = false; });
  });
  document.addEventListener('keydown', e => {
    const current = menus.find(d => d.open);
    if (e.key === 'Escape' && current) { current.open = false; current.querySelector('summary').focus(); }
  });
  window.addEventListener('resize', sync);
  window.addEventListener('scroll', sync, {passive:true});
  new ResizeObserver(sync).observe(bar);
})();
