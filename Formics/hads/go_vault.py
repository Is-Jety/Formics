"""Only the HADS-specific Windows Generic Credential. Never enumerate credentials."""
import ctypes as ct
from ctypes import wintypes as w

TARGET='HADS.OpenCode.Go'
GENERIC=1
LOCAL_MACHINE=2  # same Windows user, this PC, across logons
NOT_FOUND=1168

class Credential(ct.Structure):
    _fields_=[('Flags',w.DWORD),('Type',w.DWORD),('TargetName',w.LPWSTR),
              ('Comment',w.LPWSTR),('LastWritten',w.FILETIME),('CredentialBlobSize',w.DWORD),
              ('CredentialBlob',ct.c_void_p),('Persist',w.DWORD),('AttributeCount',w.DWORD),
              ('Attributes',ct.c_void_p),('TargetAlias',w.LPWSTR),('UserName',w.LPWSTR)]

Ptr=ct.POINTER(Credential)

def api():
    lib=ct.WinDLL('advapi32',use_last_error=True)
    for name,params in [('CredReadW',[w.LPCWSTR,w.DWORD,w.DWORD,ct.POINTER(Ptr)]),
                        ('CredWriteW',[Ptr,w.DWORD]),('CredDeleteW',[w.LPCWSTR,w.DWORD,w.DWORD])]:
        fn=getattr(lib,name)
        fn.argtypes=params
        fn.restype=w.BOOL
    lib.CredFree.argtypes=[ct.c_void_p]
    lib.CredFree.restype=None
    return lib

def load():
    from .free_provider import valid_key
    lib=api()
    item=Ptr()
    if not lib.CredReadW(TARGET,GENERIC,0,ct.byref(item)):
        if ct.get_last_error()==NOT_FOUND:
            return None
        raise OSError('Windows credential unavailable')
    try:
        row=item.contents
        n=row.CredentialBlobSize
        if not row.CredentialBlob or not 32<=n<=2048 or n%2:
            raise ValueError('Invalid saved key')
        key=ct.string_at(row.CredentialBlob,n).decode('utf-16-le')
        if not valid_key(key):
            raise ValueError('Invalid saved key')
        return key
    finally:
        lib.CredFree(item)

def save(key):
    from .free_provider import valid_key
    if not valid_key(key):
        raise ValueError('Check key format')
    buf=ct.create_string_buffer(key.encode('utf-16-le'))
    try:
        row=Credential(Type=GENERIC,TargetName=TARGET,UserName='OpenCode Go',
                       CredentialBlob=ct.addressof(buf),CredentialBlobSize=ct.sizeof(buf)-1,
                       Persist=LOCAL_MACHINE)
        if not api().CredWriteW(ct.byref(row),0):
            raise OSError('Could not save credential')
    finally:
        ct.memset(buf,0,ct.sizeof(buf))

def remove():
    if not api().CredDeleteW(TARGET,GENERIC,0) and ct.get_last_error()!=NOT_FOUND:
        raise OSError('Could not remove credential')


# ---------------------------------------------------------------- keys for other agents (Connections)
# One generic credential per added agent, target "Formics.Agent.<id>". Never enumerated, never displayed.

def valid_secret(key):
    return isinstance(key, str) and 8 <= len(key) <= 2048 and key.isprintable() and not any(c.isspace() for c in key)


def load_secret(target):
    lib=api()
    item=Ptr()
    if not lib.CredReadW(target,GENERIC,0,ct.byref(item)):
        if ct.get_last_error()==NOT_FOUND:
            return None
        raise OSError('Windows credential unavailable')
    try:
        row=item.contents
        n=row.CredentialBlobSize
        if not row.CredentialBlob or not 16<=n<=4096 or n%2:
            raise ValueError('Invalid saved key')
        key=ct.string_at(row.CredentialBlob,n).decode('utf-16-le')
        if not valid_secret(key):
            raise ValueError('Invalid saved key')
        return key
    finally:
        lib.CredFree(item)


def save_secret(target,key,user='Formics agent'):
    if not valid_secret(key):
        raise ValueError('Check the key: 8-2048 characters, no spaces')
    buf=ct.create_string_buffer(key.encode('utf-16-le'))
    try:
        row=Credential(Type=GENERIC,TargetName=target,UserName=user,CredentialBlob=ct.addressof(buf),
                       CredentialBlobSize=ct.sizeof(buf)-1,Persist=LOCAL_MACHINE)
        if not api().CredWriteW(ct.byref(row),0):
            raise OSError('Could not save credential')
    finally:
        ct.memset(buf,0,ct.sizeof(buf))


def remove_secret(target):
    if not api().CredDeleteW(target,GENERIC,0) and ct.get_last_error()!=NOT_FOUND:
        raise OSError('Could not remove credential')
