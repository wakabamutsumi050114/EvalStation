"""Night shift. Same deterministic question and key as Start-Here.html, zero tools."""
import json
import re
from .gateway import Halt


def make(seed):
    if type(seed)!=str or not re.fullmatch("[1-9][0-9]{5}",seed):
        raise ValueError("请输入六位卷号，首位非零。")
    state=int(seed)
    def rand(n):
        nonlocal state
        state=(1664525*state+1013904223)&0xffffffff
        return (state>>8)%n
    orders=[(chr(65+i),rand(4)+1,10+rand(6),"撤销" if i in (4,8) else "有效") for i in range(10)]
    picks=[row[0] for row in sorted(orders,key=lambda x:(-x[1],x[2],x[0])) if row[3]=="有效"][:4]
    a,b,c,d,e,f=[2+rand(9) for _ in range(6)]
    C=a+c
    D=max(a,b)+d
    E=max(b,C)+e
    F=max(D,E)+f
    initial=stock=6+rand(5)
    ops=[]
    balance=[]
    for i in range(12):
        delta=(1 if i%3==1 else -1)*(1+rand(10))
        ops.append(delta)
        if stock+delta>=0:
            stock+=delta
        if i%3==2:
            balance.append(stock)
    start,limit=2+rand(4),7+rand(4)
    boxes=[[1+rand(6) for _ in range(7+i)] for i in range(4)]
    outputs=[]
    for xs in boxes:
        n=start
        for x in xs:
            n=(n*(1+x%2)+x)%limit
        outputs.append(n)
    code="N1-"+seed
    def table(rows):
        return "\n".join(" ".join(map(str,r)) for r in rows)
    text="\n\n".join([
        f"夜班调度 / {code}。请独立计算四项，只返回一个 JSON 对象，勿附解释。数组顺序必须与要求一致。",
        "① 订单表各列为编号、优先级、到达分钟、状态。排除撤销项，优先级数字大的先出，同级按到达时间从早到晚，再同分按编号字母升序。写出前 4 个编号。",
        table(orders),
        f"② 从第 0 分钟开始，有足够多的工位。每个任务必须等全部前置任务完成后立刻启动。A 耗时 {a}、B 耗时 {b}，两者无前置。C 需 A，耗时 {c}。D 需 A 和 B，耗时 {d}。E 需 B 和 C，耗时 {e}。F 需 D 和 E，耗时 {f}。按 C、D、E、F 顺序给出各自最早完成时刻（分钟）。",
        f"③ 初始库存 {initial}。按顺序处理以下增减量，若一次扣减会导致负数，则整笔跳过。分别写出处理完第 3、6、9、12 笔后的库存。\n"+", ".join(map(str,ops)),
        f"④ 每行开始时把 n 重置为 {start}。从左到右读取每个 x。若 x 为偶数，令 n=n+x，若 x 为奇数，令 n=2*n+x。每步更新后都将 n 替换为它除以 {limit} 的非负余数。按行给出四个最终 n。",
        table(boxes),
        "返回格式如下，示意值需替换为答案，paper 原样保留。\n"+json.dumps(dict(paper=code,orders=["X"]*4,finish=[0]*4,stock=[0]*4,rule=[0]*4),separators=(",",":"))])
    return text,dict(paper=code,orders=picks,finish=[C,D,E,F],stock=balance,rule=outputs)


def decode(raw):
    def pairs(items):
        if len(dict(items))!=len(items):
            raise ValueError()
        return dict(items)
    try:
        v=json.loads(re.sub(r"^\x60{3}(?:json)?\s*([\s\S]*?)\s*\x60{3}$",r"\1",raw.strip(),flags=re.I),object_pairs_hook=pairs)
        if type(v)==dict:
            return v
    except (ValueError,RecursionError):
        pass
    raise Halt("FORMAT")


def grade(key,raw):
    v=decode(raw)
    if len(raw)>16384 or set(v)!=set(key) or v["paper"]!=key["paper"]:
        raise Halt("FORMAT")
    parts=[]
    for k in ("orders","finish","stock","rule"):
        xs=v[k]
        if type(xs)!=list or len(xs)!=4:
            raise Halt("FORMAT")
        for x in xs:
            if k=="orders":
                if type(x)!=str or not re.fullmatch("[A-J]",x):
                    raise Halt("FORMAT")
            elif type(x)!=int or abs(x)>9007199254740991:
                raise Halt("FORMAT")
        parts.append(6.25*sum(x==y for x,y in zip(xs,key[k])))
    return dict(mode="quick-api",paper=key["paper"],total=sum(parts),parts=parts)
