"""Launch a fixed compiler suspended, with a fresh capability-free AppContainer SID."""
import ctypes as c
from ctypes import wintypes as w
import os, subprocess, time, uuid, msvcrt
from types import SimpleNamespace
from .isolation import windows_job

P=c.c_void_p
D=w.DWORD
class Cap(c.Structure):
    _fields_=[('sid',P),('caps',P),('count',D),('reserved',D)]
class Startup(c.Structure):
    _fields_=[('cb',D),('reserved',P),('desktop',P),('title',P),('values',D*7),
              ('flags',D),('show',w.WORD),('size',w.WORD),('reserved2',P),
              ('stdin',P),('stdout',P),('stderr',P),('attrs',P)]
class Info(c.Structure):
    _fields_=[('process',P),('thread',P),('pid',D),('tid',D)]

def launch(root,args,extra_env=None,desktop=r'winsta0\default',memory=2*1024**3,seconds=60):
    """seconds=None: until it ends by itself, for a game the operator plays."""
    kernel=c.WinDLL('kernel32',use_last_error=True)
    def api(name,types,result=w.BOOL,lib=kernel):
        f=getattr(lib,name)
        f.argtypes=types
        f.restype=result
        return f
    def ok(value):
        if not value:
            raise c.WinError(c.get_last_error())
    user=c.WinDLL('userenv')
    profile='HADS.Compile.'+uuid.uuid4().hex
    create_profile=api('CreateAppContainerProfile',[w.LPCWSTR]*3+[P,D,P],c.c_long,user)
    adv=c.WinDLL('advapi32',use_last_error=True)
    sid=P()
    if create_profile(profile,profile,profile,None,0,c.byref(sid)):
        raise OSError('AppContainer unavailable')
    init=api('InitializeProcThreadAttributeList',[P,D,D,P])
    attr=api('UpdateProcThreadAttribute',[P,D,c.c_size_t,P,c.c_size_t,P,P])
    create=api('CreateProcessW',[w.LPCWSTR,w.LPWSTR,P,P,w.BOOL,D,P,w.LPCWSTR,P,P])
    close=api('CloseHandle',[P])
    attrs=None
    sidtext=w.LPWSTR()
    try:
        ok(api('ConvertSidToStringSidW',[P,P],lib=adv)(sid,c.byref(sidtext)))
        system=os.environ['SystemRoot']
        for folder,rights in [(root,'RX'),(root/'out','M')]:
            subprocess.run([system+r'\System32\icacls.exe',str(folder),'/grant',
                            '*'+sidtext.value+':(OI)(CI)'+rights,'/T','/Q'],check=True,
                           capture_output=True,timeout=25,creationflags=subprocess.CREATE_NO_WINDOW)
        size=c.c_size_t()
        init(None,2,0,c.byref(size))
        buf=c.create_string_buffer(size.value)
        ok(init(buf,2,0,c.byref(size)))
        attrs=c.addressof(buf)
        caps=Cap(sid,None,0,0)
        ok(attr(attrs,0,0x20009,c.byref(caps),c.sizeof(caps),None,None))
        env={'SystemRoot':system,'TEMP':str(root/'out'),'TMP':str(root/'out'),'WINDIR':system}
        env.update({k:os.environ[k] for k in ('LOCALAPPDATA','APPDATA','USERPROFILE','ProgramData')})
        # Fixed tool settings only (e.g. INCLUDE for the C++ compiler), chosen by HADS, never by a model.
        env.update(extra_env or {})
        block=c.create_unicode_buffer('\0'.join(k+'='+v for k,v in sorted(env.items()))+'\0')
        (root/'stdin').touch()
        with open(root/'stdin','rb') as inp,open(root/'diagnostics','wb') as log:
            handles=(P*2)(*[msvcrt.get_osfhandle(f.fileno()) for f in (inp,log)])
            ok(attr(attrs,0,0x20002,handles,c.sizeof(handles),None,None))
            si=Startup(cb=c.sizeof(Startup),flags=256,stdin=handles[0],stdout=handles[1],stderr=handles[1],attrs=attrs)
            pi=Info()
            place=c.create_unicode_buffer(desktop)
            si.desktop=c.addressof(place)
            try:
                for h in handles: os.set_handle_inheritable(h,True)
                ok(create(args[0],c.create_unicode_buffer(subprocess.list2cmdline(args)),None,None,True,
                          0x08080404,block,str(root),c.byref(si),c.byref(pi)))
            finally:
                for h in handles: os.set_handle_inheritable(h,False)
            release=None
            try:
                release=windows_job(SimpleNamespace(_handle=pi.process),memory,45 if seconds==60 and memory==2*1024**3 else 864000 if seconds is None else seconds*24)
                if api('ResumeThread',[P],D)(pi.thread)==0xffffffff:
                    raise OSError('Cannot start isolated compiler')
                wait=api('WaitForSingleObject',[P,D],D)
                end=None if seconds is None else time.monotonic()+seconds
                while end is None or time.monotonic()<end:
                    if wait(pi.process,200)==0:
                        code=D()
                        ok(api('GetExitCodeProcess',[P,P])(pi.process,c.byref(code)))
                        return code.value
                    if os.fstat(log.fileno()).st_size>8*1024**2:
                        raise ValueError('Compiler output limit')
                raise TimeoutError('Compiler deadline')
            finally:
                if release: release()
                else: api('TerminateProcess',[P,D])(pi.process,1)
                api('WaitForSingleObject',[P,D],D)(pi.process,5000)
                close(pi.thread)
                close(pi.process)
    finally:
        if attrs: api('DeleteProcThreadAttributeList',[P],None)(attrs)
        if sidtext: api('LocalFree',[P],P)(sidtext)
        api('FreeSid',[P],P,adv)(sid)
        api('DeleteAppContainerProfile',[w.LPCWSTR],c.c_long,user)(profile)
