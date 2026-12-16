"""Offline receipt check for SRE-BENCH 04. Never extract or execute candidate code."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import ntpath
import stat
import tempfile
import zipfile
import zlib

REQUIRED = ('REPORT.md','RESULTS.json','SHOWCASE.md','SOLUTION/drum.py')
MAX_BYTES = 50 * 1024**2


def reserved(component):
    if hasattr(ntpath,'isreserved'):
        return ntpath.isreserved(component)
    from pathlib import PureWindowsPath
    return PureWindowsPath(component).is_reserved()


def validate(path, expected=None):
    report = dict(ok=False, sha256=None, file_count=0, required={}, results_json_valid=False, errors=[])
    try:
        if path.is_symlink() or not path.is_file():
            raise ValueError('missing_submission')
        size = path.stat().st_size
        if not 0 < size <= MAX_BYTES:
            raise ValueError('empty_or_oversize')
        with path.open('rb') as stream:
            digest = hashlib.file_digest(stream,'sha256').hexdigest()
            report.update(sha256=digest, bytes=size)
            if expected is not None and expected.lower()!=digest:
                raise ValueError('seal_mismatch')
            stream.seek(0)
            with zipfile.ZipFile(stream) as archive:
                members=archive.infolist()
                total=sum(m.file_size for m in members)
                if not 0 < len(members) <= 2000 or total > MAX_BYTES:
                    raise ValueError('archive_limits')
                report['total_uncompressed_bytes']=total
                names=set()
                for m in members:
                    name=m.filename.removesuffix('/')
                    if (m.orig_filename!=m.filename or '\\' in name or ':' in name
                            or any(x in ('','.','..') or x.endswith((' ','.')) or reserved(x)
                                   for x in name.split('/'))
                            or stat.S_IFMT(m.external_attr >> 16) not in (0,stat.S_IFREG,stat.S_IFDIR)
                            or m.flag_bits & 1 or name.casefold() in names):
                        raise ValueError('invalid_or_duplicate_member')
                    names.add(name.casefold())
                    if m.is_dir(): continue
                    report['file_count']+=1
                    if name in REQUIRED:
                        if not m.file_size: raise ValueError('empty_required_member')
                        report['required'][name]=m.file_size
                if not set(REQUIRED).issubset(report['required']):
                    raise ValueError('missing_required_member')
                if archive.testzip() is not None: raise ValueError('corrupt_zip')
                if report['required']['RESULTS.json']>4*1024**2:
                    raise ValueError('results_too_large')
                obj=json.loads(archive.read('RESULTS.json').decode('utf-8-sig'))
                if not isinstance(obj,dict) or not obj: raise ValueError('invalid_results')
                report['results_json_valid']=True
        report['ok']=True
    except (OSError,zipfile.BadZipFile,NotImplementedError,RuntimeError,EOFError,zlib.error,ValueError) as exc:
        code=str(exc)
        report['errors'].append(code if code in ('missing_submission','empty_or_oversize','seal_mismatch',
            'archive_limits','invalid_or_duplicate_member','empty_required_member','missing_required_member',
            'corrupt_zip','results_too_large','invalid_results') else 'unreadable_zip_or_results')
    return report


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--zip',required=True,type=Path)
    p.add_argument('--sha256',help='Expected SHA-256 of submission.zip in frozen manifest')
    p.add_argument('--out',type=Path)
    args=p.parse_args()
    report=validate(args.zip,args.sha256)
    text=json.dumps(report,ensure_ascii=False)
    if args.out:
        if args.out.resolve()==args.zip.resolve() or args.out.suffix.lower()!='.json':
            p.error('choose a separate JSON report')
        args.out.parent.mkdir(exist_ok=True,parents=True)
        with tempfile.NamedTemporaryFile(dir=args.out.parent,delete=False,mode='w',encoding='utf-8') as temp:
            temp.write(text+'\n')
        os.replace(temp.name,args.out)
    print(text)
    return 0 if report['ok'] else 2

if __name__=='__main__':
    raise SystemExit(main())
