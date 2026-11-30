const {test} = require('node:test');
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const {runInNewContext} = require('node:vm');

const app = readFileSync(join(__dirname, '../ui/app.js'), 'utf8');
const selection = app.slice(app.indexOf('function profileSnapshotModeOf('), app.indexOf('function renderProfile('));

test('hero sorting keeps missing values last and highlights the smallest known placement', () => {
  const source=app.slice(app.indexOf('const heroColumns='),app.indexOf('function renderPlayerHeroes('));
  const {sortedHeroStats,bestHeroStats}=runInNewContext(source+'\n({sortedHeroStats,bestHeroStats})');
  const heroes=[
    {name:'A',games:10,wins:0,placement_games:0,damage:610,average_placement:null},
    {name:'B',games:4,wins:0,placement_games:2,damage:410,average_placement:8.5},
    {name:'C',games:5,wins:1,placement_games:3,damage:null,average_placement:2.5},
  ];
  const names=rows=>Array.from(rows,hero=>hero.name);
  assert.deepEqual(names(sortedHeroStats(heroes,{key:'wins',direction:'ascending'})),['B','C','A']);
  assert.deepEqual(names(sortedHeroStats(heroes,{key:'damage',direction:'descending'})),['A','B','C']);
  const best=bestHeroStats(heroes);
  assert.equal(best.damage,610);
  assert.equal(best.average_placement,2.5);
  assert.equal(best.wins,1);
});

test('profile snapshot mode and season switching only selects the corresponding captured statistics', () => {
  const {profileSnapshotModeOf, profileSnapshotSelection} = runInNewContext(
    `${selection}\n({profileSnapshotModeOf,profileSnapshotSelection})`, {},
  );
  const casual = {mode_label:'大逃杀',selected_season:'S31',season:{kills:20}};
  const ranked = {profile_mode:'ranked',mode_label:'排位赛',selected_season:'S30',season:{kills:9}};
  const unknown = {mode_label:'',selected_season:'S31'};
  assert.equal(profileSnapshotModeOf(casual), 'unknown');
  assert.equal(profileSnapshotModeOf({profile_mode:'overall',mode_label:'诸神烙印'}), 'overall');
  assert.equal(profileSnapshotModeOf({profile_mode:'overall',mode_label:'Unranked'}), 'overall');
  assert.equal(profileSnapshotModeOf({profile_mode:'ranked',mode_label:'Ranked'}), 'ranked');
  assert.equal(profileSnapshotModeOf(unknown), 'unknown');
  assert.equal(profileSnapshotSelection([casual,ranked,unknown], 'ranked', 'S30'), ranked);
  assert.equal(profileSnapshotSelection([casual,ranked,unknown], 'ranked', 'S31'), null);
});

test('season charts distinguish zero matches from zero rates and keep a K/D reference', () => {
  const {seasonComparisonChart, sortedSeasonRows} = runInNewContext(
    `${selection}\n({seasonComparisonChart,sortedSeasonRows})`,
    {fmt:(number,digits)=>number.toFixed(digits),esc:String,profileSnapshotSeason:'S29'},
  );
  const rows=[
    {season:'S28',mode:'ranked',matches:10,wins:0,top5:20,kd:0.8},
    {season:'S29',mode:'ranked',matches:0,wins:null,top5:null,kd:0},
    {season:'S30',mode:'ranked',matches:5,wins:0,top5:0,kd:1.2},
  ];
  const rate=seasonComparisonChart(rows,['S28','S29','S30'],'胜率 / 前五率',['wins','top5']);
  assert.match(rate,/S29 · 排位 · 0 局/);
  assert.match(rate,/S28 · 排位 · 胜率 0\.0%/);
  const kd=seasonComparisonChart(rows,['S28','S29','S30'],'K/D',['kd']);
  assert.match(kd,/class="season-kd-reference"/);
  assert.match(kd,/S29 · 排位 · 0 局/);
  const sorted=sortedSeasonRows(rows,{key:'top5',direction:'ascending'});
  assert.deepEqual(Array.from(sorted,r=>r.season),['S30','S28','S29']);
});

test('profile merge sends the chosen displayed name and keep dismisses without changing an account', async () => {
  const source = app.slice(app.indexOf('function showProfileChange('), app.indexOf("$('#chart').addEventListener"));
  const nodes = new Map();
  const node = id => {
    if(!nodes.has(id))nodes.set(id, {hidden:false, disabled:false, textContent:'', checked:false, open:false,
      showModal(){this.open=true;}, close(){this.open=false;}});
    return nodes.get(id);
  };
  const choices = ['merge','new','keep'].map(profileChoice => ({dataset:{profileChoice},disabled:false}));
  const requests = [];
  const context = {
    state:{runtime:{profile_change:{current:'Before',detected:'After'}}}, profileChangeShown:null,
    $:selector => selector==='[name="profile_preferred_name"]:checked'?{value:'current'}:node(selector),
    $$:selector => selector==='[data-profile-choice]'?choices:[...choices,node('#profile-change-recheck')],
    document:{addEventListener(){}},
    call:async(...args)=>{requests.push(args);return {runtime:{}};},
    applyState:()=>{},toast:()=>{},
  };
  runInNewContext(source, context);
  await choices[0].onclick();
  assert.deepEqual(requests[0], ['resolve_profile_change','merge','current']);
  await choices[2].onclick();
  assert.deepEqual(requests[1], ['resolve_profile_change','keep','current']);
  assert.equal(choices.some(button=>button.disabled), false);
  await node('#profile-change-recheck').onclick();
  assert.deepEqual(requests[2], ['recheck_profile_change']);
});

test('a nickname candidate does not replace the active capture progress with a paused instruction', () => {
  const source = app.slice(app.indexOf('function renderCaptureStatus('), app.indexOf('function renderRankValue('));
  const nodes = new Map();
  const node = id => {
    if(!nodes.has(id))nodes.set(id, {textContent:'',setAttribute(){}});
    return nodes.get(id);
  };
  const context = {
    state:{config:{self_name:'ProfileFixture'},running:true,runtime:{location:'局内',
      profile_change:{current:'ProfileFixture',detected:'Misread'},recognition:{stage:'reading'}}},
    $:node,recognitionStatus:()=>({text:'正在识别截图',title:'识别进度'}),
    renderProfileSetup:()=>{},renderProfileChange:()=>{},
  };
  runInNewContext(`${source}\nrenderCaptureStatus();`, context);
  assert.equal(node('#capture-state').textContent,'局内');
  assert.equal(node('#capture-dot').className,'running');
  assert.match(node('#capture-message').textContent,/正在识别截图.*昵称待核对/);
  assert.equal(node('#recognition-progress').hidden,false);
});
