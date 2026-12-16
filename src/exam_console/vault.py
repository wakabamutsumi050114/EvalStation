"""Current-user DPAPI. No plaintext file, web input, env or command-line key."""
import ctypes as ct
from ctypes import wintypes as w
import hashlib
import os
from pathlib import Path
import re
import tempfile


class Blob(ct.Structure):
    _fields_=[("size",w.DWORD),("ptr",ct.c_void_p)]


def target(root,profile):
    scope=[str(root.resolve()).casefold(),profile["id"],profile["provider"],profile["base"],profile["model"]]
    return root/"state/api-vault"/(hashlib.sha256("\0".join(scope).encode()).hexdigest()+".dpapi")


def crypt(data,scope,*,decrypt=False):
    if os.name!="nt":
        raise OSError("VAULT_UNAVAILABLE")
    lib=ct.WinDLL("Crypt32",use_last_error=True)
    free=ct.WinDLL("Kernel32").LocalFree
    free.argtypes=[ct.c_void_p]
    free.restype=ct.c_void_p
    fn=lib.CryptUnprotectData if decrypt else lib.CryptProtectData
    ptr=ct.POINTER(Blob)
    fn.argtypes=[ptr,ct.c_void_p,ptr,ct.c_void_p,ct.c_void_p,w.DWORD,ptr]
    fn.restype=w.BOOL
    buffer=ct.create_string_buffer(data)
    salt=ct.create_string_buffer(scope.encode())
    a=Blob(len(data),ct.cast(buffer,ct.c_void_p))
    entropy=Blob(len(scope),ct.cast(salt,ct.c_void_p))
    result=Blob()
    try:
        if not fn(ct.byref(a),None,ct.byref(entropy),None,None,1,ct.byref(result)):
            raise OSError("VAULT_UNAVAILABLE")
        return ct.string_at(result.ptr,result.size)
    finally:
        ct.memset(buffer,0,len(buffer))
        if result.ptr:
            ct.memset(result.ptr,0,result.size)
            free(result.ptr)


def fetch(path,*,check=False):
    if not path.is_file():
        return False if check else None
    if path.is_symlink() or path.stat().st_size>16384:
        raise OSError("VAULT_INVALID")
    value=crypt(path.read_bytes(),path.stem,decrypt=True)
    if not re.fullmatch(rb"[\x21-\x7e]{1,2000}",value):
        raise OSError("VAULT_INVALID")
    return True if check else value.decode("ascii")


def store(path,key):
    if not re.fullmatch(r"[\x21-\x7e]{1,2000}",key):
        raise ValueError("INVALID_KEY")
    cipher=crypt(key.encode("ascii"),path.stem)
    if crypt(cipher,path.stem,decrypt=True)!=key.encode("ascii"):
        raise OSError("VAULT_INVALID")
    path.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as f:
        temp=Path(f.name)
        f.write(cipher)
    try:
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def remove(path):
    path.unlink(missing_ok=True)
