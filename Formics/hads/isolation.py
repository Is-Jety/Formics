"""Limit the fixed verifier before any candidate data reaches its stdin."""
import ctypes
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from .workspace import require


def windows_job(process, memory,seconds=2,*,tree=False):
    from ctypes import wintypes as w
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    size = ctypes.c_size_t

    class Basic(ctypes.Structure):
        _fields_ = [('process_time', ctypes.c_int64), ('job_time', ctypes.c_int64),
                    ('flags', w.DWORD), ('min_ws', size), ('max_ws', size),
                    ('active', w.DWORD), ('affinity', size), ('priority', w.DWORD),
                    ('scheduler', w.DWORD)]

    class Limits(ctypes.Structure):
        _fields_ = [('basic', Basic), ('io', ctypes.c_uint64*6), ('process_memory', size),
                    ('job_memory', size), ('peak_process', size), ('peak_job', size)]

    def api(name, args, result=w.BOOL):
        f=getattr(kernel,name)
        f.argtypes=args
        f.restype=result
        return f

    create=api('CreateJobObjectW',[w.LPVOID,w.LPCWSTR],w.HANDLE)
    configure=api('SetInformationJobObject',[w.HANDLE,ctypes.c_int,w.LPVOID,w.DWORD])
    assign=api('AssignProcessToJobObject',[w.HANDLE,w.HANDLE])
    close=api('CloseHandle',[w.HANDLE])
    job=create(None,None)
    if not job:
        raise ctypes.WinError(ctypes.get_last_error())
    limits=Limits()
    # Kill on close, per-process memory, active process count and CPU time.
    limits.basic.flags=0x2000 | 0x100 | 0x8 | 0x2
    limits.basic.active=8 if tree else 1
    if tree:
        limits.basic.flags |= 0x200
        limits.job_memory=memory
    limits.basic.process_time=seconds*10_000_000
    limits.process_memory=memory
    if not configure(job,9,ctypes.byref(limits),ctypes.sizeof(limits)) or not assign(job,int(process._handle)):
        err=ctypes.get_last_error()
        close(job)
        raise ctypes.WinError(err)
    return lambda: close(job)


def isolated(payload, timeout=5):
    require(len(payload)<=131072,"Validation payload too large")
    env={k:v for k,v in os.environ.items() if k.upper() in ('SYSTEMROOT','WINDIR')}
    with tempfile.TemporaryDirectory() as folder:
        args=[sys._base_executable,'-I','-S','-B',str(Path(__file__).with_name('contracts.py').resolve())]
        with subprocess.Popen(args,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
                              cwd=folder,env=env,close_fds=True,
                              creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0)) as p:
            release=None
            try:
                if os.name=='nt':
                    release=windows_job(p,128*1024*1024)
                else:
                    import resource
                    resource.prlimit(p.pid,resource.RLIMIT_AS,(128*1024**2,)*2)
                    resource.prlimit(p.pid,resource.RLIMIT_CPU,(2,2))
                out,_=p.communicate(payload,timeout=timeout)
                require(p.returncode==0 and len(out)<=4096,'Independent contract failed')
                return out
            except subprocess.TimeoutExpired as e:
                raise ValueError('Verification timed out') from e
            except OSError as e:
                raise ValueError('Could not enforce verifier isolation') from e
            finally:
                if p.poll() is None:
                    p.kill()
                    p.wait()
                if release:
                    release()
