"""All sessions, submissions, API responses and secrets are synthetic. No external calls."""
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import timedelta
from http.server import BaseHTTPRequestHandler,HTTPServer
from unittest.mock import patch
from urllib.request import Request, build_opener, ProxyHandler
from urllib.error import HTTPError

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT),str(ROOT/"src")]
from exam_console import gateway as gw, vault, quick, api_runner as runner
from exam_console.model_control import operate
from exam_console.offline import fixture_service
from exam_console.race import Race
from exam_console.server import ConsoleServer
from exam_console.api import ConsoleApi, LiteApi

LOCAL=dict(name="Fixture",provider="local",base="http://127.0.0.1:11434/v1",model="fixture",
           effort="default",tokens=200000,requests=12,output=1024)
P=dict(LOCAL,id="api-"+"a"*16)
CLOUD=dict(P,base="https://api.example.org/v1",provider="compatible")
SID="es6-"+"b"*16
PAPER="MIDNIGHT-01"


class Cases(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory(prefix="eval api ")
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)
        self.q=Race(self.root,lambda:False)
        self.auth=dict(operator=self.q.operator)
        self.stop=threading.Event()

    def add(self,config=LOCAL):
        mid=operate(self.q,dict(**self.auth,action="register",profile=config))["id"]
        return gw.registry(self.root)[mid]

    def test_addresses(self):
        for url in ("http://example.com","https://a.example/path?key=bad","https://x@a.example",
                    "https://127.0.0.1","https://a.example/../x","https://a.example/#","file:///untrusted"):
            with self.assertRaises(ValueError):
                gw.validate(dict(CLOUD,base=url))
        with self.assertRaises(ValueError):
            gw.validate(dict(P,base="http://127.0.0.1:18129/v1"))
        with patch.object(gw.socket,'getaddrinfo',return_value=[(0,0,0,0,("127.0.0.1",443))]):
            with self.assertRaisesRegex(gw.Halt,'DENIED'):
                gw.public_ip('api.example.org')
        for bad in (dict(tokens=True),dict(requests=0),dict(effort='max'),dict(key="test"),dict(output=0)):
            with self.assertRaises(ValueError):
                gw.validate(dict(P,**bad))

    @unittest.skipUnless(os.name=="nt","requires Windows")
    def test_vault(self):
        path=vault.target(self.root,CLOUD)
        key=secrets.token_hex(32)
        vault.store(path,key)
        self.assertTrue(vault.fetch(path,check=True))
        self.assertTrue(vault.fetch(path)==key)
        self.assertTrue(key.encode() not in path.read_bytes())
        other=vault.target(self.root,dict(CLOUD,base="https://other.example"))
        shutil.copyfile(path,other)
        self.assertFalse(gw.ready(self.root,dict(CLOUD,base="https://other.example")))
        vault.remove(path)
        self.assertFalse(gw.ready(self.root,CLOUD))

    def test_protocols(self):
        for kind in ("compatible","openai","anthropic","gemini"):
            p=dict(CLOUD,provider=kind)
            suffix,body=gw.payload(p,"hi")
            if kind=="anthropic":
                self.assertEqual(suffix,"/messages")
                response=dict(content=[dict(type="text",text="ok")],usage=dict(input_tokens=6,output_tokens=4))
            elif kind=="gemini":
                self.assertEqual(suffix,"/models/fixture:generateContent")
                response=dict(candidates=[dict(content=dict(parts=[dict(text="ok")]))],usageMetadata=dict(totalTokenCount=10))
            else:
                self.assertIn("max_completion_tokens" if kind=="openai" else "max_tokens",body)
                response=dict(choices=[dict(message=dict(content="ok"))],usage=dict(total_tokens=10))
            with patch.object(gw,'Direct') as cls,patch.object(vault,'fetch',return_value="opaque-fixture"):
                http=cls.return_value
                r=http.getresponse.return_value
                r.status=200
                r.read.return_value=gw.encode(response)
                self.assertEqual(gw.send(self.root,p,"hi"),("ok",10))
                args=http.request.call_args.args
                self.assertEqual(args[1],"/v1"+suffix)
                self.assertNotIn(b"opaque-fixture",args[2])
                self.assertIn({"anthropic":"x-api-key","gemini":"x-goog-api-key"}.get(kind,"Authorization"),args[3])
                r.status=307
                with self.assertRaisesRegex(gw.Halt,'DENIED'):
                    gw.send(self.root,p,"hi")
                r.status=401
                with self.assertRaisesRegex(gw.Halt,'AUTH'):
                    gw.send(self.root,p,"hi")

    def test_worker_failure_has_no_key(self):
        with patch.object(gw,"Direct") as cls,patch.object(vault,"fetch",return_value="opaque-fixture"):
            response=cls.return_value.getresponse.return_value
            response.status=200
            response.read.return_value=gw.encode(dict(choices=[dict(message=dict(content="opaque-fixture"))]))
            with self.assertRaisesRegex(gw.Halt,"RESPONSE"):
                gw.send(self.root,CLOUD,"test")
        with patch.object(gw,"request",side_effect=gw.Halt("AUTH")) as relay:
            b=gw.Budget(P)
            with self.assertRaisesRegex(gw.Halt,"AUTH"):
                b.ask("test",time.monotonic()+5,self.stop)
            with self.assertRaisesRegex(gw.Halt,"STOP"):
                b.ask("retry",time.monotonic()+5,self.stop)
            self.assertEqual(relay.call_count,1)

    def test_budget(self):
        deadline=time.monotonic()+30
        with patch.object(gw,"request",return_value=("ok",None)) as transport:
            b=gw.Budget(dict(P,requests=1))
            b.ask("hi",deadline,self.stop)
            self.assertGreater(b.charged,b.p["output"])
            with self.assertRaisesRegex(gw.Halt,"BUDGET"):
                b.ask("again",deadline,self.stop)
            self.assertEqual(transport.call_count,1)
            with self.assertRaisesRegex(gw.Halt,"BUDGET"):
                gw.Budget(P).ask("x"*200000,deadline,self.stop)
            with self.assertRaisesRegex(gw.Halt,"TIMEOUT"):
                gw.Budget(P).ask("hi",0,self.stop)
            transport.return_value=("ok",210000)
            with self.assertRaisesRegex(gw.Halt,"BUDGET"):
                gw.Budget(P).ask("hi",deadline,self.stop)
            self.stop.set()
            with self.assertRaisesRegex(gw.Halt,"STOP"):
                gw.Budget(P).ask("hi",deadline,self.stop)
            self.assertEqual(transport.call_count,2)
        with patch.dict(os.environ,{"FIXTURE_KEY":"sample","NODE_OPTIONS":"sample","WSLENV":"sample"}):
            self.assertFalse(set(gw.minimal_env()) & {"FIXTURE_KEY","NODE_OPTIONS","WSLENV"})

    def test_http_and_control_code(self):
        api=ConsoleApi(port=0,domain="127.0.0.1:18123",state_dir=str(self.root/"state"),answers_dir=str(self.root/"answers"))
        api.races=self.q
        server=ConsoleServer(("127.0.0.1",0),api,verbose=False)
        port=server.server_address[1]
        server.allowed_hosts.add("127.0.0.1:"+str(port))
        server.allowed_origins.add("http://127.0.0.1:"+str(port))
        threading.Thread(target=server.serve_forever,kwargs={"poll_interval":.05},daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        url="http://127.0.0.1:"+str(port)
        client=build_opener(ProxyHandler({}))
        for route in ("/station","/models","/models.js","/models.css"):
            with client.open(url+route,timeout=5) as response:
                self.assertNotIn(self.q.operator.encode(),response.read())
        def send(data,origin=url):
            # A forbidden origin is rejected before the server reads a body.
            # Use an empty POST to receive the 403 reliably on Windows.
            req=Request(url+"/api/models",b"" if data is None else gw.encode(data),headers={"Origin":origin,"X-Exam-Console":"1","Content-Type":"application/json"})
            with client.open(req,timeout=5) as r:
                return json.load(r)
        with self.assertRaises(HTTPError):
            send(dict(action='profiles'))
        with self.assertRaises(HTTPError) as forbidden:
            send(None,"https://elsewhere.example")
        with forbidden.exception as error:
            self.assertEqual(error.code,403)
            self.assertEqual(json.load(error)["error"]["code"],"BAD_ORIGIN")
        send(dict(**self.auth,action="register",profile=LOCAL))
        r=send(dict(**self.auth,action="profiles"))
        self.assertTrue(r["profiles"][0]["ready"])
        self.assertNotIn(self.q.operator,json.dumps(r))

        server.lite=True
        with patch("exam_console.api.build_service", side_effect=AssertionError("unexpected sandbox")):
            server.api=LiteApi(self.root)
        server.api.races=self.q
        with client.open(url+"/lite",timeout=5) as reply:
            self.assertIn(b'id="quiz"',reply.read())
        self.assertTrue(send(dict(**self.auth, action="profiles"))["ok"])
        for path in ("/station", "/models", "/api/race", "/api/examiner", "/api/health"):
            with self.assertRaises(HTTPError) as blocked:
                client.open(url+path, timeout=5)
            with blocked.exception as res:
                self.assertEqual(res.code,404)
        with self.assertRaises(HTTPError) as blocked:
            client.open(Request(url+"/api/race", b""),timeout=5)
        with blocked.exception as res:
            self.assertEqual(res.code,404)

    def test_pipe_and_quick(self):
        received=[]
        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*args):
                pass
            def do_POST(self):
                data=json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                received.append((self.path,self.headers.get("Authorization"),data))
                prompt=data["messages"][0]["content"]
                maker=quick.make_desk if prompt.startswith("值班简报") else quick.make
                answer=maker("260415")[1]
                time.sleep(.5)
                out=gw.encode(dict(choices=[dict(message=dict(content=json.dumps(answer)))],usage=dict(total_tokens=99)))
                self.send_response(200)
                self.send_header("Content-Length",str(len(out)))
                self.end_headers()
                self.wfile.write(out)
        # Never contact an installed model. Own a temporary loopback socket or fail closed.
        for port in (11434,1234):
            try:
                class Local(HTTPServer):
                    allow_reuse_address=False
                server=Local(("127.0.0.1",port),Handler)
                break
            except OSError:
                pass
        else:
            self.fail("Local fixture ports busy. No requests sent.")
        threading.Thread(target=server.serve_forever,kwargs={"poll_interval":.05},daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        p=self.add(dict(LOCAL,base=f"http://127.0.0.1:{port}/v1"))
        body=dict(**self.auth,action="quick",id=p["id"],expected=p,seed="260415")
        with self.assertRaises(ValueError):
            operate(self.q,body)
        r=operate(self.q,dict(body,confirm="发送一次"))
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["result"]["total"],100)
        self.assertEqual(r["usage"]["reported"],99)
        self.assertEqual(len(received),1)
        self.assertEqual(received[0][:2],("/v1/chat/completions",None))
        with self.assertRaises(ValueError):
            operate(self.q,dict(body,quiz="invalid",confirm="发送一次"))
        r=operate(self.q,dict(body,quiz="desk",confirm="发送一次"))
        self.assertEqual(r["result"]["total"],100)
        self.assertEqual(r["result"]["paper"],"D1-260415")
        self.assertEqual(len(received),2)
        for _,_,packet in received:
            self.assertNotIn("tools",packet)
        self.assertNotIn(self.q.operator,json.dumps(received))
        self.assertFalse((self.root/"reports").exists())

    def test_profile_revision_and_cleanup(self):
        p=self.add()
        expected=dict(**self.auth,engine="api",models=[p["id"]],expected=[p],paper=PAPER,minutes=5)
        with patch.object(self.q,"checks",return_value=[dict(passed=True)]):
            ticket=self.q.control(dict(expected,action="check"))["ticket"]
            operate(self.q,dict(**self.auth,action="limits",id=p["id"],output=1024,tokens=100000,requests=5))
            with self.assertRaises(ValueError):
                self.q.control(dict(expected,action="start",ticket=ticket,confirm="开考"))
        with self.assertRaises(ValueError):
            operate(self.q,dict(**self.auth,action="quick",expected=p,seed="260415",id=p["id"],confirm="发送一次"))
        self.assertFalse(self.q.active())
        operate(self.q,dict(**self.auth,action="forget",id=p["id"],confirm=p["name"]))
        self.assertEqual(gw.registry(self.root),{})

    def test_wsl_command_contract(self):
        from examctl.cli import _build_parser
        parser=_build_parser()
        command="python -c 'print(42)'"
        def ctl(kind,*args,**kwargs):
            a=parser.parse_args([kind,"--session",SID,*args])
            self.assertEqual(a.session,SID)
            self.assertEqual(a.argv,["--","sh","-c",command])
            return dict(exit_code=0,stdout="42")
        self.assertIn("42",runner.action(ctl,dict(tool="exam_exec",command=command),70))
        for name,args in [("submit",["--allow-empty","--reason","incomplete API exam"]),
                          ("import",["--package","/mnt/c/test dir"]),
                          ("destroy",["--force-reason","cleanup"]),("verify-residue",[])]:
            self.assertEqual(parser.parse_args([name,"--session",SID,*args]).session,SID)

    def test_no_unapproved_tools(self):
        def forbidden(*args,**kwargs):
            self.fail("unexpected host call")
        for v in [dict(tool="run"),dict(tool="exam_read",path="/etc/hosts"),
                  dict(tool="exam_read",path="/workspace/../foo"),dict(tool="exam_exec",command="echo",model="other"),
                  dict(tool="exam_write",path="/workspace/task/TASK.md",content="hello")]:
            self.assertIn("Invalid",runner.action(forbidden,v,60))
        with self.assertRaises(gw.Halt):
            runner.clock({"status":"active","session_id":SID,"sandbox_id":"fixture","expires_at":runner.now().isoformat()},SID,"fixture",5)

    def formal(self,fail=None):
        p=self.add()
        root=self.root
        (root/"scripts").mkdir()
        shutil.copyfile(ROOT/"scripts/midnight.py",root/"scripts/midnight.py")
        shutil.copytree(ROOT/"packages"/PAPER,root/"packages"/PAPER)
        ops=[]
        class Fixture:
            def __init__(self,root,sid):
                self.sid=sid
                self.doc=b'{}'
            def __call__(self,action,*args,stdin=None,**kwargs):
                ops.append(action)
                sid=self.sid
                if action=="create":return dict(sandbox_id="fixture",network=dict(defaultAction="deny",egress=[]))
                if action=="import":
                    if args!=("--package","/fixture/packages/"+PAPER):
                        raise AssertionError("unexpected fixture package path")
                    return dict(files=9)
                if action=="status":return dict(status="active",session_id=sid,sandbox_id="fixture",expires_at=(runner.now()+timedelta(minutes=90)).isoformat())
                if action=="cat":return dict(content="test task")
                if action=="write":
                    self.doc=stdin
                    return dict(bytes=len(stdin))
                if action=="submit":
                    self.service=fixture_service(root,self.doc,sid)
                    return self.service.submit(sid,reason="incomplete" if "--reason" in args else None)
                if action=="verify-answers":return self.service.verify_answers(sid)
                if action=="destroy":
                    self.service.store.save(dict(session_id=sid,status="destroyed"))
                    return dict(confirmed_gone=True)
                if action=="verify-residue":return dict(ok=fail!="residue")
                raise AssertionError(action)
        text=(root/"packages"/PAPER/"template.json").read_text(encoding="utf8")
        replies=iter([dict(tool="exam_read",path="/workspace/task/TASK.md"),
                      dict(tool="exam_write",path="/workspace/predictions.json",content=text),
                      dict(tool="exam_submit")])
        def answer(*args):
            if fail=="auth": raise gw.Halt("AUTH")
            return json.dumps(next(replies)),210
        cfg=dict(**self.auth,engine="api",paper=PAPER,minutes=5,models=[p["id"]],expected=[p])
        with patch.object(self.q,"checks",return_value=[dict(passed=True)]),patch.object(runner,"Bridge",Fixture),patch.object(runner,"linux_path",return_value="/fixture/packages/"+PAPER),patch.object(gw,"request",side_effect=answer):
            ticket=self.q.control(dict(cfg,action="check"))["ticket"]
            self.q.control(dict(cfg,action="start",confirm="开考",ticket=ticket))
            deadline=time.monotonic()+20
            while self.q.active() and time.monotonic()<deadline:
                time.sleep(.05)
            self.assertFalse(self.q.active())
            self.assertEqual(ops[-2:],["destroy","verify-residue"])
            if fail=="auth":
                self.assertIn("import",ops)
                evidence=json.loads(next((root/"reports/evidence").glob("*/*/summary.json")).read_bytes())
                self.assertTrue(evidence["imported"])
                self.assertIn("AUTH",evidence["errors"])
                self.assertEqual(json.loads((next((root/"answers").glob("*/submission.json"))).read_bytes())["mode"],"operator")
            self.assertNotIn(p["base"],self.q.journal.read_text(encoding="utf8"))
            report=self.q.status()["brief"]["rows"][0]
            if fail=="residue":
                self.assertTrue(report["checks"]["scoring_ok"])
                self.assertFalse(report["checks"]["residue_ok"])
            if fail:
                self.assertIsNone(report["grade"])
                self.assertEqual(report["state"],"failed")
            else:
                self.assertEqual(report["result"],"graded",report)
                self.assertEqual(report["usage"]["requests"],3)
                self.assertEqual(report["usage"]["reported"],630)
                self.assertNotIn(self.q.operator,self.q.journal.read_text(encoding="utf8"))
                frozen=root/"answers"/report["id"]/"frozen/predictions.json"
                frozen.write_bytes(b"{}")
                self.assertIsNone(self.q.status()["brief"]["rows"][0]["grade"])

    def test_formal(self):
        self.formal()

    def test_bad_auth(self):
        self.formal("auth")

    def test_residue(self):
        self.formal("residue")


if __name__=="__main__":
    unittest.main(verbosity=2)
