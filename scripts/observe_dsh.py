"""Read-only DSH evidence monitor. Point to a single candidate directory."""
import argparse
from datetime import datetime
import json
from pathlib import Path
import time

def read(root, name):
    p=root/name
    try:
        if p.is_symlink() or p.resolve().parent!=root or p.stat().st_size>2_000_000:
            return {}
        value=json.loads(p.read_text(encoding="utf-8-sig"))
        return value if isinstance(value,dict) else {}
    except (OSError,ValueError,RecursionError,RuntimeError):
        return {}

def snapshot(folder):
    root=Path(folder).resolve()
    start=read(root,'started.json')
    info=read(root,'selected-model.json')
    official=(info.get('modelId')=='deepseek-flash' and info.get('badge')=='1214'
              and 'High' in str(info.get('text','')).split())
    out=dict(flash1214_high=official,stage='等待场次记录',finished=False,
             messages_ok=0,messages_failed=0,route_error=False)
    stats=root/'credential-proxy.metrics.jsonl'
    try:
        if not stats.is_symlink() and stats.resolve().parent==root and stats.stat().st_size<=8_000_000:
            with stats.open(encoding='utf-8-sig') as stream:
                for line in stream:
                    try:
                        row=json.loads(line)
                    except (ValueError,RecursionError):
                        continue
                    if not isinstance(row,dict) or row.get('method')!='POST':
                        continue
                    route=str(row.get('path','')).split('?')[0]
                    if route not in ('/v1/messages','/anthropic/v1/messages'):
                        continue
                    code=row.get('status')
                    if type(code)!=int: continue
                    out['last_status']=code
                    out['messages_ok' if 200<=code<300 else 'messages_failed']+=1
                    if code==404 and route=='/v1/messages':
                        out['route_error']=True
    except (OSError,ValueError,RuntimeError):
        pass
    if start: out['stage']='考场准备中'
    if info: out['stage']='已选模型' if official else '请核对模型与推理等级'
    if out['messages_ok']: out['stage']='已有成功请求，等待交卷记录'
    if out['messages_failed'] and not out['messages_ok']:
        out['stage']='消息接口 404，请核对转发路径' if out['route_error'] else '尚无成功的模型请求，请检查接口'
    sid=start.get('session_id')
    seal=read(root,'submission.json')
    if sid and seal.get('session_id')==sid and seal.get('authoritative') is True:
        out['stage']='已主动封存，等待验卷' if seal.get('mode')=='candidate' else '考务代收，不能作为主动交卷'
        if seal.get('file_count')==0: out['stage']='封存为空，跳过评分'
    summary=read(root,'summary.json')
    if sid and summary.get('session_id')==sid and isinstance(summary.get('ok'),bool):
        out['finished']=True
        out['clean']=all(summary.get(k) is True for k in ('destroy_ok','residue_ok','cleanup_ok'))
        complete = (seal.get('session_id')==sid and seal.get('authoritative') is True
                    and seal.get('mode')=='candidate' and type(seal.get('file_count')) is int
                    and seal['file_count']>0 and summary.get('submission_mode')=='candidate')
        passed = all(summary.get(k) is True for k in
                     ('ok','candidate_submitted','scoring_ok','verify_answers_ok'))
        if complete and passed and out['clean']:
            out['stage']='考务汇总已通过，报告可能仍在生成'
        elif (complete and out['clean'] and summary.get('verify_answers_ok') is True
              and summary.get('ok') is True and summary.get('candidate_submitted') is True
              and summary.get('submission_contract_ok') is True):
            out['stage']='ZIP 已验卷并清理，独立评分请查考官报告'
        elif not out['clean']: out['stage']='请核对沙箱及清理状态'
        elif out['messages_failed'] and not out['messages_ok']: out['stage']='接口异常，未见成功请求，无有效成绩'
        else: out['stage']='流程已结束，成绩待核对'
    return out

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('folder',type=Path)
    p.add_argument('--watch',action='store_true')
    p.add_argument('--json',action='store_true')
    p.add_argument('--check-flash1214',action='store_true',help='Check the selected model, badge and High before dispatch')
    a=p.parse_args()
    if not a.folder.is_dir(): p.error('请选择单个考生的证据目录')
    last=None
    emitted=0
    while True:
        d=snapshot(a.folder)
        key=(d['stage'],d.get('last_status'),d['finished'],d['flash1214_high'])
        now=time.monotonic()
        if a.watch and not d['finished'] and key==last and now-emitted < 60:
            time.sleep(10)
            continue
        last,emitted=key,now
        if a.json: print(json.dumps(d,ensure_ascii=False),flush=True)
        else:
            print(datetime.now().strftime('%H:%M:%S'),d['stage'],
                  '｜Flash 1214 High', '已确认' if d['flash1214_high'] else '未确认',
                  '｜已完成请求 成功',d['messages_ok'],'失败',d['messages_failed'],
                  '｜最近状态码',d.get('last_status','—'),flush=True)
        if a.check_flash1214: return 0 if d['flash1214_high'] else 2
        if not a.watch or d['finished']: return 0
        time.sleep(10)

if __name__=='__main__':
    try: raise SystemExit(main())
    except KeyboardInterrupt: pass
