"""Lead-prepared tools. No commands, installers or server processes are launched here."""
import json
from pathlib import Path
from . import capabilities as caps, consent, fetch, succession
from .workspace import require, file_hash


def acquire(store,s,args):
    from .profiles import current
    require(current(s)['lead_tools'],'Enable lead tools in Settings first')
    require(set(args)<=set(SCHEMA),'Unknown tool request field')
    home=store.folder.parent
    action=args.get('action')
    if action=='scan':
        caps.scan(home)
        return dict(matches=[dict(id=e['id'],name=e['name'],kind=e['kind'],version=e.get('version'))
                             for e in caps.local_catalog(store)[:80]])
    if action=='repository':
        url=args.get('url','')
        fetch.parse(url)
        if not consent.review('Resolve repository','Contact GitHub to look up this public source?',url,'Look up'):
            return dict(status='declined')
        info=fetch.resolve(url)
        summary={k:info.get(k) for k in ('owner','repo','ref','sha','license','size_kb','archived')}
        if not consent.review('Fetch source','Download and scan this exact archive. Nothing will run.',
                              json.dumps(summary,indent=2),'Download'):
            return dict(status='declined')
        entry=caps.add_to_catalog(home,fetch.download(home,info))
    else:
        require(action in ('enroll','mcp'),'Choose scan, repository, enroll or mcp')
        items={e['id']:e for e in caps.local_catalog(store)}
        entry=items.get(args.get('id'))
        require(entry,'Select a scanned local executable by its exact catalog ID')
    summary={k:entry[k] for k in ('name','kind','path','version','sha256','operations','data_policy','report') if k in entry}
    if action=='mcp':
        require(args.get('operations') and args.get('data_policy') and 'cost' in args,'Specify operations, data policy and cost')
        summary.update(kind='MCP server',operations=args['operations'],data_policy=args['data_policy'],cost=args['cost'])
    require(file_hash(Path(entry['path']))==entry['sha256'],'Tool changed. Scan again')
    if not consent.review('Enroll in '+s['name'],'Review source, permissions and cost. Registration does not start the tool.',
                          json.dumps(summary,indent=2,ensure_ascii=False),'Enroll'):
        return dict(status='declined')
    now=store.read()
    require(succession.epoch(now)==succession.epoch(s) and current(now)['lead_tools'],'Lead access changed')
    if action=='mcp':
        entry=caps.add_mcp(store,entry['name'],entry['path'],[],args['operations'],args['data_policy'],
                           args['cost'],expected_hash=entry['sha256'])
    else:
        caps.enroll(store,entry)
    return dict(status='enrolled',name=entry['name'],id=entry['id'])


SCHEMA=dict(action=dict(type='string',enum=['scan','repository','enroll','mcp']),
            id=dict(type='string',maxLength=100),url=dict(type='string',maxLength=500),
            operations=dict(type='array',items=dict(type='string',maxLength=64),maxItems=32),
            data_policy=dict(type='string',maxLength=200),cost=dict(type='number',minimum=0,maximum=5))
