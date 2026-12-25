"""Requirement provenance. Snapshot reads are pure. Only explicit operator previews
and records inspect the checkout. Local 3.14.0 development, untested."""
from .workspace import digest, file_hash, git, manifest, require, scoped


def validate(names, label):
    require(isinstance(names, (list, tuple)) and len(names) <= 16
            and all(isinstance(n,str) and 0 < len(n) <= 240 for n in names)
            and len(set(names)) == len(names), 'Supply up to 16 distinct '+label)


def capture(s, files, refs):
    from . import design
    validate(files, 'file paths')
    validate(refs, 'design section IDs')
    require(files or refs, 'Cite a file or live design section')
    live = design.current(s)
    art = design.attachments(s)
    require(set(refs) <= live.keys(), 'Missing or retired design section')
    sections = {k:dict(version=live[k], concepts=art.get(k, [])) for k in refs}
    hashes = {}
    snap = s['snapshot']
    if files:
        root = s['binding']['repo']
        for name in files:
            path = scoped(root,name)
            require(path.is_file(), 'Missing evidence file: '+name)
            listed = git(root,'ls-files','-z','--cached','--others','--exclude-standard','--',name)
            require(listed == name+'\0', 'Use exact repository spelling and a non-ignored file')
            require(not git(root,'check-ignore','--no-index','--',name,optional=True), 'Ignored evidence file')
            h = file_hash(path)
            require(snap['dirty'].get(name,h)==h, 'Review checkout changes first')
            hashes[name] = h
        require(manifest(root)==snap,'Review checkout changes first')
    return dict(files=hashes, sections=sections, index=snap['index'] if files else None,
                dirty=[k for k in files if k in snap['dirty']])


def differences(x, snap, sections, attachments):
    """Compare against accepted state only. A clean file after an index change
    has no per-file hash in the manifest and needs an explicit inspection."""
    ev = x.get('evidence')
    if not ev:
        return []
    issues = []
    for key, pin in ev['sections'].items():
        section = sections.get(key)
        if not section or section.get('retired'):
            issues.append(key+' retired' if section else key+' missing')
        else:
            v = section['versions'][-1]['version']
            if v != pin['version']:
                issues.append(f"{key} @{pin['version']} → @{v}")
            if pin['concepts'] != [a['hash'] for a in attachments.get(key,[])]:
                issues.append(key+' concepts changed')
    for path, h in ev['files'].items():
        now = snap['dirty'].get(path)
        if now is not None:
            if now != h:
                issues.append(path+(' deleted' if now=='deleted' else ' changed'))
        elif path in ev['dirty'] or ev['index']!=snap['index'] or x['revision']!=snap['head']:
            issues.append(path+' needs hash comparison')
    return issues


def inspect(s,x):
    d = s.get('design') or {}
    return differences(x,s['snapshot'],d.get('sections',{}),d.get('attachments',{}))


def comparison(before,after,old_deps,new_deps):
    result=[]
    for label,old,new in [('File',(before or {}).get('files',{}),after['files']),
                          ('Section',(before or {}).get('sections',{}),after['sections']),
                          ('Dependency',old_deps,new_deps)]:
        for k in sorted(old.keys() | new.keys()):
            status=('added' if k not in old else 'removed' if k not in new else
                    'changed' if old[k]!=new[k] else 'unchanged')
            result.append(f'{label} · {k} · {status}')
    return result
