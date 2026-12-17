'use strict';
const $=id=>document.getElementById(id);
const el=(tag,text,cls='')=>{const n=document.createElement(tag);n.textContent=text;n.className=cls;return n};
const bases={openai:'https://api.openai.com/v1',anthropic:'https://api.anthropic.com/v1',gemini:'https://generativelanguage.googleapis.com/v1beta',compatible:'',local:'http://127.0.0.1:11434/v1'};
let operator='',profiles=[],selected=[],formal=false,pending=null,ticket=null,rows=[],active=null,busy=false;
const liteOnly=location.pathname==='/lite';
if(liteOnly){
 $('formal').hidden=true;$('back').hidden=true;
 $('heading').textContent='轻量 API 考试';
 $('intro').textContent='保存模型 → 配置密钥 → 选卷确认。每场只提交一次文本请求，无需 Docker。';
}
$('quiz').onchange=()=>{
 $('quizHint').textContent=$('quiz').value==='desk'?'阅读交接记录，按最新通知提取地点、时刻、数量和负责人。每项 25 分。':'同卷号与离线网页通用。单次文本请求，自动评分，不使用工具。';
 reset()
};
function note(t,bad=false){$('notice').textContent=t;$('notice').className=bad?'bad':''}
async function post(data,route='models'){
 const r=await fetch('/api/'+route,{method:'POST',cache:'no-store',headers:{'Content-Type':'application/json','X-Exam-Console':'1'},body:JSON.stringify({...data,operator})});
 const x=await r.json();
 if(!r.ok||!x.ok)throw Error((x.error?.message||'操作未完成')+(x.usage?' 已预留请求 '+x.usage.requests+' 次，未自动重试。':''));
 return x
}
async function work(fn){
 if(busy)return;
 busy=true;note('正在处理，请勿重复提交。');
 $('desk').inert=true;
 try{await fn()}catch(e){note(e.message||'无法连接本机控制台，请先核对当前状态。',true)}
 finally{busy=false;$('desk').inert=false;plan()}
}
function picked(){return selected.map(id=>profiles.find(m=>m.id===id)).filter(Boolean)}
function snapshot(p){const {ready,...config}=p;return config}
function numbers(p){return p.requests+' 次 · '+p.tokens.toLocaleString()+' 用量 · '+p.output+' 单次输出'}
function describe(p){return p.name+' · '+p.model+' · '+p.effort+'\n'+p.base+'\n'+(formal?numbers(p):'仅 1 次 · 单次输出上限 '+p.output)}
function plan(){
 const list=picked();
 const allowed=list.length>0&&list.every(p=>p.ready)&&(formal?list.length<=5:list.length===1);
 $('plan').textContent=list.map(describe).join('\n\n')||'请先勾选模型。';
 $('send').disabled=busy||!!active||!allowed||(formal&&!ticket);
 $('check').disabled=busy||!!active||!allowed;
 $('connect').disabled=busy||!!active;
 $('send').textContent=formal?'核对配置并开考':'核对并发送一次';
}
function reset(){ticket=null;$('checks').replaceChildren();plan()}
function change(on){
 if(on&&liteOnly)return;
 formal=on;$('lite').setAttribute('aria-pressed',String(!on));$('formal').setAttribute('aria-pressed',String(on));
 $('quick').hidden=on;$('exam').hidden=!on;$('reports').hidden=on;reset();note('')
}
function btn(text,fn){const b=el('button',text);b.onclick=fn;return b}
function present(){
 const box=$('list');box.replaceChildren();
 if(!profiles.length)box.append(el('p','还没有模型。请先填写下方配置。'));
 for(const p of profiles){
  const d=el('div','','item'),top=el('label',''),toggle=el('input','');
  toggle.type='checkbox';toggle.checked=selected.includes(p.id);
  toggle.onchange=()=>{selected=selected.filter(k=>k!==p.id);if(toggle.checked)selected.push(p.id);reset()};
  top.append(toggle,el('b',p.name),el('small',p.ready?p.provider==='local'?'无需密钥':'密钥已配置':'待配置密钥',p.ready?'good':'bad'));
  const edit=el('div','','limits');edit.hidden=true;
  const fields={};
  for(const [k,label] of [['requests','请求上限'],['tokens','总用量上限'],['output','单次输出']]){
   const l=el('label',label),field=el('input','');field.type='number';field.value=p[k];fields[k]=field;l.append(field);edit.append(l)
  }
  edit.append(btn('保存限额',()=>work(async()=>{
   await post({action:'limits',id:p.id,...Object.fromEntries(Object.entries(fields).map(([k,v])=>[k,Number(v.value)]))});
   await refresh(p.id);note('限额已更新，正式考试需重新预检。')
  })));
  const bar=el('div','','bar');
  bar.append(btn('调整限额',()=>{edit.hidden=!edit.hidden;reset()}),btn('移除配置',()=>{if(confirm('从本机移除模型配置 '+p.name+'？'))work(async()=>{await post({action:'forget',id:p.id,confirm:p.name});await refresh()})}));
  d.append(top,el('small',p.model+' · '+p.provider+' · '+p.effort),el('small',p.base),el('small',numbers(p)),bar,edit);box.append(d)
 }
 reset()
}
async function refresh(id){
 const x=await post({action:'profiles'});
 profiles=x.profiles;
 selected=selected.filter(k=>profiles.some(p=>p.id===k));
 if(id)selected=[id];
 else if(!selected.length&&profiles.length===1)selected=[profiles[0].id];
 $('editor').open=!profiles.length;
 $('gate').hidden=true;$('desk').hidden=false;present();note('');
 await status()
}
function provider(){
 const k=$('provider').value;$('base').value=bases[k];$('effort').value='default';$('effort').disabled=!['compatible','openai'].includes(k);
 $('suffix').textContent=k==='local'?'仅允许 127.0.0.1 的 11434 或 1234 端口，路径 /v1。不发送密钥。':'自动附加 '+(k==='anthropic'?'/messages':k==='gemini'?'/models/模型ID:generateContent':'/chat/completions')+'。仅 HTTPS，不填密钥或查询参数。'
}
$('provider').onchange=provider;provider();
$('unlock').onclick=()=>work(async()=>{operator=$('code').value.trim();$('code').value='';await refresh()});
$('code').onkeydown=e=>{if(e.key==='Enter')$('unlock').click()};
$('lock').onclick=()=>location.reload();
$('refresh').onclick=()=>work(()=>refresh());
$('lite').onclick=()=>change(false);$('formal').onclick=()=>change(true);
for(const id of ['paper','minutes','seed'])$(id).oninput=reset;
$('save').onclick=()=>work(async()=>{
 const profile={requests:32,tokens:200000,output:4096};
 for(const k of ['name','model','provider','base','effort'])profile[k]=$(k).value.trim();
 const x=await post({action:'register',profile});
 $('name').value='';$('model').value='';await refresh(x.id);
 note(profile.provider==='local'?'已添加本地模型。请确认本机服务已经启动。':'模型已保存。请再打开启动考试.cmd，选 5 录入密钥，然后点击刷新。')
});
function config(){return {engine:'api',models:[...selected],expected:picked().map(snapshot),paper:$('paper').value,minutes:Number($('minutes').value)}}
$('connect').onclick=()=>work(async()=>{reset();await post({action:'service'},'race');note('沙箱服务已连接。请重新预检。')});
$('check').onclick=()=>work(async()=>{
 reset();const r=await post({...config(),action:'check'},'race');
 for(const c of r.checks)$('checks').append(el('div',(c.passed?'✓ ':'× ')+c.name+' '+c.hint,c.passed?'good':'bad'));
 ticket=r.ticket;note(ticket?'预检通过，尚未调用模型。请在五分钟内确认。':'请处理未通过的项目。',!ticket)
});
$('send').onclick=()=>{
 const list=picked();
 if(!formal&&!/^[1-9][0-9]{5}$/.test($('seed').value)){note('请先填写六位卷号，首位不能为零。',true);return}
 const phrase=formal?'开考':'发送一次';
 pending={formal,phrase,body:formal?{action:'start',...config(),ticket}:{action:'quick',id:list[0].id,expected:snapshot(list[0]),quiz:$('quiz').value,seed:$('seed').value}};
 $('dialogtitle').textContent=formal?'确认启动正式考试':'确认单次调用';
 $('summary').textContent=(formal?$('paper').value+' · 每场 '+$('minutes').value+' 分钟':$('quiz').selectedOptions[0].text+' · '+$('seed').value)+'\n\n'+list.map(describe).join('\n\n')+'\n\n请核对接收数据的地址。调用可能产生费用。';
 $('phrase').textContent='输入“'+phrase+'”确认';$('accept').value='';$('confirm').showModal();$('accept').focus()
};
$('cancel').onclick=()=>$('confirm').close();
$('go').onclick=()=>{
 const x=pending;if(!x||$('accept').value!==x.phrase){$('phrase').textContent='请输入完整的“'+x.phrase+'”再确认';$('accept').focus();return}
 pending=null;$('confirm').close();
 work(async()=>{
  reset();note(x.formal?'正在启动，请等待…':'已提交单次请求，请勿刷新…');
  const r=await post({...x.body,confirm:x.phrase},x.formal?'race':'models');
  if(x.formal){if(r.checks)throw Error('开考复检未通过，请重新预检。');note('批次已启动，停止时会先收卷。');await status();return}
  rows.push({quiz:x.body.quiz,model:r.model,model_id:x.body.expected.model,effort:x.body.expected.effort,...r.result,usage:r.usage});
  const d=el('div','','item');d.append(el('b',r.model+'　'+(x.body.quiz==='desk'?'值班简报':'夜班调度')+'　'+r.result.total+' / 100'),el('small',r.result.paper+' · '+r.result.parts.map((n,i)=>(r.result.categories||['筛选','排程','库存','规则'])[i]+' '+n).join(' · ')),el('small',usage(r.usage)));
  $('results').prepend(d);$('download').disabled=false;note('小测已评分。结果只保留在本页。')
 })
};
function usage(u){return u?'请求 '+u.requests+' 次 · 已报 Token '+u.reported+' · 估算 '+u.estimated_calls+' 次 · 计入用量 '+u.units:''}
$('download').onclick=()=>{
 const a=el('a','');a.href=URL.createObjectURL(new Blob([JSON.stringify(rows,null,2)],{type:'application/json'}));a.download='EvalStation-quick.json';a.click();setTimeout(()=>URL.revokeObjectURL(a.href),10000)
};
async function status(){
 if(liteOnly){plan();return}
 const r=await fetch('/api/race',{cache:'no-store'});if(!r.ok)throw Error('无法读取考场状态。');
 const x=await r.json();active=x.active?x.run.id:null;
 $('progress').hidden=!x.run.id;$('stop').disabled=!active||x.stopping||x.interrupted;
 $('live').replaceChildren();
 for(const item of x.brief.rows){
  const d=el('div','','item');d.append(el('b',item.model+' · '+({running:'进行中',waiting:'排队',done:'已结束',stopped:'已停止',interrupted:'已中断',failed:'未完成',skipped:'跳过'}[item.state]||item.state)),el('small',usage(item.usage)),el('small',item.hint||item.assessment||''));
  if(item.grade)d.append(el('strong',item.grade.passed_test_inputs+' / '+item.grade.total_test_inputs));
  $('live').append(d)
 }
 plan()
}
$('stop').onclick=()=>{if(active&&confirm('确认停止本批次并收卷？'))work(async()=>{await post({action:'stop',id:active},'race');note('已请求停止。请等清理完成。');await status()})};
setInterval(()=>{if(!$('desk').hidden&&!busy&&active)status().catch(()=>note('考场状态暂不可用，请勿重复开考。',true))},5000);
