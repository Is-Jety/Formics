"""C++ compile-only check (phase 3 of docs/EXTERNAL-TOOLS.md).

Runs the operator-enrolled MSVC compiler with /Zs (syntax and semantic check, no object, no link, no
execution of project code) inside a fresh capability-free AppContainer with job limits (lowbox.py).
Only the project's C++ sources and headers are staged. The compiler, its headers and the Windows SDK
headers are read from their install folders. Diagnostics are reduced to project-relative locations,
codes and messages; absolute paths never reach prompts.

Used by profiles.checks for .cpp/.cc/.cxx/.h/.hpp files when MSVC is enrolled in the project. Errors
become a normal rejection, so the next attempt receives them as feedback."""
import re
import tempfile
from pathlib import Path, PurePosixPath
from . import capabilities
from .workspace import require

SOURCES=('.cpp','.cc','.cxx')
HEADERS=('.h','.hpp','.hh','.hxx','.inl')
CPP=SOURCES+HEADERS
LINE=re.compile(r'^(?P<file>[^\s(][^(]*)\((?P<line>\d+)(?:,(?P<col>\d+))?\)\s*:\s*(?P<level>fatal error|error|warning)\s+(?P<code>C\d+)\s*:\s*(?P<msg>.*)$')
SAFE=re.compile(r'(?i)[a-z]:[\\/]|\\\\|https?://')


def toolchain(s):
    """(cl.exe, INCLUDE) from the project's enrolled, unchanged MSVC capability, else None."""
    ok=capabilities.health(s)
    for k,e in capabilities.view(s)['enrolled'].items():
        if e.get('family')=='msvc' and ok.get(k)=='ok':
            cl=Path(e['path'])
            msvc=cl.parents[3]
            kits=sorted((Path(cl.drive+'\\')/'Program Files (x86)'/'Windows Kits'/'10'/'Include').glob('10.*'))
            include=[msvc/'include']+([kits[-1]/x for x in ('ucrt','um','shared')] if kits else [])
            return str(cl),';'.join(str(p) for p in include if p.is_dir())
    return None


def parse(raw,known):
    """Project-relative errors and a warning count from cl output."""
    errors=[]
    warnings=0
    for line in raw.splitlines():
        m=LINE.match(line.strip())
        if not m:
            continue
        if m['level']=='warning':
            warnings+=1
            continue
        path=m['file'].replace('\\','/')
        if path.startswith('src/'):
            path=path[4:]
        if path not in known:
            continue    # a note or error inside the compiler's own headers: keep only project locations
        msg=' '.join(m['msg'].split())[:240]
        if SAFE.search(msg):
            msg='See indicated source location'
        errors.append(dict(path=path,line=int(m['line']),column=int(m['col'] or 0),code=m['code'],message=msg))
    return errors,warnings


def check(s,files,target,runner=None):
    """Compile-check target against the project's C++ files. files maps project paths to bytes.
    Returns dict(passed, errors, warnings, deferred, note)."""
    from .lowbox import launch
    tools=toolchain(s)
    if not tools:
        return None
    cl,include=tools
    planned={t['path'] for t in s['tasks'].values()}
    staged={p:raw for p,raw in files.items() if p.lower().endswith(CPP)}
    require(target in staged,'Target is not a C++ file')
    with tempfile.TemporaryDirectory(prefix='hads-cpp-') as tmp:
        root=Path(tmp)
        (root/'out').mkdir()
        for path,raw in staged.items():
            rel=PurePosixPath(path)
            require(not rel.is_absolute() and '..' not in rel.parts,'Unsafe path')
            dest=root/'src'/Path(*rel.parts)
            dest.parent.mkdir(parents=True,exist_ok=True)
            dest.write_bytes(raw)
        unit='src\\'+target.replace('/','\\')
        if target.lower().endswith(HEADERS):
            (root/'src'/'__hads_header_check.cpp').write_text('#include "'+target+'"\n',encoding='utf8')
            unit='src\\__hads_header_check.cpp'
        args=[cl,'/nologo','/Zs','/std:c++20','/EHsc','/W3','/diagnostics:column','/I','src',
              '/I','src\\'+str(PurePosixPath(target).parent).replace('/','\\'),unit]
        code=(runner or launch)(root,args,{'INCLUDE':include})
        log=(root/'diagnostics').read_bytes() if (root/'diagnostics').is_file() else b''
        require(len(log)<=8*1024**2,'Compiler log too large')
        # Included files are reported with absolute paths inside the temporary folder. Make them relative.
        raw=re.sub(re.escape(str(root)+'\\src\\'),'src\\\\',log.decode('utf8','replace'),flags=re.I)
    errors,warnings=parse(raw,set(staged)|{'__hads_header_check.cpp'})
    # An include of a planned file that is not written yet is not the worker's fault: defer the check.
    missing=re.findall(r"C1083: Cannot open include file: '([^']+)'",raw)
    deferred=[m for m in missing if any(p.endswith(m.replace('\\','/')) for p in planned-set(staged))]
    if deferred and len(deferred)==len(missing):
        return dict(passed=True,errors=[],warnings=warnings,deferred=deferred,
                    note='Compile check deferred until planned headers exist: '+', '.join(deferred)[:200])
    require(code in (0,2) or errors,'Compiler infrastructure failure '+str(code))
    return dict(passed=code==0 and not errors,errors=errors,warnings=warnings,deferred=[],note='')


def summary(result):
    return '; '.join(f"{e['path']}({e['line']},{e['column']}): {e['code']} {e['message']}" for e in result['errors'][:6])[:900]
