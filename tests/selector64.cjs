const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const code=fs.readFileSync(__dirname+'/harness/model-selector-probe.mjs','utf8');
const source=code.slice(code.indexOf('async function selectModel('),code.indexOf('const cdp = await attach()'));
const select=vm.runInNewContext(source+';selectModel',{modelId:'deepseek-flash',badge:'1214',effort:'High'});
async function check(text,id='deepseek-flash',version='1214',effort='High',count=1){
 const name='DeepSeek-V4.1-Flash 1214';
 let clicked=false;
 const item={getBoundingClientRect:()=>({width:200,height:30}),innerText:text,click(){clicked=true}};
 const trigger={getAttribute:()=> '选择模型，当前 DeepSeek-V4.1-Flash，推理等级 '+effort,
   querySelector:s=>s==='[data-tone]'?{innerText:version}:{getAttribute:()=>id}};
 const document={querySelectorAll:s=>s.includes('radio')?Array(count).fill(item):[trigger]};
 const run=s=>vm.runInNewContext(s,{document});
 await select({eval:run,waitFor:run},name);
 assert(clicked)
}
(async()=>{
 const label='1214 DeepSeek-V4.1-Flash';
 await check(label);await check('DeepSeek-V4.1-Flash 1214');
 for (const args of [[label,'other'],[label,undefined,'1017'],[label,undefined,undefined,'Low'],
  ['DeepSeek-V4-Pro'],[label,undefined,undefined,undefined,2]])await assert.rejects(check(...args));
 console.log('PASS selector: both badge orders, wrong ID/version/effort/name and duplicates')
})().catch(e=>{console.error(e);process.exitCode=1});