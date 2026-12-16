// Offline rendering smoke test. Node built-ins only, no browser or network.
const vm=require('node:vm'), assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path');
const read=n=>fs.readFileSync(path.join(__dirname,'../src/exam_console/static',n),'utf8');
function element(){
 return {nodes:[],style:{},append(...x){this.nodes.push(...x)},replaceChildren(...x){this.nodes=x},get firstChild(){return this.nodes[0]},
 classList:{toggle(){},remove(){},contains(){return false}},setAttribute(){},addEventListener(){},querySelector(){return null},
 close(){this.open=false},showModal(){this.open=true}};
}
function context(){
 const ids={};
 return {console,assert,document:{createElement:element,createElementNS:element,getElementById:id=>ids[id]??=element(),documentElement:element(),body:element(),addEventListener(){},querySelector(){return null}},
 localStorage:{getItem:()=>null,setItem(){}},window:{addEventListener(){},scrollTo(){}},setInterval(){},setTimeout(){},clearTimeout(){},AbortController,location:{origin:'local'},fetch(){throw Error('No network in this test')}};
}
vm.runInNewContext(read('glyphs.js')+read('station.js').replace('render();refresh();setInterval','render();setInterval')+`
ready=true;offline=false;busy=true;packages=['demo'];health={healthy:true};
for(const locale of [true,false]){
 en=locale;
 race={active:false,run:{}};
 check6={ticket:"test",checks:[{name:"sandbox",passed:true}]};go("new");assert(app.firstChild);
 confirm6();assert(dialog.open);dialog.close();
 race={active:true,run:{paper:full6,minutes:90,rows:[{model:'deepseek',state:'running',id:'abc'}]}};
 for(const p of Object.keys(titles)){go(p);assert(app.firstChild)}
 snap={sessions:[{session_id:'alpha',status:'active',sha:'x',state:'sealed',exec_calls:5,created_at:new Date().toISOString()}],batch:false,events:[{action:'submit.frozen',ts:new Date().toISOString(),session:'alpha'}],scores:[{session:'alpha',sha:'x',match:true,score:2,maximum:5}]};
 for(const p of Object.keys(titles)){go(p);assert(app.firstChild)}
 const tick=Date.parse('2026-12-14T13:04:30Z');
 assert(timing64({state:'running',step:'answering',commands:3,sent_at:'2026-12-14T13:00:00Z'},tick).includes('00:04:30'));
 assert(timing64({state:'done',sent_at:'2026-12-14T13:00:00Z',frozen_at:'2026-12-14T13:03:00Z'},tick).includes('00:03:00'));
 const failed={model:'deepseek',id:'abc',state:'failed',stage:'启动考生'};
 race={run:{paper:short6,minutes:30,rows:[failed]},brief:{batch:'demo',rows:[{id:'abc',model:'DeepSeek',result:'not_started',assessment:'未发题',files:0,submission:'operator',cause:'wsl_status',checks:{destroy_ok:true,residue_ok:true,cleanup_ok:true}}]}};
 go('live');assert.equal(outcome(failed),en?'Start failed':'未开考 · 启动失败');openExaminer();assert(dialog.open);dialog.close();
 const graded={model:'stub',grade:{passed_tasks:1,total_tasks:5,passed_test_inputs:2,total_test_inputs:6},duration_seconds:10};
 const skill={model:'test',grade:{profile:{A:18,B:10,C:8,D:9,E:2},unattempted:{A:0,B:0,C:0,D:0,E:0},score:47}};
 assert(profiles63({paper:mid63,rows:[skill,skill]}));assert.equal(profiles63({paper:mid63,rows:[failed]}),null);
 assert.equal(compare62({rows:[graded,failed]}),null);assert(compare62({rows:[graded,graded,failed]}));
 openExaminer({batch:'0011223344556677',paper:short6,rows:[graded,graded]});assert(dialog.open);dialog.close();
 sessionInfo(snap.sessions[0]);assert(dialog.open);dialog.close();theme()
}
`,context());
vm.runInNewContext(read('practice.js')+`
assert(main.innerHTML.includes('Qwen'));act('inspect:3');act('collect:3');act('seal:3');assert.equal(stats(run).actions,1);
act('end');act('finish');assert(run.ended);act('go:new');act('start');act('launch:start');
for(let n=0;n<4000;n++)tick(run);assert.equal(stats(run).submitted,5);assert(run.rows[3].start>0);
for(const p of names){go(p);assert(main.innerHTML.length>100)}
`,context());
console.log('PASS: station empty/active views, Chinese/English and offline practice');
