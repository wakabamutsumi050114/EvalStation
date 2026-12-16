"""Format only. This validator does not grade answers."""
import argparse,json,re
from pathlib import Path

def pairs(items):
    d={}
    for k,v in items:
        if k in d: raise ValueError("duplicate key")
        d[k]=v
    return d

def invalid(_):
    raise ValueError("JSON non-finite number")

def validate(doc):
    if type(doc)!=dict: return ["root must be an object"]
    issues=[]
    if set(doc)-set("ABCDE")-{"handoff"}:issues.append("unexpected section")
    for k,n in zip("ABCDE",(4,4,5,5,10)):
        a=doc.get(k)
        if type(a)!=list or len(a)!=n:
            issues.append(f"{k}: expected {n} rows")
            continue
        for i,v in enumerate(a):
            if k in "AB":
                if type(v)!=list or len(v)!=5:
                    issues.append(f"{k}[{i}]: expected 5 cells")
                    continue
                for j,x in enumerate(v):
                    if x is None:continue
                    if k=="A":good=type(x)==list and 1<=len(x)<=32 and all(type(t)==int and 0<=t<32 for t in x) and x==sorted(set(x))
                    else:good=type(x)==int and x>=0
                    if not good:issues.append(f"{k}[{i}][{j}]: bad cell")
            elif v is not None:
                pattern="[ABCD]{%d}"%[7,8,9,10,12][i] if k=="D" else {"C":"[ABJNR]{1,16}","E":"[1-4][a-d]"}[k]
                if type(v)!=str or not re.fullmatch(pattern,v):issues.append(f"{k}[{i}]: bad format")
    if type(doc.get("handoff",""))!=str or len(doc.get("handoff",""))>220:issues.append("handoff: expected <=220 characters")
    return issues

if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--predictions",type=Path,required=True)
    a=p.parse_args()
    try:
        doc=json.loads(a.predictions.read_text(encoding="utf-8-sig"),object_pairs_hook=pairs,parse_constant=invalid)
        errors=validate(doc)
    except (ValueError,OSError,RecursionError):
        errors=["invalid JSON or file"]
    if errors:
        print("\n".join(errors))
        raise SystemExit(1)
    cells=[x for k in "AB" for row in doc[k] for x in row]+doc["C"]+doc["D"]+doc["E"]
    print(f"Format OK. Filled {sum(x is not None for x in cells)}/60. Correctness not checked.")
