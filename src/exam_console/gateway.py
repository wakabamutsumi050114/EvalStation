"""Model gateway. No listener. Each paid request gets a fresh private stdio pipe."""
from pathlib import Path
import http.client
import ipaddress
import json
import os
import re
import secrets
import socket
import ssl
import subprocess
import sys
import time
from urllib.parse import urlsplit

if __name__=="__main__":
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from exam_console import vault

ROOT=Path(__file__).resolve().parents[2]
PID=re.compile(r"api-[a-f0-9]{16}")
FIELDS={"id","name","provider","base","model","effort","requests","tokens","output"}
ERRORS={
 "BUDGET":"已达到本场请求或用量上限，已停止请求。",
 "AUTH":"服务商拒绝凭据或权限，请在 Manage-Keys.cmd 核对。",
 "KEY":"Windows 凭据不可用，请用 Manage-Keys.cmd 配置。",
 "ROUTE":"接口路径或模型不可用，请核对协议、基础地址和模型 ID。",
 "LIMIT":"服务商限流或额度不足，请检查账户。",
 "RESPONSE":"未收到有效的模型文本，请核对接口协议和输出上限。",
 "NETWORK":"模型连接失败。请检查网络、TLS 或本地模型服务。",
 "DENIED":"地址不符合策略或发生重定向，已拒绝请求。",
 "TIMEOUT":"请求超时或本场到时，已停止后续调用。",
 "STOP":"操作者已停止考试。",
 "ENV":"考场连接或身份检查失败。",
 "SEAL":"未获得合规、按时提交的有效答卷。",
 "SCORE":"验卷或评分失败。",
 "CLEAN":"未确认沙箱和残留清理，请在考场检查。",
 "GATEWAY":"本地网关异常，未重试。",
 "FORMAT":"答卷格式或卷号不符，未计分。"
}


class Halt(Exception):
    def __init__(self,code):
        self.code=code if code in ERRORS else "GATEWAY"
        super().__init__(self.code)


def validate(p):
    if type(p)!=dict or set(p)!=FIELDS:
        raise ValueError("配置字段不完整，切勿在这里输入密钥。")
    for k in ("id","name","provider","base","model","effort"):
        if type(p[k])!=str or p[k].strip()!=p[k] or len(p[k])>200:
            raise ValueError("请检查文字字段。")
    if not p["name"] or not PID.fullmatch(p["id"]) or p["provider"] not in ("compatible","openai","anthropic","gemini","local"):
        raise ValueError("接口类型或编号无效。")
    if not re.fullmatch(r"[\w .·()+-]{1,42}",p["name"]) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_./:+-]{0,119}",p["model"]) or ".." in p["model"]:
        raise ValueError("请检查名称或模型 ID。")
    if re.search(r"(?i)\b(?:sk-|AIza|Bearer\s|ghp_)",p["name"]+" "+p["model"]+" "+p["base"]):
        raise ValueError("疑似敏感值，已拒绝保存。请在专用终端管理密钥。")
    if p["provider"]=="gemini" and ("/" in p["model"] or ":" in p["model"]):
        raise ValueError("Gemini 请只填模型 ID，不含 models/。")
    if p["provider"]=="local":
        if not re.fullmatch(r"http://127\.0\.0\.1:(11434|1234)/v1",p["base"]):
            raise ValueError("本地模式仅允许 127.0.0.1 的 11434 或 1234 端口，路径 /v1。")
    elif not re.fullmatch(r"https://(?:[a-zA-Z0-9][a-zA-Z0-9-]{0,62}\.)+[a-zA-Z]{2,63}(?:/[a-zA-Z0-9_-]+)*",p["base"]):
        raise ValueError("请使用 HTTPS 域名和路径，不含密钥、查询参数、端口或末尾斜线。")
    if p["provider"]!="local" and urlsplit(p["base"]).path.endswith(("/chat/completions","/messages","/generateContent")):
        raise ValueError("请填写基础地址，去掉后面的请求路径。")
    if p["effort"] not in (("default","low","medium","high") if p["provider"] in ("compatible","openai") else ("default",)):
        raise ValueError("推理档位与协议不兼容。")
    for k,lo,hi in (("requests",1,300),("output",256,16384),("tokens",1024,2000000)):
        if type(p[k])!=int or not lo<=p[k]<=hi:
            raise ValueError("用量上限超出范围。")
    if p["tokens"]<=p["output"]:
        raise ValueError("本场用量必须大于单次输出上限。")
    return dict(p)


def registry(root):
    f=root/"state"/"api-models.json"
    if not f.exists():
        return {}
    try:
        raw=json.loads(f.read_bytes())
        if type(raw)!=list or len(raw)>32:
            raise ValueError()
        data={p["id"]:validate(p) for p in raw}
        if len(data)!=len(raw):
            raise ValueError()
        return data
    except (ValueError,KeyError,TypeError):
        raise ValueError("模型清单损坏，请恢复原文件。") from None


def ready(root,p):
    if p["provider"]=="local":
        return True
    try:
        path=vault.target(root,p)
        if not path.is_file():
            return False
        if root.resolve()!=ROOT:
            return vault.fetch(path,check=True)
        proc=subprocess.run([sys.executable,"-I","-B",str(Path(__file__).resolve()),"--check"],
            cwd=root,input=encode(p),stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
            timeout=8,env=minimal_env(),creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
        return proc.returncode==0
    except (OSError,UnicodeError,subprocess.TimeoutExpired):
        return False


def payload(p,text):
    kind=p["provider"]
    model=p["model"]
    cap=p["output"]
    if kind=="gemini":
        return "/models/"+model+":generateContent",dict(contents=[{"role":"user","parts":[{"text":text}]}],
            generationConfig=dict(maxOutputTokens=cap))
    body=dict(model=model,messages=[dict(role="user",content=text)])
    body["max_completion_tokens" if kind=="openai" else "max_tokens"]=cap
    if p["effort"]!="default":
        body["reasoning_effort"]=p["effort"]
    return ("/messages" if kind=="anthropic" else "/chat/completions"),body


def encode(x):
    return json.dumps(x,separators=(",",":"),ensure_ascii=False,allow_nan=False).encode("utf8")


def parse(kind,data):
    usage=data.get("usage") or {}
    if kind=="gemini":
        parts=data["candidates"][0]["content"]["parts"]
        text="".join(c.get("text","") for c in parts if not c.get("thought"))
        count=(data.get("usageMetadata") or {}).get("totalTokenCount")
    elif kind=="anthropic":
        text="".join(c["text"] for c in data["content"] if c.get("type")=="text")
        fields=["input_tokens","output_tokens","cache_creation_input_tokens","cache_read_input_tokens"]
        count=sum(usage.get(k,0) for k in fields) if all(type(usage.get(k))==int for k in fields[:2]) else None
    else:
        text=data["choices"][0]["message"]["content"]
        count=usage.get("total_tokens")
    if type(text)!=str or not text.strip() or len(text)>150000:
        raise Halt("RESPONSE")
    return text,count if type(count)==int and count>0 else None


def public_ip(host):
    records=socket.getaddrinfo(host,443,type=socket.SOCK_STREAM)
    for item in records:
        ip=ipaddress.ip_address(item[4][0])
        if not ip.is_global or ip.is_multicast or ip.is_reserved or ip.is_loopback or ip.is_link_local:
            raise Halt("DENIED")
    return records[0][4][0]


class Direct(http.client.HTTPSConnection):
    def connect(self):
        sock=socket.create_connection((public_ip(self.host),443),timeout=self.timeout)
        try:
            self.sock=self._context.wrap_socket(sock,server_hostname=self.host)
        except Exception:
            sock.close()
            raise


def send(root,p,text):
    p=validate(p)
    kind=p["provider"]
    u=urlsplit(p["base"])
    suffix,body=payload(p,text)
    headers={"Content-Type":"application/json","Accept":"application/json"}
    key=None
    if kind=="local":
        conn=http.client.HTTPConnection("127.0.0.1",u.port,timeout=75)
    else:
        try:
            key=vault.fetch(vault.target(root,p))
        except (OSError,UnicodeError):
            raise Halt("KEY") from None
        if not key or not re.fullmatch(r"[\x21-\x7e]{1,2000}",key):
            raise Halt("KEY")
        conn=Direct(u.hostname,timeout=75,context=ssl.create_default_context())
        if kind=="anthropic":
            headers.update({"x-api-key":key,"anthropic-version":"2023-06-01"})
        elif kind=="gemini":
            headers["x-goog-api-key"]=key
        else:
            headers["Authorization"]="Bearer "+key
    try:
        conn.request("POST",u.path+suffix,encode(body),headers)
        r=conn.getresponse()
        if r.status!=200:
            if 300<=r.status<400:
                raise Halt("DENIED")
            raise Halt({401:"AUTH",403:"AUTH",429:"LIMIT",400:"ROUTE",404:"ROUTE"}.get(r.status,"NETWORK"))
        data=r.read(2097153)
        if len(data)>2097152 or key and key.encode() in data:
            raise Halt("RESPONSE")
        try:
            answer,count=parse(kind,json.loads(data))
            if key and key in answer:
                raise Halt("RESPONSE")
            return answer,count
        except (KeyError,AttributeError,ValueError,IndexError,TypeError,RecursionError):
            raise Halt("RESPONSE") from None
    except TimeoutError:
        raise Halt("TIMEOUT") from None
    except (http.client.HTTPException,OSError):
        raise Halt("NETWORK") from None
    finally:
        conn.close()


def minimal_env():
    allowed={"SYSTEMROOT","WINDIR","SYSTEMDRIVE","USERPROFILE","LOCALAPPDATA","APPDATA",
             "TEMP","TMP","PROGRAMDATA","HOMEDRIVE","HOMEPATH","USERNAME","USERDOMAIN"}
    return {k:v for k,v in os.environ.items() if k.upper() in allowed}


def request(p,text,deadline,stop):
    # The worker accepts exactly one request over inherited handles. No HTTP port or reusable token.
    nonce=secrets.token_hex(24)
    with subprocess.Popen([sys.executable,"-I","-B",str(Path(__file__).resolve()),"--pipe"],
                cwd=ROOT,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
                env=minimal_env(),creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0)) as child:
        packet=encode(dict(p=p,text=text,nonce=nonce))
        end=min(time.monotonic()+100,deadline)
        try:
            while True:
                if stop.is_set():
                    raise Halt("STOP")
                if time.monotonic()>=end:
                    raise Halt("TIMEOUT")
                try:
                    out,_=child.communicate(packet,timeout=.35)
                    break
                except subprocess.TimeoutExpired:
                    packet=None
            if child.returncode:
                raise Halt("GATEWAY")
            result=json.loads(out)
            if result.get("nonce")!=nonce:
                raise Halt("GATEWAY")
            if result.get("error"):
                raise Halt(result["error"])
            return result["answer"],result["count"]
        finally:
            if child.poll() is None:
                child.kill()
                child.communicate()


class Budget:
    def __init__(self,p):
        self.p=validate(p)
        self.calls=self.charged=self.reported=self.estimated=self.responses=0
        self.closed=False

    def stats(self):
        return dict(requests=self.calls,responses=self.responses,units=self.charged,reported=self.reported,
                    estimated_calls=self.estimated,request_limit=self.p["requests"],unit_limit=self.p["tokens"])

    def ask(self,text,deadline,stop,observe=lambda x:None):
        if self.closed or stop.is_set():
            raise Halt("STOP")
        if time.monotonic()>=deadline:
            raise Halt("TIMEOUT")
        reserve=len(encode(payload(self.p,text)[1]))+self.p["output"]+128
        if self.calls>=self.p["requests"] or self.charged+reserve>self.p["tokens"]:
            self.closed=True
            raise Halt("BUDGET")
        self.calls+=1
        self.charged+=reserve
        self.estimated+=1
        observe(self.stats())
        try:
            reply,count=request(self.p,text,deadline,stop)
            self.responses+=1
            if count is not None:
                self.charged+=count-reserve
                self.reported+=count
                self.estimated-=1
            if self.charged>self.p["tokens"]:
                raise Halt("BUDGET")
            if stop.is_set():
                raise Halt("STOP")
            if time.monotonic()>=deadline:
                raise Halt("TIMEOUT")
            return reply
        except Exception:
            self.closed=True
            raise
        finally:
            observe(self.stats())


def worker():
    result={}
    try:
        packet=json.loads(sys.stdin.buffer.read(1000000))
        result["nonce"]=packet["nonce"]
        result["answer"],result["count"]=send(ROOT,packet["p"],packet["text"])
    except Halt as e:
        result["error"]=e.code
    except Exception:
        result["error"]="GATEWAY"
    sys.stdout.buffer.write(encode(result))


if __name__=="__main__":
    if sys.argv[1:]==["--pipe"]:
        worker()
    elif sys.argv[1:]==["--check"]:
        try:
            candidate=validate(json.loads(sys.stdin.buffer.read(8192)))
            valid=vault.fetch(vault.target(ROOT,candidate),check=True)
        except Exception:
            valid=False
        sys.exit(0 if valid else 1)
