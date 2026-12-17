"""Console-only operations. Public responses never contain vault data or provider bodies."""
import re
import secrets
import threading
import time
from . import gateway, quick, vault


def require(queue,data):
    code=data.get("operator")
    if not isinstance(code,str) or not secrets.compare_digest(code.encode(),queue.operator.encode()):
        raise ValueError("请从启动窗口复制本次控制码。这里不填写供应商密钥。")


def profiles(queue,ids):
    data=gateway.registry(queue.root)
    if (type(ids)!=list or not 1<=len(ids)<=5 or not all(type(k)==str and k in data for k in ids)
            or len(set(ids))!=len(ids)):
        raise ValueError("请选择 1 至 5 个不同的 API 模型。")
    return [data[k] for k in ids]


def operate(queue,body):
    from .race import save
    require(queue,body)
    action=body.get("action")
    if action=="profiles":
        return dict(ok=True,profiles=[dict(p,ready=gateway.ready(queue.root,p))
                    for p in gateway.registry(queue.root).values()])
    if not queue.checking.acquire(blocking=False):
        raise ValueError("已有操作进行中，请稍候。")
    try:
        if queue.active() or queue.batch_active():
            raise ValueError("请等当前考试结束。")
        queue.ticket=None
        index=gateway.registry(queue.root)
        if action=="register":
            raw=body.get("profile")
            if type(raw)!=dict or "id" in raw or len(index)>=32:
                raise ValueError("配置无效或超过 32 个模型。")
            p=gateway.validate(dict(raw,id="api-"+secrets.token_hex(8)))
            if any(m["name"].casefold()==p["name"].casefold() for m in index.values()):
                raise ValueError("名称已存在。请使用可区分版本或推理档位的名称。")
            index[p["id"]]=p
        elif action in ("forget","limits","quick"):
            p=profiles(queue,[body.get("id")])[0]
            if action=="forget":
                if body.get("confirm")!=p["name"]:
                    raise ValueError("请核对要移除的模型。")
                if vault.target(queue.root,p).exists():
                    raise ValueError("请先通过 Manage-Keys.cmd 移除这个模型的本机密钥。")
                del index[p["id"]]
            elif action=="limits":
                new=dict(p)
                for k in ("requests","tokens","output"):
                    new[k]=body.get(k)
                index[p["id"]]=gateway.validate(new)
            else:
                if body.get("confirm")!="发送一次" or body.get("expected")!=p:
                    raise ValueError("请重新核对配置和发送次数。")
                if not gateway.ready(queue.root,p):
                    raise ValueError("请先运行 Manage-Keys.cmd，录入此服务的专用密钥。")
                quiz = body.get("quiz", "night")
                if quiz not in ("night", "desk"):
                    raise ValueError("请选择内置轻量试卷。")
                maker = quick.make if quiz == "night" else quick.make_desk
                grader = quick.grade if quiz == "night" else quick.grade_desk
                prompt,key=maker(body.get("seed"))
                budget=gateway.Budget(p)
                try:
                    reply=budget.ask(prompt,time.monotonic()+95,threading.Event())
                    result=grader(key,reply)
                    return dict(ok=True,model=p["name"],usage=budget.stats(),result=result)
                except gateway.Halt as exc:
                    return dict(ok=False,usage=budget.stats(),error=dict(code=exc.code,message=gateway.ERRORS[exc.code]))
                finally:
                    budget.closed=True
        else:
            raise ValueError("不支持的模型操作。")
        save(queue.root/"state/api-models.json",list(index.values()))
        return dict(ok=True,id=p["id"])
    finally:
        queue.checking.release()
