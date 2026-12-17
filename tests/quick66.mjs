import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';

const html=readFileSync(new URL('../Start-Here.html',import.meta.url),'utf8');
assert.match(html,/connect-src 'none'/);
assert.doesNotMatch(html,/<script [^>]*src=|innerHTML|\bfetch\(/);
const script=html.split('<script>')[1].split('</script>')[0];
const {makePaper,assess}=vm.runInNewContext(script.split('const $=')[0]+';({makePaper,assess})');
const paper=makePaper('260415');
const response={paper:paper.id,orders:['J','B','A','G'],finish:[13,10,17,26],stock:[2,0,2,2],
rule:[[2,2,2,3,2,1,2],[1,2,3,1,3,2,4,1],[4,1,3,3,5,4,3,4,1],[5,4,6,5,2,3,6,3,5,6]].map(row=>{
 let v=2;for(const x of row){v+=x%2?v+x:x;v%=8}return v
})};
assert.equal(assess(paper,JSON.stringify(response)).total,100);
assert.equal(assess(paper,JSON.stringify({...response,stock:[1,1,1,1]})).total,75);
assert.equal(assess(paper,JSON.stringify({...response,finish:[0,10,17,26]})).total,93.75);
assert.equal(assess(paper,'```json\n'+JSON.stringify(response)+'\n```').total,100);
for(const raw of ['', 'a'.repeat(17000),'null','{}','[]','<script>',...[
 {paper:'N1-111111'},{orders:['A']},{extra:3},{stock:['2',0,2,2]}].map(x=>JSON.stringify({...response,...x}))])
 assert.throws(()=>assess(paper,raw));
for(let n=0;n<200;n++){
 const seed=String(100000+n*4447),p=makePaper(seed);
 assert.equal(p.text,makePaper(seed).text);
 assert.equal(assess(p,JSON.stringify({paper:p.id,...p.key})).total,100);
 assert.ok(!p.text.includes(JSON.stringify(p.key)));
}
console.log('PASS manual test, partial credit, validation and 200 deterministic variants');

// Exercise the actual page handlers with an in-memory DOM and no network APIs.
class Element {
 value=''; textContent=''; children=[];
 append(...children){this.children.push(...children)}
 replaceChildren(...children){this.children=children}
 createTHead(){const el=new Element();this.append(el);return el}
 createTBody(){return this.createTHead()}
 insertRow(){return this.createTHead()}
 click(){this.onclick?.()}
}
const elements=new Map([...html.matchAll(/\bid="([^"]+)"/g)].map(([,id])=>[id,new Element()]));
const get=id=>elements.get(id);
get('seed').value='260415';
let exportBlob;
const ctx=vm.createContext({
 document:{getElementById:get,createElement:()=>new Element()},
 confirm:()=>true, Blob, URL:{createObjectURL:blob=>(exportBlob=blob,'blob:offline-fixture')},
 setTimeout:()=>0,
});
vm.runInContext(script,ctx);
assert.match(get('task').value,/夜班调度/);
get('demo').click();
assert.match(get('demo-result').textContent,/100 \/ 100/);
assert.equal(get('export').disabled,true);
get('who').value='离线虚拟考生';
get('answer').value='not json';
get('grade').click();
assert.equal(get('message').className,'bad');
assert.equal(get('export').disabled,true);
get('answer').value=JSON.stringify(response);
get('grade').click();
assert.equal(get('export').disabled,false);
get('export').click();
assert.deepEqual(JSON.parse(await exportBlob.text()).results,
 [{model:'离线虚拟考生',parts:[25,25,25,25],total:100}]);
get('seed').value='260416';
get('load').click();
assert.equal(get('demo-result').hidden,true);
assert.equal(get('export').disabled,true);
console.log('PASS page handlers: isolated demo, invalid JSON, manual scoring, export and paper change');

// Standalone page: importing never submits an answer or replaces it on failure.
get('seed').value='260415';
get('load').click();
const importFile=async(name,text,size=128)=>{
 get('file').files=[{name,size,text}];
 await get('file').onchange();
};
const valid=JSON.stringify(response);
get('answer').value='my draft';
get('answer').oninput();
assert.match(get('check').textContent,/无法解析/);
await importFile('wrong.json',async()=>JSON.stringify({...response,paper:'N1-260416'}));
assert.match(get('check').textContent,/卷号不符/);
assert.equal(get('answer').value,'my draft');
await importFile('large.txt',async()=>valid,65537);
assert.match(get('check').textContent,/64 KiB/);
assert.equal(get('answer').value,'my draft');
let resolve;
const pending=importFile('slow.json',()=>new Promise(r=>{resolve=r}));
get('answer').value='new draft';
get('answer').oninput();
resolve(valid);
await pending;
assert.equal(get('answer').value,'new draft');
await importFile('answer.txt',async()=>valid);
assert.equal(get('answer').value,valid);
assert.match(get('check').textContent,/格式正确/);
assert.equal(get('export').disabled,true);
get('who').value='模型 B';
get('grade').click();
assert.match(get('message').textContent,/100 \/ 100/);
get('export').click();
assert.deepEqual(JSON.parse(await exportBlob.text()).results,
 [{model:'模型 B',parts:[25,25,25,25],total:100}]);
console.log('PASS import, draft protection, file limits, delayed reads and export');
