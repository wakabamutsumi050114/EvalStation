"""Build Windows x64 exclusively from the scanned source and a pinned CPython ZIP."""
import argparse
import hashlib
import io
from pathlib import Path
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import build_release

PY_URL = "https://www.python.org/ftp/python/3.14.11/python-3.14.11-embed-amd64.zip"
PY_HASH = "52b9775fe08eb7344068fb2ea161482cd78fdccbbe921603271cd60aaaec5964"
NAME = "EvalStation-v0.2.0-beta.1"
ENTRY = "启动考试.cmd"


def runtime_files(blob):
    if hashlib.sha256(blob).hexdigest() != PY_HASH:
        raise ValueError("Unexpected CPython archive. Download " + PY_URL)
    with zipfile.ZipFile(io.BytesIO(blob)) as py:
        return {"app/runtime/python/" + k: py.read(k) for k in py.namelist()}


def build(archive):
    runtime = runtime_files(archive.read_bytes())
    dist = ROOT / "dist"
    dist.mkdir(exist_ok=True)
    source = dist / (NAME + "-source.zip")
    target = dist / (NAME + "-windows-x64.zip")
    report = build_release.build(ROOT,source,public=True)
    if not report["ok"]:
        raise ValueError(report["blocking"])
    raw = source.read_bytes()
    if hashlib.sha256(raw).hexdigest() != report["output_sha256"]:
        raise ValueError("Source changed")
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        files = {"app/" + k: z.read(k) for k in z.namelist()}
        start = z.read(ENTRY).replace(b'%~dp0"', b'%~dp0app"')
        if start.count(b'%~dp0app"') != 1:
            raise ValueError("Launcher path mismatch")
        guard = (b'if not exist "runtime\\python\\python.exe" (\r\n'
                 b'    echo {"passed":false,"error":"runtime_incomplete","next":"Extract the full portable ZIP again."}\r\n'
                 b'    if "%~1"=="" pause\r\n    exit /b 16\r\n)\r\n')
        start = start.replace(b'title EvalStation', guard + b'title EvalStation')
        files[ENTRY] = start
        files["Start-Here.html"] = z.read("Start-Here.html")
        files["AGENTS.md"] = z.read("docs/portable-agent.md")
        files["先读我.txt"] = b"\xef\xbb\xbf" + z.read("docs/portable-quickstart.md")
    files.update(runtime)
    with tempfile.TemporaryDirectory(dir=dist) as folder:
        tmp = Path(folder) / target.name
        with zipfile.ZipFile(tmp,"w") as out:
            for name, data in sorted(files.items()):
                entry = zipfile.ZipInfo(name, (2026,12,16,0,0,0))
                entry.create_system = 3
                entry.external_attr = 0o100644 << 16
                out.writestr(entry,data,compress_type=zipfile.ZIP_DEFLATED,compresslevel=9)
        with zipfile.ZipFile(tmp) as z:
            if sorted(files) != sorted(z.namelist()) or any(z.read(k)!=v for k,v in files.items()):
                raise ValueError("Portable verification failed")
        tmp.replace(target)
    (dist / "Start-Here.html").write_bytes(files["Start-Here.html"])
    outputs = [target, source, dist / "Start-Here.html"]
    digest = "".join(hashlib.sha256(p.read_bytes()).hexdigest()+"  "+p.name+"\n" for p in outputs)
    (dist / "SHA256SUMS.txt").write_text(digest,encoding="ascii",newline="\n")
    print(digest)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path, help=PY_URL)
    build(parser.parse_args().archive)
