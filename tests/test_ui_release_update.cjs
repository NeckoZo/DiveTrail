const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const {test} = require('node:test');
const {runInNewContext} = require('node:vm');

const source = readFileSync(join(__dirname, '../ui/app.js'), 'utf8');
const block = (start, end) => source.slice(source.indexOf(start), source.indexOf(end));
const dialogCode = block('const activeReleaseStages', 'if(window.pywebview?.api?.check_release_update)startReleaseChecks()');
const startupCode = block('function maybeShowStartupDialogs()', 'function renderRecovery()');

function fixture({selfName = '', automatic = true, autoUpdate = false, incremental = false} = {}) {
  const elements = new Map();
  const timers = [];
  let active = null;
  const result = {status: 'available', version: '1.0.2', automatic, size: 12, incremental, notes: '## 变化\n<img alt="例子">'};
  const calls = [];
  const stages = [{stage: 'downloading', received: 3, total: 12}, {stage: 'waiting'}, {stage: 'error'}];
  function select(id) {
    if (id === 'dialog[open]') return active;
    if (!elements.has(id)) {
      elements.set(id, {
        textContent: '', open: false, classList: {toggle() {}},
        showModal() { assert.equal(active, null); this.open = true; active = this; },
        close() { this.open = false; active = null; },
        removeAttribute(name) { delete this[name]; },
      });
    }
    return elements.get(id);
  }
  const api = {
    check_release_update() { return result; },
    start_release_update() { return {ok: true}; },
    release_update_status() { return stages.shift(); },
    open_releases() {},
  };
  const handlers = runInNewContext(`
    let firstRunShown=false,whatsNewShown=null,whatsNewOpening=false,lastSerialized='initialized';
    ${startupCode}
    ${dialogCode}
    ({checkReleaseUpdate, maybeShowStartupDialogs})
  `, {
    window: {pywebview: {api}},
    document: {hidden: false, addEventListener() {}},
    state: {config: {self_name: selfName, auto_update: autoUpdate}},
    $: select, fmt: value => String(value), action: fn => fn(),
    showUsageGuide: () => select('#usage-dialog').showModal(),
    setTimeout: callback => timers.push(callback),
    call: async (method, ...args) => { calls.push([method, ...args]); return api[method](...args); },
  });
  return {select, calls, handlers, timers};
}

test('offers release notes automatically after onboarding and does not download on discovery', async () => {
  const {select, calls, handlers} = fixture();
  await handlers.checkReleaseUpdate();
  assert.equal(select('#usage-dialog').open, true);
  assert.equal(select('#release-update-dialog').open, false);
  select('#usage-dialog').close();
  handlers.maybeShowStartupDialogs();
  assert.equal(select('#release-update-dialog').open, true);
  assert.equal(select('#release-update-title').textContent, '新版本 1.0.2');
  assert.equal(select('#release-update-notes').textContent, '变化\n<img alt="例子">');
  assert.deepEqual(calls, [['check_release_update']]);
  select('#release-update-dialog').close();
  await handlers.checkReleaseUpdate();
  assert.equal(select('#release-update-dialog').open, false);
  select('#release-update').onclick();
  assert.equal(select('#release-update-dialog').open, true);
});

test('confirmation starts a single update and status shows download, waiting and retry', async () => {
  const {select, calls, handlers, timers} = fixture({selfName: 'Player'});
  await handlers.checkReleaseUpdate();
  const button = select('#release-update-install');
  await Promise.all([button.onclick(), button.onclick()]);
  assert.deepEqual(calls.filter(([method]) => method === 'start_release_update'), [['start_release_update', '1.0.2']]);
  assert.equal(button.disabled, true);
  assert.equal(select('#release-update-progress').value, 3);
  await timers.shift()();
  assert.match(select('#release-update-status').textContent, /退出 Apex/);
  assert.equal(select('#release-update-progress').hidden, true);
  await timers.shift()();
  assert.equal(button.disabled, false);
  assert.equal(button.textContent, '重试更新');
  assert.equal(timers.length, 0);
});

test('release without a verified asset still offers the release page', async () => {
  const {select, calls, handlers} = fixture({selfName: 'Player', automatic: false});
  await handlers.checkReleaseUpdate();
  assert.equal(select('#release-update-dialog').open, true);
  assert.equal(select('#release-update-install').hidden, true);
  await select('#release-update-page').onclick();
  assert.deepEqual(calls, [['check_release_update'], ['open_releases']]);
});

test('automatic updates only download an incremental package and keep the user in the app', async () => {
  const full = fixture({selfName: 'Player', autoUpdate: true});
  await full.handlers.checkReleaseUpdate();
  assert.deepEqual(full.calls, [['check_release_update']]);
  assert.equal(full.select('#release-update-page').hidden, true);
  const delta = fixture({selfName: 'Player', autoUpdate: true, incremental: true});
  await delta.handlers.checkReleaseUpdate();
  assert.deepEqual(delta.calls.slice(0, 2), [['check_release_update'], ['start_release_update', '1.0.2']]);
  assert.equal(delta.select('#release-update-dialog').open, true);
});
