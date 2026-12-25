"""Offline Windows Rust object gate. No cargo, dependency downloads, link or game launch."""
from pathlib import Path
import tempfile,shutil,json,re
from .workspace import require,scoped,digest
from .lowbox import launch

TRIPLE='x86_64-pc-windows-msvc'
TOOLS=Path.home()/'.rustup/toolchains'/('stable-'+TRIPLE)
from .paths import WORKSPACE
CACHE=WORKSPACE/'state/_rust_audio'

def compile_project(files,cache=CACHE):
    require('src/main.rs' in files,'Missing entry')
    with tempfile.TemporaryDirectory(prefix='hads-rust-') as tmp:
        root=Path(tmp)
        for name in ('src','bin','out','deps'):
            (root/name).mkdir()
        for path,raw in files.items():
            from .auto import MAX_FILE
            require(re.fullmatch(r'src/[a-zA-Z0-9_]+\.rs',path) and len(raw)<=MAX_FILE,'Unsupported source')
            (root/path).write_bytes(raw)
        compiler=root/'bin/rustc.exe'
        shutil.copyfile(TOOLS/'bin/rustc.exe',compiler)
        for f in (TOOLS/'bin').glob('rustc_driver-*.dll'):
            shutil.copyfile(f,root/'bin'/f.name)
        lib=Path('lib/rustlib')/TRIPLE/'lib'
        (root/lib).mkdir(parents=True)
        for f in (TOOLS/lib).iterdir():
            if f.suffix in ('.rlib','.rmeta','.dll'):
                shutil.copyfile(f,root/lib/f.name)
        hashes=(cache/'hashes.json').read_bytes()
        require(digest(hashes)=='184c95c71f06a51856918c4c4705747b2d8504eb450eb42aa31ae70d52a0bdee',
                'Unrecognized Rust dependency bundle')
        deps=json.loads(hashes)
        for name,h in deps.items():
            require(re.fullmatch(r'[\w-]+\.(rlib|dll)',name),'Invalid dependency')
            data=(cache/name).read_bytes()
            require(digest(data)==h,'Dependency changed')
            (root/'deps'/name).write_bytes(data)
        macro,=[name for name in deps if name.startswith('libmacroquad-')]
        code=launch(root,[str(compiler),'--sysroot',str(root),'--edition=2021','--crate-name','formics_check',
                 '--emit=obj','--error-format=json','-L','dependency=deps','--extern','macroquad=deps/'+macro,
                 'src/main.rs','-o','out/game.obj'])
        log=root/'diagnostics'
        require(log.stat().st_size<=8*1024**2,'Compiler log too large')
        return diagnostics(log.read_bytes(),code,files,(root/'out/game.obj').is_file())

def diagnostics(raw,code,files,artifact):
    groups={}
    errors=warnings=unassigned=0
    for line in raw.splitlines():
        try:
            d=json.loads(line)
        except ValueError:
            continue
        if d.get('level')=='warning':
            warnings+=1
        if d.get('level')!='error' or d['message'].startswith('aborting due to '):
            continue
        errors+=1
        spans=[x for x in d.get('spans',[]) if x['is_primary']]
        owners=set()
        for span in spans:
            path=span['file_name'].replace('\\','/')
            if path not in files or path in owners:
                continue
            owners.add(path)
            # No rendered source, absolute paths or environment values.
            parts=[d['message'],span.get('label') or '']
            parts.extend(x['message'] for x in d.get('children',[]) if x.get('level')=='help')
            message=' '.join(' '.join(parts).split())[:280]
            if re.search(r'(?i)[a-z]:[\\/]|https?://|sk-|password|bearer|token|secret',message):
                message='See indicated source location'
            groups.setdefault(path,[]).append(dict(line=span['line_start'],column=span['column_start'],
                    code=(d.get('code') or {}).get('code'),message=message))
        if not owners:
            unassigned+=1
    require((code==0 and artifact and not errors) or (code==1 and errors),'Compiler infrastructure failure '+str(code))
    return dict(passed=code==0,errors=errors,warnings=warnings,unassigned=unassigned,groups=groups,
                revision=digest({k:digest(v) for k,v in files.items()}),gate='rustc object (not linked)')
