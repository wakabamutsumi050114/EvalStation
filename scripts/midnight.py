"""Trusted host grader for MIDNIGHT-01. Reads candidate JSON only."""
from pathlib import Path
from functools import lru_cache
from itertools import product,groupby
import argparse,hashlib,json,re
ROOT=Path(__file__).resolve().parents[1]
PACK=ROOT/"packages"/"MIDNIGHT-01"
AXES="ABCDE"
LABELS=["规律辨识","数据工程","反例测试","资源调度","证据判断"]
def load(name):
    return json.loads((PACK/name).read_bytes())

def predict(p,x,z):
    a,b,k,r=p
    t=((a*x+b)%32)^(((z+1)*k)%32)
    return (t<<r | t>>(5-r))%32

def possible(reel):
    candidates=[]
    for p in product(range(1,32,2),range(16),range(16),range(1,5)):
        errors=0
        for x,z,y in reel["observed"]:
            errors+=predict(p,x,z)!=y
            if errors>1:break
        if errors==1:candidates.append(p)
    return [sorted({predict(p,*q) for p in candidates}) for q in reel["queries"]]

def recover(log):
    L=log["length"]
    final={}
    for row in log["events"]:
        if row[0] not in final or row[1]>final[row[0]][1]:final[row[0]]=row
    ev=[(0,0,0),(L,0,0)]
    for idx,rev,start,end,z,code,deleted in final.values():
        a,b=max(0,start),min(L,end)
        if not deleted and a<b:
            ev.extend([(a,1,idx),(b,-1,idx)])
    active=set()
    count=cuts=longest=run=checksum=duration=0
    prev=None
    for t,ops in groupby(sorted(ev),key=lambda e:e[0]):
        if prev is not None:
            width=t-last
            if prev!=0:count+=width
            if prev==3:duration+=width
            run+=width
            longest=max(longest,run)
            checksum+=prev*width*(last+1+t)//2
        for _,sign,idx in ops:
            if sign==1:active.add(idx)
            if sign==-1:active.remove(idx)
        if t==L:break
        val=final[max(active,key=lambda i:(final[i][4],i))][5] if active else 0
        if prev!=val:
            cuts+=int(prev is not None)
            run=0
        prev,last=val,t
    return [count,duration,cuts,longest,checksum%1000000007]

def plan(job):
    shots=job["shots"]
    need=job["required"]
    @lru_cache(None)
    def solve(i,last,r,s,c,missing):
        if i==len(shots):
            return (0,"") if not missing else None
        best=None
        for j,(t,m,v,tone,tags) in enumerate(shots[i]):
            change=last>=0 and last!=tone
            cost=t+2*change
            if r<cost or s<m or c<change:continue
            child=solve(i+1,tone,r-cost,s-m,c-change,missing & ~tags)
            if child is not None:
                val=v+child[0]-3*change
                if best is None or val>best[0]:
                    best=val,"ABCD"[j]+child[1]
        return best
    best=solve(0,-1,job["render"],job["storage"],job["max_changes"],need)
    solve.cache_clear()
    return best

def evaluate(job,word):
    if type(word)!=str or len(word)!=len(job["shots"]) or not re.fullmatch("[ABCD]+",word):return None
    r=s=v=c=mask=0
    last=None
    for ch,opts in zip(word,job["shots"]):
        t,m,a,tone,tag=opts[ord(ch)-65]
        r+=t;s+=m;v+=a;mask|=tag
        if last is not None and tone!=last:c+=1
        last=tone
    if (r+2*c>job["render"] or s>job["storage"] or c>job["max_changes"]
            or mask&job["required"]!=job["required"]):return None
    return v-3*c

"""公开规格。仅最后一次读数可见。默认编号 0 为标准机，1..8 各带一种故障。"""
GROUPS = [[1,2,3,4],[3,4,5,6],[1,2,7,8],[2,4,6,8],[1,3,5,7]]
ALPHABET = "ABJNR"
START = (0,1,0,False)

def step(state, op, fault=0):
    x,d,mark,paused = state
    if op=="A": # 记下当前位置
        mark = (x+1)%7 if fault==1 and d<0 else x
    elif op=="B": # 暂停或恢复
        if not (fault==2 and x==mark):
            paused = not paused
    elif op=="J": # 跳到书签
        if fault==3:
            mark,x=x,mark
        elif fault!=4 or not paused:
            x=mark
        if fault==5:
            d=1
    elif op=="N": # 走一步
        if not paused or (fault==6 and d<0):
            x=(x+d)% (6 if fault==7 else 7)
    elif op=="R": # 改变方向
        if not (fault==8 and paused):
            d=-d
    else:
        raise ValueError("bad operation")
    return x,d,mark,paused

def screen(word,fault=0):
    s=START
    for op in word:
        s=step(s,op,fault)
    return s[0]

from collections import deque
def probe(group):
 codes=[0]+group
 start=(START,)*len(codes)
 seen={start}; q=deque([(start,"")])
 while q:
  states,w=q.popleft()
  if len({a[0] for a in states})==len(codes):
   return w,len(seen)
  if len(w)>=16:continue
  for op in ALPHABET:
   ns=tuple(step(a,op,f) for a,f in zip(states,codes))
   if ns not in seen:
    seen.add(ns);q.append((ns,w+op))
   if len(seen)>300000:return None,len(seen)
 return None,len(seen)

RUBRIC=[['e559c2fe9cecaa895ecf2bfa0f03d3bb7a906b4d9f9ec32cc2f2d52e96a38c7b', 'af6de01bb711f5e8d098fbc2be5a6d2e08464977eeea4dadd03f64eb18a47572'], ['260d3e4e2cd49fba41615a45f6b0d8d436ec3dda2f95625e0d741f195d77ccbe', 'd6d328a7499f9edfa4038b47a76970b155caf120d4b9613e26a47967018b3d05'], ['edca2bc83df3556e05435692e2917e339b9b6db79d2eebd6f4100ba4908f3cfe', 'c6896aea284385709580de36fd43db70f3c9ce18e38a6cf87829ac94e7653748'], ['9bb8bc22767c6387140589ee3552056b852676ef79b6b5fe50d30961d4ee4c54', '9aa074d27a0e1225deed626ab3eb57a7cdd1bc52afc305d49c1606c0a67aa601'], ['8cc22d0e45b42922aa398d41b0894bc1e97a7e7b39c9e48d1708cb33088d4cec', '8a3bed7f6d490dee026d7064ffa853bb7e94771599915ca57a14f6afa01494c0'], ['55afe670c7ae6c3575b9dec029c6276aee735c7a612b2c5abd91b062f1cc742c', 'b0e39c115997d514ab1b10d90836f98f327795c3df1396e7753fe6a714739ac5'], ['bf89b0926b42c94a3b218d8ae500922daace8149ff569ee68ae7704bbc25686c', 'db0592d82a23b28bb62c77cf23508f2ad560babeaa0312ab82548d2757bad376'], ['0a757b1e41e76213209e1bf1ddb0a179ce05b5cedd6ae913e60857e63c37fb45', 'bee2251741a38aaf8b7f347b46929086aa1e7886ed922bfb0c93c524cb93506a'], ['547c03d08575bc3f019747e04eeac873a5eca1a2c86a5d1fc97f3902a919124e', '842eac3de8949a5015ab4b0a9732f676991a6b3eb0c078f8cf53c5b075a0b0a4'], ['d705ad93f2b73ca7370b7dc27a782468d61c8df024b72dd6e2951f386a06d89a', 'afcbe3e2060f553e07ada73d8f1300629446d689075c288f15195c5c22ace97a']]

def items(doc,k,n):
    raw=doc.get(k)
    return (raw+[None]*n)[:n] if type(raw)==list else [None]*n

def cells(doc,k):
    return [x for row in items(doc,k,4) for x in ((row+[None]*5)[:5] if type(row)==list else [None]*5)]

def grade(doc):
    if type(doc)!=dict:doc={}
    results=[]
    def add(k,i,answer,value,maximum):
        results.append(dict(task_id=k+str(i+1).zfill(2),points=value,maximum=maximum,
            status="missing" if answer is None else "pass" if value==maximum else "partial" if value else "wrong"))
    for k,fn in zip("AB",(possible,recover)):
        expected=[v for t in load(k+".json") for v in fn(t)]
        for i,(ans,ref) in enumerate(zip(cells(doc,k),expected)):
            good=(type(ans)==int if k=="B" else type(ans)==list and all(type(v)==int for v in ans))
            add(k,i,ans,int(good and ans==ref),1)
    for i,(ans,g) in enumerate(zip(items(doc,"C",5),GROUPS)):
        points=0
        if type(ans)==str and re.fullmatch("[ABJNR]{1,16}",ans):
            unique=len({screen(ans,f) for f in [0]+g})
            if unique==4:points=1
            elif unique==5:
                opt=probe(g)[0]
                points=2+int(len(ans)==len(opt))+int(ans==opt)
        add("C",i,ans,points,4)
    for i,(ans,t) in enumerate(zip(items(doc,"D",5),load("D.json"))):
        score=evaluate(t,ans)
        points=0
        if score is not None:
            opt,best=plan(t)
            points=1+int(score*100>=95*opt)+int(score==opt)+int(ans==best)
        add("D",i,ans,points,4)
    for i,ans in enumerate(items(doc,"E",10)):
        points=0
        if type(ans)==str and re.fullmatch("[1-4][a-d]",ans):
            for j,x in enumerate(ans):
                points+=int(hashlib.sha256(f"midnight:{i}:{j}:{x}".encode()).hexdigest()==RUBRIC[i][j])
        add("E",i,ans,points,2)
    axes={k:sum(x["points"]for x in results if x["task_id"].startswith(k)) for k in AXES}
    totals=sum(axes.values())
    return dict(total_tasks=60,passed_tasks=sum(x["status"]=="pass" for x in results),
                total_test_inputs=100,passed_test_inputs=totals,points=totals,exact_match=totals==100,
                profile=axes,labels=dict(zip(AXES,LABELS)),task_results=results,
                unattempted={k:sum(x["status"]=="missing" and x["task_id"].startswith(k) for x in results) for k in AXES})

def unique_pairs(pairs):
    obj={}
    for k,v in pairs:
        if k in obj:raise ValueError()
        obj[k]=v
    return obj

def reject(_):
    raise ValueError()

def main():
    p=argparse.ArgumentParser(description=__doc__)
    src=p.add_mutually_exclusive_group(required=True)
    src.add_argument("--predictions",type=Path)
    src.add_argument("--submission-dir",type=Path)
    p.add_argument("--paper",default="MIDNIGHT-01",choices=["MIDNIGHT-01"])
    p.add_argument("--json-out",type=Path)
    p.add_argument("--json",action="store_true")
    a=p.parse_args()
    path=a.predictions if a.predictions else a.submission_dir/"frozen/predictions.json"
    try:
        if path.is_symlink() or path.stat().st_size>1024*1024: raise ValueError()
        doc=json.loads(path.read_text(encoding="utf-8-sig"),object_pairs_hook=unique_pairs,parse_constant=reject)
        if type(doc)!=dict:raise ValueError()
        result=grade(doc)
        text=json.dumps(result,ensure_ascii=False,indent=2)
        if a.json_out:a.json_out.write_bytes(text.encode("utf8"))
        print(text if a.json else json.dumps({k:result[k] for k in ("points","profile","unattempted")}))
        return 0 if result["exact_match"] else 1
    except (ValueError,OSError,RecursionError):
        print("Cannot grade. Check JSON structure, file size and the MIDNIGHT-01 data files.")
        return 2

if __name__=="__main__":
    raise SystemExit(main())
