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
