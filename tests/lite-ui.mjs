import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';

const read=ext=>readFileSync(new URL('../src/exam_console/static/models.'+ext,import.meta.url),'utf8');
class Item {
 value=''; textContent=''; children=[];
 append(...children){this.children.push(...children)}
 prepend(...children){this.children.unshift(...children)}
 replaceChildren(...children){this.children=children}
 focus(){}
 setAttribute(){}
 close(){this.open=false}
 showModal(){this.open=true}
}
const fields=Object.fromEntries([...read('html').matchAll(/\bid="([^"]+)"/g)].map(([,id])=>[id,new Item()]));
const requests=[];
const profile={name:'demo',id:'demo',base:'http://127.0.0.1:11434/v1',model:'fixture',provider:'local',
               effort:'default',output:4096,requests:12,tokens:200000,ready:true};
const ctx=vm.createContext({
 document:{getElementById:id=>fields[id],createElement:()=>new Item()},
 location:{pathname:'/lite'},setInterval:()=>{},
 fetch:async(path,opts)=>{
  requests.push([path,JSON.parse(opts.body)]);
  const payload=requests.length===1?{ok:true,profiles:[profile]}:
    {ok:true,model:'demo',result:{total:75,parts:[25,25,25,0],categories:['地点','时刻','份数','负责人'],paper:'D1-260415'}};
  return {ok:true,json:async()=>payload};
 }
});
vm.runInContext(read('js'),ctx);
assert.equal(fields.formal.hidden,true);
assert.equal(fields.back.hidden,true);
fields.code.value='fixture';
await fields.unlock.onclick();
fields.formal.onclick();
fields.seed.value='260415';
fields.quiz.value='desk';
fields.quiz.selectedOptions=[{text:'值班简报'}];
fields.quiz.onchange();
fields.send.onclick();
assert.equal(fields.confirm.open,true);
assert.ok(fields.summary.textContent.includes('值班简报'));
assert.equal(requests.length,1);
fields.accept.value='发送一次';
fields.go.onclick();
await new Promise(resolve=>setImmediate(resolve));
assert.deepEqual(requests.map(r=>r[0]),['/api/models','/api/models']);
assert.equal(requests[1][1].quiz,'desk');
assert.equal(requests[1][1].action,'quick');
assert.ok(fields.results.children[0].children[1].textContent.includes('负责人 0'));
assert.equal(fields.download.disabled,false);
console.log('PASS lite UI: unlock, select, confirm, single call, results, no sandbox');
