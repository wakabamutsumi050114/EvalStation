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


def make_desk(seed):
    """A deterministic reading task. No user-defined prompts, tools or code."""
    import random
    if type(seed) is not str or not re.fullmatch("[1-9][0-9]{5}", seed):
        raise ValueError("请输入六位卷号，首位非零。")
    rng = random.Random(int(seed))
    teams = list("甲乙丙丁")
    rows, facts = [], {}
    for team in teams:
        room, other = rng.sample(["东厅", "西厅", "南厅", "北厅"], 2)
        host, backup = rng.sample(["林", "周", "夏", "叶"], 2)
        time = rng.randrange(9, 16) * 60 + rng.choice([0, 15, 30])
        count, extra = rng.randint(12, 30), rng.randint(2, 8)
        rows.append(f"08:00 {team}组在{room}，{time//60:02d}:{time%60:02d}开始，"
                    f"备{count}份，{host}负责。")
        rows.append(f"08:10 {team}组改到{other}，推迟15分钟，追加{extra}份，由{backup}接手。")
        field = rng.randrange(4)
        rows.append(f"08:25 {team}组撤销上次的" + ["场地", "时间", "份数", "负责人"][field] + "变更，其余照旧。")
        final = time if field == 1 else time + 15
        facts[team] = (room if field == 0 else other, f"{final//60:02d}:{final%60:02d}",
                       count if field == 2 else count + extra, host if field == 3 else backup)
    rng.shuffle(rows)
    code = "D1-" + seed
    keys = ("room", "time", "count", "host")
    answer = {"paper": code}
    for i, k in enumerate(keys):
        answer[k] = [facts[t][i] for t in teams]
    prompt = (f"值班简报 / {code}。同一天的通知已打乱。每组独立，按通知时间先后更新。"
              "撤销某项变更只将该项恢复为08:00的内容。请提取最终安排。\n"
              + "\n".join(rows) +
              f'\n只返回 JSON 对象，paper 为 "{code}"，room、time、count、host 各为长度4的数组，'
              '按甲乙丙丁排列。地点写完整厅名，时间为两位小时和两位分钟 HH:MM，份数为整数，负责人只写姓。')
    return prompt, answer


def grade_desk(key, raw):
    if len(raw) > 16384:
        raise Halt("FORMAT")
    data = decode(raw)
    if set(data) != set(key) or data["paper"] != key["paper"]:
        raise Halt("FORMAT")
    parts = []
    for name in ("room", "time", "count", "host"):
        values = data[name]
        expected = key[name]
        if (type(values) is not list or len(values) != 4 or
                any(type(x) is not type(y) for x, y in zip(values, expected))):
            raise Halt("FORMAT")
        parts.append(6.25 * sum(x == y for x, y in zip(values, expected)))
    return dict(mode="quick-api", paper=key["paper"], parts=parts, total=sum(parts),
                categories=["地点", "时刻", "份数", "负责人"])
