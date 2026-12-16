import assert from 'node:assert/strict';
import { zstdCompressSync } from 'node:zlib';
import { decodeFrames } from '../proctor-gateway/frames.js';
import {apply} from '../exam-gateway/index.js';
import {mkdirSync,readFileSync,mkdtempSync,rmSync,writeFileSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {join} from 'node:path';

const row = i=>JSON.stringify({index:i,msg:'验收'})+'\n';
const frames=Array.from({length:166},(_,i)=>zstdCompressSync(Buffer.from(row(i))));
const data=Buffer.concat(frames);
const decoded=decodeFrames(data);
assert.equal(decoded.frames,166);
assert.equal(decoded.text,frames.map((_,i)=>row(i)).join(''));
assert.equal(decodeFrames(data.subarray(0,-2)).partial,true);
assert.equal(decodeFrames(data.subarray(0,-2)).frames,165);
assert.throws(()=>decodeFrames(data,10));
assert.throws(()=>decodeFrames(Buffer.from('invalid')));
const magic=Buffer.from([40,181,47,253]);
const embedded=Buffer.concat([magic,Buffer.from([32,4,33,0,0]),magic,frames[0]]);
assert.equal(decodeFrames(embedded).frames,2);
const projectDir=mkdtempSync(join(tmpdir(),'exam-tools-'));
try{
 const sessionId='fixture-001';
 const dir=join(projectDir,'state/candidates',sessionId);
 mkdirSync(dir,{recursive:true});
 mkdirSync(join(projectDir,'scripts'));
 writeFileSync(join(projectDir,'scripts/examctl.sh'),'');
 const definitions=[];
 for (const failure of ['extra','unavailable']) {
 let inspect,unavailable=false;
 definitions.length=0;
 apply({on:(event,handler)=>{if(event==='agent/created')inspect=handler},
  tools:{register:def=>definitions.push(def),definitions:()=>{
    if (unavailable) throw new Error('read failed');
    return definitions;
  }}},
  {projectDir,sessionId,checkExamTools:true,exposeSubmit:true});
 function check(){inspect({agent:{}});return JSON.parse(readFileSync(join(dir,'exam-tools.json'),'utf8')).ok}
 assert.equal(check(),true);
 if (failure==='extra') definitions.push({name:'extra'});
 else unavailable=true;
 assert.equal(check(),false);
 if (failure==='extra') definitions.pop();
 unavailable=false;
 assert.equal(check(),false);
 }
}finally{rmSync(projectDir,{recursive:true,force:true})}
console.log('PASS 166 frames, embedded magic, truncated tail, output cap, five-tool inventory');
