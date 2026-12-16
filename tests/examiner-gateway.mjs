// Isolated proctor plugin with synthetic reports only.
import { apply } from '../proctor-gateway/index.js';
import assert from 'node:assert/strict';
import { mkdirSync, writeFileSync, mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
const dir=mkdtempSync(join(tmpdir(),'eval-proctor-'));
try {
  const id='es6-1111111111111111', other='es6-2222222222222222';
  const cfg={projectDir:dir,sessions:[{id}]},tools={};
  mkdirSync(join(dir,'scripts'));
  writeFileSync(join(dir,'scripts','examctl.sh'),'');
  const out=join(dir,'reports','rc6','examiner');
  mkdirSync(out,{recursive:true});
  const write=(file,sid)=>writeFileSync(join(out,file+'.json'),JSON.stringify({schema:1,candidate:{id:sid,grade:null}}));
  apply({tools:{register:d=>tools[d.name]=d}},cfg);
  const review=tools.proctor_review.execute;
  assert.equal((await review({})).ok,false);
  write(id,id);write(other,other);
  assert.equal(JSON.parse((await review({})).text).candidate.id,id);
  assert.equal((await review({session:other})).ok,false);
  assert.equal((await review({session:'../'})).ok,false);
  write(id,other);
  assert.equal((await review({})).ok,false);
  console.log('PASS proctor_review session isolation and missing/mismatched records');
} finally {
  rmSync(dir,{recursive:true,force:true});
}
