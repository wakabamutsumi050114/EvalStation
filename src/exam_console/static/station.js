'use strict';
const $=id=>document.getElementById(id);
const app=$('workspace'), dialog=$('dlg');
function el(tag,cls,...children){
  const n=document.createElement(tag);
  if(cls)n.className=cls;
  for(const item of children.flat())if(item!=null)n.append(item);
  return n;
}
const div=(c,...x)=>el('div',c,...x),row=(...x)=>div('row',...x),small=x=>el('small','',x);
function icon(k){
  const ns='http://www.w3.org/2000/svg',s=document.createElementNS(ns,'svg'),p=document.createElementNS(ns,'path');
  s.setAttribute('viewBox','0 0 24 24');s.setAttribute('class','ic');s.setAttribute('aria-hidden','true');
  p.setAttribute('d',paths[k]);s.append(p);return s;
}
function btn(label,fn,k,cls='',title){
  const b=el('button',cls,k?icon(k):null,label);b.type='button';b.onclick=fn;
  if(title){b.title=title;b.setAttribute('aria-label',title)}
  return b;
}
function link(text,href,cls='button'){
  const a=el('a',cls,text);a.href=href;return a;
}
const badge=(s,c='')=>el('span','badge '+c,el('i','dot'),s);
const panel=(...x)=>el('section','panel',...x), box=(...x)=>el('section','panel pad',...x);
const bar=(title,...x)=>div('spread bar',el('h2','',title),...x);
const pair=(k,v)=>div('pair',el('span','',k),el('b','',v));
const titles={home:['概览','Overview'],new:['考试准备','New exam'],live:['实时考场','Live monitor'],history:['成绩报告','Results'],settings:['设置','Settings']};
function read(k,d){try{return localStorage.getItem('es.real.'+k)??d}catch{return d}}
function save(k,v){try{localStorage.setItem('es.real.'+k,v)}catch{}}
let en=read('lang','zh')==='en',dark=read('theme','light')==='dark',page='new',focus=false,busy=false,offline=true,ready=false,updated='',viewAll=false;
let snap={sessions:[],events:[],scores:[],batch:false},health=null,batch=null,packages=[],filter='all';
const T=(z,e)=>en?e:z;
const draft={package:'',count:2,minutes:30,model:'',ref:''};
const int=v=>Number.isFinite(v)?v.toLocaleString():'—';
function clock(s){if(!Number.isFinite(s))return '—';s=Math.max(0,Math.floor(s));return [Math.floor(s/3600),Math.floor(s/60)%60,s%60].map(x=>String(x).padStart(2,'0')).join(':')}
function stamp(t){const d=new Date(t);return t&&Number.isFinite(+d)?d.toLocaleString(en?'en-GB':'zh-CN',{hour12:false}):'—'}
function title(t,sub,...buttons){return div('spread heading',div('',el('h1','',t),div('sub',sub)),div('actions',...buttons))}
function metrics(arr){return div('panel metrics',arr.map(([k,l,n,u])=>div('metric',row(icon(k),l),el('strong','',String(n)),small(u))))}
function grid(head,rows){
  return div('scroll',el('table','',el('thead','',el('tr','',head.map(h=>el('th','',h)))),el('tbody','',rows.map(r=>el('tr','',r.map(c=>el('td','',c)))))));
}
function empty(k,t,p,...a){return div('empty',icon(k),el('h2','',t),p,div('actions',...a))}
function select(opts,value,fn,label){
  const s=el('select','pick');s.setAttribute('aria-label',label);
  for(const [v,l] of opts){const o=el('option','',l);o.value=v;s.append(o)}
  s.value=String(value);s.onchange=()=>fn(s.value);return s
}
function show(t,body,...a){
  const close=()=>dialog.close();dialog.replaceChildren(div('spread',el('h2','',t),btn('',close,'close','flat',T('关闭','Close'))),el('section','',body),div('actions',btn(T('关闭','Close'),close),...a));
  if(!dialog.open)dialog.showModal()
}
function fail(err){show(T('操作未完成','Action incomplete'),div('note caution',String(err.message).slice(0,130),el('p','',T('查看原操作台诊断详情。','See the classic console for diagnostics.'))),link(T('原操作台','Classic console'),'/'))}
async function api(route,data){
 const ac=new AbortController(),timeout=setTimeout(()=>ac.abort(),route==='race'?165000:16000);
 try{
  const res=await fetch('/api/'+route,{method:data?'POST':'GET',cache:'no-store',signal:ac.signal,headers:{'X-Exam-Console':'1','Content-Type':'application/json'},body:data?JSON.stringify(data):undefined});
  const obj=await res.json();
  if(!res.ok||obj.ok===false)throw Error(obj.error?.message||obj.error?.code||'HTTP '+res.status);
  return obj
 }finally{clearTimeout(timeout)}
}
function download(name,obj){const a=link('',URL.createObjectURL(new Blob([JSON.stringify(obj,null,2)],{type:'application/json'})));a.download=name;a.click();setTimeout(()=>URL.revokeObjectURL(a.href),3000)}
function go(k){page=k;document.body.classList.remove('menu');window.scrollTo(0,0);render();if(ready&&!busy&&['home','settings'].includes(k))refresh()}
function theme(){dark=!dark;save('theme',dark?'dark':'light');render()}
function language(){en=!en;save('lang',en?'en':'zh');render()}
function shell(){
 document.body.classList.toggle('dark',dark);document.body.classList.toggle('focus',focus);document.documentElement.lang=en?'en':'zh-CN';
 const logo=el('strong','logo',el('img','sidebarlogo'),'EvalStation');logo.firstChild.src='/mark.svg';logo.firstChild.alt='';
 $('side').replaceChildren(logo,div('caption',T('工作区','Workspace')),...Object.keys(titles).slice(0,4).map(k=>btn(T(...titles[k]),()=>go(k),k,page===k?'on':'')),link(T('独立 API ↗','API models ↗'),'/models',''),div('grow'),link(T('免费模拟演练 ↗','Free practice ↗'),'/practice',''),link(T('原操作台 ↗','Classic console ↗'),'/',''),btn(T(...titles.settings),()=>go('settings'),'settings',page==='settings'?'on':''),el('footer','',row(icon('shield'),T('本机工作区','Local workspace')),div('mono','v0.1.0-beta.1  /  EvalStation')));
 $('top').replaceChildren(row(btn('',()=>document.body.classList.toggle('menu'),'menu','mobile flat','Menu'),el('span','mut crumb','EvalStation  /'),el('b','',T(...titles[page]))),div('actions',badge(!ready?T('正在连接','Connecting'):offline?T('数据中断','Offline'):T('本地控制台','Local console'),!ready?'neutral':offline?'caution':'ok'),btn(en?'中文':'EN',language,null,'flat'),btn('',theme,dark?'sun':'moon','flat',T('切换主题','Theme')),btn('',()=>{focus=!focus;render()},focus?'close':'expand','flat',T('专注模式','Focus mode'))));
}
function warnings(){
 const a=$('alerts');a.replaceChildren();
 if(!ready)return;
 if(offline)a.append(div('note caution',T('连接中断，已停止更新。下方仅为上次快照。','Offline. Showing last snapshot only.'),btn(T('重试','Retry'),()=>refresh(),null,'tiny')));
 else if(page==='new'||race?.active||page==='history'||page==='live')return;
 else if(health&&!health.healthy)a.append(div('note caution',T('常规探测未连上沙箱，请在考试准备页运行正式预检。','Run preflight on the New exam page to check the sandbox.')));
 else if(!batch||batch.batch_error)a.append(div('note caution',T('批次状态未能读取。','Batch status unavailable.')));
}
const practice=()=>link(T('免费演练','Practice'),'/practice');
const setupBtn=()=>btn(T('新建考试','New exam'),()=>go('new'),'plus','main');
const reload=()=>btn(T('刷新','Refresh'),()=>refresh(),'history');
const current=()=>snap.sessions.filter(s=>!s.destroyed_at&&s.status!=='destroyed');
function status(s){if(s.operator)return badge(T('系统封存','System seal'),'neutral');return s.state==='sealed'?badge(T('已封存','Sealed'),'ok'):s.state==='draft'?badge(T('草稿','Draft'),'caution'):badge(T('无记录','No record'),'neutral')}
const peer=s=>batch?.batch?.sessions?.find(m=>m.id===s.session_id);
function remaining(s){const raw=peer(s)?.remaining_seconds;return s.deadline?clock((Date.parse(s.deadline)-Date.now())/1000):clock(raw)}
function sessionInfo(s){
 const c=peer(s),b=div('',pair(T('场次状态','Status'),s.status||'—'),pair(T('模型','Model'),s.model||'—'),pair(T('创建时间','Created'),stamp(s.created_at)),pair(T('考生进程','Candidate'),c?.candidate_alive==null?'—':c.candidate_alive?T('在线','Online'):T('离线','Offline')),pair(T('命令执行次数','Commands'),int(s.exec_calls)),pair(T('执行用时','Exec time'),clock(s.exec_seconds)),pair(T('答卷文件','Files'),int(s.count)),pair(T('交卷状态','Submission'),status(s)));
 if(s.sha)b.append(small('SHA-256'),div('code',s.sha));
 let actions=[];
 if(s.sha&&!snap.batch&&!race?.active&&!offline)actions.push(btn(T('核验封存','Verify seal'),async()=>{
  try{const r=await api('sessions/'+encodeURIComponent(s.session_id)+'/verify-answers',{});if(!r.sealed||!r.ok||r.submission_sha256!==s.sha)throw Error('SEAL_MISMATCH');show(T('封存核验通过','Seal verified'),div('code',s.sha))}
  catch(e){fail(e)}
 },'shield','main'));
 if(snap.batch)b.append(div('note neutral',T('批次进行中。收卷后再核验单场答卷。','Verify individual seals after batch collection.')));
 show(s.session_id,b,...actions);
}
function sessionGrid(list){
 if(!list.length)return race?.active?empty('models',T('正在处理本批考试','Processing this run'),T('上方显示当前阶段。','See progress above.')):empty('models',T('当前没有考生','No active candidates'),T('可开始一场正式考试，或先免费演练。','Start an exam or try free practice.'),practice(),setupBtn());
 return grid([T('考生 / 场次','Candidate / session'),T('状态','Status'),T('执行次数','Commands'),T('剩余','Time left'),T('答卷','Answer'),''],list.map(s=>[
 div('',el('b','',s.model||s.session_id),s.model?div('mono mut',s.session_id):small(stamp(s.created_at))),
 badge(s.status||'—',s.status==='active'?'ok':'neutral'),int(s.exec_calls),el('span','mono',remaining(s)),status(s),btn('',()=>sessionInfo(s),'next','flat',T('查看详情','Inspect'))]));
}
function feed(){
 const items=snap.events.filter(e=>filter==='all'||(filter==='submit'?/submit|export/.test(e.action):/fail|error|deny|cut|timeout/.test(e.action)));
 return panel(bar(T('监考事件','Event log'),select([['all',T('全部','All')],['submit',T('收卷','Submission')],['warning',T('异常','Warnings')]],filter,v=>{filter=v;render()},'Filter')),div('feed events',items.length?items.map(e=>div('event '+(/fail|error|deny|cut/.test(e.action)?'warn':/frozen|ok/.test(e.action)?'good':''),el('time','',stamp(e.ts)),el('b','',e.action),div('mut',e.session))):div('empty',T('暂无匹配事件','No events'))),div('footer',T('最近 80 条审计事件 · 仅显示摘要','Last 80 events · Summary only')))
}
function activity(){
 const step=60000,now=Math.floor(Date.now()/step),v=Array(15).fill(0);
 for(const e of snap.events){const i=14-now+Math.floor(Date.parse(e.ts)/step);if(i>=0&&i<15)v[i]++}
 const max=Math.max(1,...v),ns='http://www.w3.org/2000/svg',svg=document.createElementNS(ns,'svg');svg.setAttribute('viewBox','0 0 600 120');svg.setAttribute('preserveAspectRatio','none');
 v.forEach((x,i)=>{const rect=document.createElementNS(ns,'rect'),txt=document.createElementNS(ns,'text');for(const [k,y] of Object.entries({x:40*i+6,y:96-x/max*85,width:28,height:Math.max(1,x/max*85),rx:3}))rect.setAttribute(k,y);
 const tip=document.createElementNS(ns,'title');tip.textContent=x+' '+T('条','events');rect.append(tip);svg.append(rect);if(i%2===0){txt.setAttribute('x',40*i+20);txt.setAttribute('y',114);txt.setAttribute('text-anchor','middle');txt.textContent=new Date((now+i-14)*step).toTimeString().slice(0,5);svg.append(txt)}});
 return panel(bar(T('审计活动','Audit activity'),small(T('最近 80 条中的每分钟事件','Per minute · last 80 events'))),div('chart',svg))
}
function live(){
 const active=current(),items=viewAll?snap.sessions:active;
 return div('',title(T('实时考场','Live monitor'),T('数据更新时间 ','Updated ')+(updated||'—')+' · '+T('每 10 秒刷新','10 s refresh'),reload(),link(T('批次管理 ↗','Manage batch ↗'),'/')),racePanel(),metrics([['models',T('活动场次','Active'),active.length,T('个会话','sessions')],['shield',T('考生交卷','Submissions'),snap.sessions.filter(s=>s.sha&&!s.operator).length,T('份','records')],['list',T('执行次数','Commands'),active.reduce((n,s)=>n+(s.exec_calls||0),0),T('活动场次','active')],['clock',T('可用内存','Free memory'),Number.isFinite(batch?.sys?.free_mb)?(batch.sys.free_mb/1024).toFixed(1):'—','GiB']]),div('split',div('stack',panel(bar(T('考生状态','Candidates'),btn(viewAll?T('仅活动','Active only'):T('含已结束','Show all'),()=>{viewAll=!viewAll;render()},null,'tiny')),sessionGrid(items),div('footer',T('剩余时间优先使用考试截止时间，其次显示沙箱剩余时间。未上报的字段显示为 —。','Exam deadline, falling back to sandbox time. Missing values show —.'))),activity()),feed()))
}
function healthPanel(){
 return box(el('h2','',T('环境检查','Environment')),pair(T('控制台','Console'),offline?'—':badge(T('在线','Online'),'ok')),pair('OpenSandbox',!health?'—':health.healthy?badge(T('已就绪','Ready'),'ok'):badge(T('未就绪','Unavailable'),'caution')),pair(T('运行批次','Batch'),(race?.active||snap.batch)?T('进行中','Active'):T('空闲','Idle')),pair(T('可用题包','Packages'),packages.length),pair(T('Windows 互通','Win interop'),batch?.sys?.interop==null?'—':batch.sys.interop?T('正常','Ready'):T('不可用','Unavailable')),div('rule'),link(T('打开原操作台 ↗','Classic console ↗'),'/','button wide'),div('footnote',T('凭据与访问权限由原考场管理。','The original console manages credentials.')))
}
function home(){return div('',title(T('工作区概览','Overview'),T('本地考试与评测 · 上次同步 ','Local exams · Last sync ')+(updated||'—'),practice(),setupBtn()),
 metrics([['models',T('活动场次','Active'),current().length,T('当前','now')],['history',T('场次总数','Sessions'),snap.sessions.length,T('累计','total')],['tokens',T('本地题包','Packages'),packages.length,T('个','available')],['chart',T('评分报告','Grade reports'),snap.scores.length,T('份','records')]]),
 div('split',div('stack',panel(bar(T('最近场次','Recent sessions'),btn(T('实时考场','Live monitor'),()=>go('live'),'live','link')),sessionGrid(snap.sessions.slice(0,5))),activity()),div('stack',healthPanel(),box(el('h2','',T('首次使用','Getting started')),div('sub',T('免费演练使用独立的模拟数据，不创建沙箱，不调用模型。','Isolated practice data. No sandbox or model calls.')),div('space'),practice()))))}
const models6={deepseek:'DeepSeek-V4.1-Flash · 1017 (Qwen)',step5:'Step 5 Preview',qwen4:'Qwen4-Max',qwen38:'Qwen3.8-Flash',kimi31:'Kimi K3.1 Pro'};
const mid63='MIDNIGHT-01',full6='ARC-AGI-2-PUBLIC',short6='ARC-AGI-2-SMOKE-5';
const cfg6={paper:mid63,minutes:60,models:['deepseek']};
let firstLoad6=true,race=null,check6=null,pending6='',info6='';
function evidenceFor(r){return race?.brief?.rows.find(x=>x.id===r.id)}
function outcome(r){
 const e=evidenceFor(r);
 if(e?.state==='interrupted')return T('进度待核对','Check progress');
 if(e?.result==='not_started')return T('未开考 · 启动失败','Start failed');
 if(e?.result==='no_submission')return T('未收到主动交卷','No submission');
 if(r.state==='done'&&!r.grade)return T('成绩待核对','Check grade');
 const phases={creating:['创建沙箱','Creating sandbox'],importing:['导入试卷','Importing'],checking:['检查沙箱','Checking sandbox'],launching:['启动考生','Launching'],selecting:['选择模型','Selecting model'],sending:['正在发题','Sending paper'],answering:['已发题 · 等待交卷','Awaiting submission'],collecting:['正在收卷','Collecting'],verifying:['验卷','Verifying'],grading:['评分','Grading'],cleaning:['清理考场','Cleaning up']};
 if(r.state==='running'&&phases[e?.step])return T(...phases[e.step]);
 return T(...({waiting:['排队中','Queued'],running:['准备中','Preparing'],done:['已出分','Graded'],failed:['流程异常 · 无成绩','Incomplete · No grade'],stopped:['已中止','Stopped'],skipped:['已取消','Skipped']}[r.state]||['未知','Unknown']))
}
const skills63=[['规律辨识','Induction'],['数据工程','Data'],['反例测试','QA'],['资源调度','Planning'],['证据判断','Evidence']];
function profiles63(b){
 const rows=b?.rows?.filter(x=>x.grade?.profile)||[];
 if(!rows.length)return null;
 const axes=[...'ABCDE'];
 return div('skills63',el('h2','',T('分工参考','Role comparison')),grid([T('模型','Model'),...skills63.map(x=>T(...x)),T('总分','Total')],rows.map(e=>[e.model,...axes.map(k=>{
 const n=e.grade.profile[k],missing=e.grade.unattempted[k];
 const box=div('skill63',el('b','',n+' / 20'),missing?small(T('空 ','Blank ')+missing):null);
 if(n>=16&&rows.every(x=>n>=x.grade.profile[k]))box.classList.toggle('top63',true);
 return box
 }),el('b','',e.grade.score+' / 100')])),small(T('绿色标出同批单项最高且至少 16 分的成绩，含并列。空项影响得分，建议换题复核后再定主责。','Green marks cohort leaders at 16/20 or above. Retest before assigning roles.')))
}
function reviewText(e){
 if(!en)return e.assessment;
 if(e.grade?.profile)return 'Score '+e.grade.score+'/100, '+e.grade.passed_tasks+' fully correct items. Single-run evidence only.';
 if(e.grade)return 'Verified self-submission. '+e.grade.passed_tasks+' / '+e.grade.total_tasks+' tasks passed. Public paper only.';
 return e.result==='not_started'?'No model selected or paper sent. No performance judgement.':e.result==='no_submission'?'Paper sent. No confirmed self-submission.':'No verified grade. No performance judgement.'
}
const labels62={
 papers:['三套试卷与专用评分器','Papers and host grader'],launch:['考生启动与 WSL 警告处理','Launcher and WSL warning handling'],
 isolation:['单份凭据隔离与日志遮盖','Credential isolation and log masking'],submission:['模拟交卷、冻结与验卷','Submission and seal verification'],
 score:['按题和测试输入评分','Task and test input grading'],integrity:['识别被改动的答卷','Modified submission detection'],scratch:['临时目录','Temporary folder']
};
let offlineCheck62=null;
async function offline62(){
 if(pending6||race?.active)return;
 pending6='offline';render();
 show(T('离线自检','Offline check'),div('note neutral',T('正在用临时凭据和模拟考生检查启动与评分流程。不会给真实模型发题。','Checking the launcher and grading using synthetic data. No model requests.')));
 try{
  const result=await api('race',{action:'offline'});offlineCheck62=result;
  show(T('离线自检','Offline check'),div('stack',row(badge(result.passed?T('六项通过','All six passed'):T('有项目需处理','Needs attention'),result.passed?'ok':'caution'),small(result.seconds+' s')),
    div('',result.checks.map(x=>div('',pair(T(...labels62[x.code]),badge(x.passed?T('通过','Passed'):T('失败','Failed'),x.passed?'ok':'caution')),x.hint?div('sub',x.hint):null))),
    div('note neutral',T('自检只使用临时数据。实际开考前仍需检查考试环境。此处没有连接真实 DSH、浏览器、沙箱或模型。','Temporary data only. No real DSH, browser, sandbox or model. Run the environment check before starting.'))),
    btn(T('导出自检结果','Export checks'),()=>download('EvalStation-offline.json',result),'download'))
 }catch(e){fail(e)}
 finally{pending6='';render()}
}
async function archives62(){
 try{
  const history=await api('examiner/history');
  const entries=history.batches.map(x=>[stamp(x.ended),x.paper,x.count,btn(T('查看简报','Open'),async()=>{
    try{const report=await api('examiner/'+x.batch);if(report.batch!==x.batch)throw Error('Batch mismatch');openExaminer(report)}
    catch(e){fail(e)}
  },'next','tiny')]);
  show(T('历史批次','Past runs'),entries.length?grid([T('结束时间','Ended'),T('试卷','Paper'),T('考生','Models'),''],entries):
    div('note neutral',T('本目录还没有 v0.1.0-beta.1 的已结束批次。首场结束后会自动归档。','No completed v0.1.0-beta.1 runs in this directory yet.')))
 }catch(e){fail(e)}
}
function compare62(b){
 if(b.paper===mid63)return profiles63(b);
 const valid=b.rows.filter(e=>e.grade);
 if(valid.length<2)return null;
 const ordered=valid.slice().sort((a,c)=>c.grade.passed_tasks-a.grade.passed_tasks||c.grade.passed_test_inputs-a.grade.passed_test_inputs);
 return div('stack',el('h2','',T('同批成绩对照','Same-run comparison')),
 grid([T('考生','Model'),T('整题','Tasks'),T('输入','Inputs'),T('场次用时','Total time')],
 ordered.map(e=>[e.model,e.grade.passed_tasks+'/'+e.grade.total_tasks,e.grade.passed_test_inputs+'/'+e.grade.total_test_inputs,clock(e.duration_seconds)])),
 small(T('仅含已核验的同批成绩。场次用时含启动和清理，不代表模型推理速度。','Verified sessions only. Session time includes setup and cleanup.')))
}
function openExaminer(report){
 const b=report?.rows?report:race.brief;
 if(!b?.rows?.length)return;
 const hint=T('把下方指令交给能访问本机的 DSH。它只读取这批简报。需要它再次查看进度时，请让它重新读取。','Give this request to a local DSH and ask it to refresh for updates.');
 const prompt=(b.paper===mid63?T('本卷 A 规律辨识、B 数据工程、C 反例测试、D 资源调度、E 证据判断，每项 20 分。先比较每一项的表现和空题，再分别推荐主力、复核和待验证岗位。保留并列，不要仅按总分排名。','Compare the five profile scores and missing counts. Recommend trial assignments only. '):'')+T('请作为考官，只读取本机的 ','As examiner, read only ')+location.origin+'/api/examiner/'+b.batch+T(' 返回的 JSON，核对批次 ',' and verify batch ')+b.batch+T('。若批次不符请停止。逐模型报告进度、交卷与清理状态。仅依据 grade 非空的成绩评价本卷表现，区分结果不符、缺答和格式问题。未开考、超时与系统故障单列，不计零分。命令耗时不代表思考时间。不要读取其他文件、密钥、考生对话或答案，也不要操作考场。',' before proceeding. Report progress and review only verified grades. Separate technical failures. Do not infer reasoning, read other files or control the exam.');
 const copy=btn(T('复制考官指令','Copy instructions'),async()=>{try{await navigator.clipboard.writeText(prompt);copy.textContent=T('已复制','Copied')}catch{copy.textContent=T('请选中上方文字复制','Select the text to copy')}},null,'main');
 show(T('考官简报','Examiner brief'),div('stack',div('sub',T('本机记录自动汇总，每次打开读取最新快照。评语按规则生成，没有自动调用第二个模型。','Local snapshot. Rule-based notes. No extra model requests.')),small(stamp(b.ended||b.updated)+' · '+b.paper+' · '+b.batch),compare62(b),
 b.rows.map(e=>div('brief61',el('b','',e.model),div('',reviewText(e)),e.hint?div('sub',e.hint):null,pair(T('沙箱命令数','Commands'),int(e.commands)),pair(T('命令累计耗时','Command time'),e.command_seconds==null?'—':e.command_seconds+' s'),pair(T('场次总耗时','Session time'),e.duration_seconds==null?'—':clock(e.duration_seconds)),pair(T('提交来源','Submitted by'),e.submission==='operator'?T('系统收尾','System'):e.submission==='candidate'?T('考生','Candidate'):'—'))),
 div('sub',hint),div('code prompt61',prompt),small(T('简报不含密钥、答案、对话正文或原始日志。无法据此推算费用或模型思考过程。','No keys, answers, conversations or raw logs. No billing or reasoning estimates.'))),
 btn(T('导出 JSON','Export JSON'),()=>download('examiner-'+b.batch+'.json',b),'download'),copy)
}
function timing64(e,now=Date.now()){
 if(!e)return '';
 const age=(from,to=now)=>clock(Math.max(0,(to-Date.parse(from))/1000));
 if(e.frozen_at&&e.sent_at&&Date.parse(e.frozen_at)>=Date.parse(e.sent_at))
  return T('发题至封存 ','Dispatch to seal ')+age(e.sent_at,Date.parse(e.frozen_at));
 if(e.state!=='running')return '';
 if(e.step==='answering'&&e.sent_at){
  const list=[T('已用 ','Elapsed ')+age(e.sent_at),T('执行 ','Commands ')+(e.commands??'—')];
  if(e.sandbox_updated)list.push(T('沙箱更新于 ','Sandbox updated ')+age(e.sandbox_updated)+T(' 前',' ago'));
  return list.join(' · ')
 }
 return e.stage_since?T('本阶段 ','Stage time ')+age(e.stage_since):'';
}
function racePanel(){
 if(!race?.run?.rows)return null;
 const job=race.run;
  const halt=()=>show(T('停止本批考试？','Stop this run?'),div('note caution',T('停止后续场次，当前考生进入收卷和清理流程。已发出的请求仍可能计费，未主动提交的答卷不计正式成绩。','Skip remaining models and request cleanup. Pending calls may be billed. Forced submissions do not count.')),btn(T('停止并收卷','Stop and collect'),()=>{dialog.close();operate6('stop',{id:job.id})},null,'main'));
 const problem=job.rows.find(r=>['failed','stopped'].includes(r.state)),e=problem&&evidenceFor(problem);
 const cleaned=e?.checks?.destroy_ok&&e.checks.residue_ok&&e.checks.cleanup_ok;
 const note=race.interrupted?T('上次运行中断，请先核对原窗口和沙箱，不会自动续考。','Review the original window and sandbox before restarting.'):
 problem?[(e?.cause==='wsl_status'?T('启动考生时，PowerShell 将 WSL 的状态检查警告当成错误。','A WSL diagnostic interrupted launch.'):''),e?reviewText(e):T('此场没有正式成绩。','No official grade.'),e?.hint||'',e?.submission==='operator'&&e.files===0?T('系统收尾封存了空卷。','The system sealed an empty record.'):'',cleaned?T('沙箱已销毁，残留检查与清理完成。','Cleanup verified.'):T('请核对清理记录。','Check cleanup records.'),job.rows.some(r=>r.state==='skipped')?T('后续场次已取消。','Remaining sessions skipped.'):''].filter(Boolean).join(' '):
 job.paper===mid63?T('全对项按 60 项统计。总分包含部分得分。考官简报可以查看五项分工建议。','60 items with partial credit. See the examiner brief for skill scores.'):T('整题和测试输入分别计分。破折号表示暂无数据，不计作零分。','Tasks and test inputs are counted separately. A dash means no data.');
 return panel(bar(job.paper+' · '+job.minutes+' min',div('actions',race.brief?.rows.length?btn(T('考官简报','Examiner brief'),openExaminer,'list','tiny'):null,race.interrupted?badge(T('需核对','Inspect'),'caution'):race.active?(race.stopping?badge(T('正在收卷','Stopping'),'caution'):btn(T('停止本批','Stop run'),halt)):badge(problem?T('本批已中止','Run halted'):T('本批已结束','Run ended'),problem?'caution':'ok'))),
 grid([T('模型','Model'),T('考试进度','Exam progress'),T('剩余时间','Remaining'),job.paper===mid63?T('全对项','Correct'):T('通过题数','Tasks'),job.paper===mid63?T('总分','Score'):T('通过输入','Inputs'),T('场次','Session')],job.rows.map(r=>[models6[r.model]||r.label||r.model,div('',badge(outcome(r),r.grade?'ok':r.state==='failed'?'caution':''),div('sub',timing64(evidenceFor(r))),r.stage?div('sub',T('发生环节 · ','Stage · ')+r.stage):null),r.deadline?clock((Date.parse(r.deadline)-Date.now())/1000):'—',r.grade?r.grade.passed_tasks+' / '+r.grade.total_tasks:'—',r.grade?r.grade.passed_test_inputs+' / '+r.grade.total_test_inputs:'—',el('span','mono',r.id)])),
 job.paper===mid63?profiles63(race.brief):null,
 div('footer'+(problem?' incident61':''),note,job.archive_failed?div('sub',T('历史批次保存失败，请及时导出本批简报。','Archive failed. Export this brief now.')):null))
}
async function operate6(action,extra={}){
 if(pending6)return;
 pending6=action;info6='';
 const request={action,...cfg6,...extra};
 if(action!=='stop')check6=null;
 render();
 try{
  const r=await api('race',request);
  if(r.checks)check6=r;
  else if(action==='service')info6=T('沙箱已连接，请重新预检。','Connected. Run preflight again.');
  else{race=r;page='live'}
 }catch(e){info6=e.message;show(T('请检查当前状态','Check current status'),div('note caution',e.message),btn(T('刷新考场','Refresh'),()=>{dialog.close();refresh()}))}
 finally{pending6='';render()}
}
function confirm6(){
 const input=el('input','pick');input.placeholder='开考';input.autocomplete='off';
 const ticket=check6.ticket;
 const b=btn(T('确认并开考','Start real exam'),()=>{if(input.value==='开考'){dialog.close();operate6('start',{confirm:input.value,ticket})}},null,'main');
 b.disabled=true;input.oninput=()=>b.disabled=input.value!=='开考';
 show(T('确认使用模型额度','Confirm model use'),div('stack',el('b','',cfg6.paper+' · '+cfg6.minutes+' min × '+cfg6.models.length),div('sub',cfg6.models.map(k=>models6[k]).join(' → ')),div('note caution',T('将发送真实模型请求。限时不限制金额，开考后请保留启动窗口。','Real model requests. Time limits do not cap spending. Keep the launcher open.')),el('label','field',T('输入“开考”确认','Type 开考 to confirm'),input)),b)
}
function setup(){
 const testBtn=btn(pending6==='offline'?T('自检中…','Checking…'):T('离线自检','Offline check'),offline62,'shield');
 testBtn.disabled=!!pending6||offline||!race||race.active;
 const h=title(T('正式考试','Real exam'),T('选择试卷和考生，检查环境后再确认开考。','Select a paper and candidates. Check setup, then confirm.'),testBtn,practice());
 if(!race)return div('stack',h,box(div('note caution',T('未连接 v0.1.0-beta.1。请解压后双击 Start-EvalStation.cmd，打开 18129 端口。','Launch v0.1.0-beta.1 using Start-EvalStation.cmd on port 18129.'),reload())));
 if(race.active)return div('stack',h,racePanel(),btn(T('查看考场','Monitor'),()=>go('live'),'live','main'));
 const adjust=fn=>v=>{fn(v);check6=null;info6='';render()};
 const paper=select([[mid63,T('零点放映室 · 分工诊断','Midnight · Skills')],[full6,T('正式卷 · 120 题 / 167 个输入','Full · 120 tasks / 167 inputs')],[short6,T('小样本 · 5 题 / 6 个输入','Short · 5 tasks / 6 inputs')]],cfg6.paper,adjust(v=>{cfg6.paper=v;cfg6.minutes=v===mid63?60:v===full6?90:30}),'Paper');
 const limit=select([5,15,20,30,45,60,90,105,120].map(v=>[v,v+T(' 分钟',' min')]),cfg6.minutes,adjust(v=>cfg6.minutes=Number(v)),'Limit');
 const choices=Object.entries(models6).map(([key,name])=>{
  const c=el('input','');c.type='checkbox';c.checked=cfg6.models.includes(key);
  c.onchange=adjust(()=>cfg6.models=c.checked?[...cfg6.models,key]:cfg6.models.filter(x=>x!==key));
  return el('label','choice6',c,name,small(c.checked?'#'+(cfg6.models.indexOf(key)+1):''))
 });
 const fields=el('fieldset','fields6',el('h2','',T('01　试卷与限时','01　Paper and timing')),div('form',el('label','field',T('试卷','Paper'),paper),el('label','field',T('每模型限时','Per model'),limit)),cfg6.paper===mid63?div('note neutral',T('原创综合卷 · 60 个作答项，满分 100 分。规律辨识、数据工程、反例测试、资源调度、证据判断各 20 分。统一限时便于跨模型比较。正式开考会消耗模型额度。','60 items, 100 points. Five equally weighted skills. Use equal time limits. Real requests may be billed.')):small(T('公开评测题可能已被模型见过。正式开考会消耗模型额度。','Public data may have been seen before. Real requests may be billed.')),div('rule'),div('spread',el('h2','',T('02　选择考生','02　Candidates')),btn(T('全选五个','Select all'),adjust(()=>cfg6.models=Object.keys(models6)),null,'tiny')),div('choices6',choices));
 fields.disabled=!!pending6;
 const run=btn(pending6&&pending6!=='offline'?T('处理中…','Working…'):check6?.ticket?T('确认考试安排','Review and confirm'):T('检查考试环境','Check exam setup'),check6?.ticket?confirm6:()=>operate6('check'),'shield','main wide');
 run.disabled=!!pending6||!cfg6.models.length||offline;
 const service=btn(T('连接或启动沙箱','Connect or start sandbox'),()=>operate6('service'),null,'wide');service.disabled=!!pending6;
 return div('stack',h,div('split',box(fields),box(el('h2','',T('03　开考前检查','03　Preflight')),pair(T('按顺序考试','Sequential'),cfg6.models.length+T(' 个模型',' models')),pair(T('总答题时限','Combined time limits'),cfg6.minutes*cfg6.models.length+' min'),div('sub',T('每个模型单独计时，启动和收卷另计。限时无法限制费用。','Setup and collection take extra time. No spending cap.')),div('rule'),
 check6?div('',check6.checks.map(x=>div('',pair(x.name,badge(x.passed?T('通过','Pass'):T('需处理','Fix'),x.passed?'ok':'caution')),x.hint?div('sub',x.hint):null))):null,
 offlineCheck62?div('sub',offlineCheck62.passed?T('离线自检已通过 · 尚需核对真实环境','Offline check passed · Live check separate'):T('离线自检发现异常，可重新检查。','Offline check needs attention.')):null,info6?div('note neutral',info6):null,run,div('space'),check6?.ticket?small(T('预检有效期 5 分钟。确认后才会开考。','Valid for 5 minutes. Confirmation required.')):service,div('footnote',T('环境检查只核对本地配置与沙箱连接，不发题，也不验证账户余额。确认开考后才向所选模型发题，届时可能计费。','Setup checks local configuration and sandbox connectivity only. Model requests may be billed after confirmation.')))))
}
function historyView(){
 const scores=snap.scores,heading=title(T('成绩报告','Results'),T('来自 reports/rc6 + rc5 + rc4 的正式评分摘要，演练成绩独立保存。','Official grade summaries in reports/rc6 + rc5 + rc4. Practice results are separate.'),btn(T('历史批次','Past runs'),archives62,'history'),reload(),scores.length?btn(T('导出摘要','Export JSON'),()=>download('EvalStation-grades.json',scores),'download','main'):null);
 const tbl=scores.length?grid([T('场次','Session'),T('分数','Score'),'SHA-256',T('封存摘要','Seal digest'),''],scores.map(s=>[div('',s.model?el('b','',models6[s.model]||s.model):null,div('mono',s.session)),s.match!==true?'—':int(s.score)+' / '+int(s.maximum),el('span','mono',s.sha.slice(0,12)+'…'),s.match===true?badge(T('匹配','Matches'),'ok'):badge(s.match===false?T('冲突','Mismatch'):T('未比对','Unchecked'),'caution'),btn(T('详情','Detail'),()=>show(s.session,div('',div('code',s.sha),div('sub',T('此处只比对封存摘要，完整验卷请进入场次详情。','Digest comparison only. Open the session for full verification.')))),null,'tiny')])):empty('chart',T('暂无正式成绩','No grade reports'),T('考生主动交卷并完成验卷、评分和清理后，成绩会出现在这里。','Verified grades appear after cleanup.'),practice());
 return div('stack',heading,racePanel(),panel(bar(T('正式评分','Graded sessions')),tbl,div('footer',T('仅识别与场次 ID 同名的 <id>-grade.json 评分摘要。缺失项不会填零。','Only <id>-grade.json summaries are listed. Missing data stays blank.'))),panel(bar(T('封存记录','Submission records')),sessionGrid(snap.sessions.filter(s=>s.sha))))
}
function settings(){return div('stack',title(T('设置','Settings'),'EvalStation · v0.1.0-beta.1'),box(div('spread',T('显示语言','Language'),btn(en?'简体中文':'English',language)),div('rule'),div('spread',T('显示主题','Theme'),btn(dark?T('浅色','Light'):T('深色','Dark'),theme,dark?'sun':'moon')),div('rule'),pair(T('更新间隔','Refresh interval'),'10 s'),pair(T('数据源','Data source'),location.origin),div('note neutral',T('只保存主题和语言偏好。原操作台的移交操作会停止控制台，此时请按原流程恢复服务。','Only theme and language preferences persist. Classic handoff stops the console. Restart using the original workflow.'))),healthPanel())}
function render(){
 shell();warnings();
 const old=app.querySelector('.feed')?.scrollTop||0,x=app.querySelector('.scroll')?.scrollLeft||0;
 app.replaceChildren(!ready?panel(empty('live',T('正在读取本地考场','Loading local sessions'),T('连接操作台…','Connecting…'))):({home,new:setup,live,history:historyView,settings})[page]());
 if(app.querySelector('.feed'))app.querySelector('.feed').scrollTop=old;
 if(app.querySelector('.scroll'))app.querySelector('.scroll').scrollLeft=x;
}
async function refresh(force=true){
 if(busy)return;busy=true;
 try{
 const inspect=page==='home'||page==='settings';
 const [a,b,c,d,e]=await Promise.allSettled([api('station'),inspect?api('health'):health,api('batch'),api('packages'),api('race')]);
 if(a.status!=='fulfilled')throw Error('offline');
 race=e.value||null;if(firstLoad6&&race?.active)page='live';firstLoad6=false;snap=a.value;
 for(const session of snap.sessions){const candidate=race?.brief?.rows.find(x=>x.id===session.session_id);if(candidate){session.model=candidate.model;session.deadline=candidate.deadline}}
 health=b.value||null;batch=c.value||null;packages=(d.value?.entries||[]).map(x=>x.name).filter(x=>/^[a-zA-Z0-9][a-zA-Z0-9._-]{0,80}$/.test(x));updated=new Date().toLocaleTimeString();offline=false;
 }catch{offline=true}
 finally{busy=false;const first=!ready;ready=true;
 if(first||force||(!dialog.open&&(page!=='new'||race?.active||!document.querySelector('.fields6'))&&!document.querySelector('select:focus,button:focus-visible')))render();else warnings()}
}
document.addEventListener('click',e=>{if(document.body.classList.contains('menu')&&!e.target.closest('aside,.mobile'))document.body.classList.remove('menu')});
document.addEventListener('keydown',e=>{if(e.key==='Escape'&&!dialog.open){focus=false;document.body.classList.remove('menu');render()}});
render();refresh();setInterval(()=>{if(!document.hidden)refresh(false)},10000);
