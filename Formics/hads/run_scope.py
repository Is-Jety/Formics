"""Selection policy shared by run admission, retry recovery and dispatch."""
from .workspace import require


def selected(s):
    return s['build']['auto']['run'].get('only')


def inspect_task(s, key, limits):
    require(isinstance(key, str) and key in s['tasks'], 'Select an existing task ID')
    task = s['tasks'][key]
    require(task.get('engine', 'opencode-go') == 'opencode-go', 'Use hads_worker for subscription files')
    require(task['status'] != 'verified', 'Use hads_amend redo to revise a written file first')
    from . import ahead
    waiting = [] if ahead.usable(s, task) else [k for k in task['deps'] + task['children'] if s['tasks'][k]['status'] != 'verified']
    require(not waiting, 'Waiting for prerequisites: ' + ', '.join(waiting))
    require(task['status'] in ('ready', 'failed'), 'Resolve the task blocker before dispatch')
    left = limits['attempts'] - task['attempt'] + task.get('revision_base', 0)
    require(left > 0, 'No attempts left. Request a redo or change the attempt limit')
    return dict(task=key, path=task['path'], attempts_left=left, replacing=bool(task.get('replace')),
                note='One worker call only. No other jobs, helpers or automatic retries.')


def active(s):
    """A runner works on this project or is about to."""
    import time
    return bool(s.get('owner') and s.get('lease', 0) > time.time()) or s['build']['auto']['run'].get('state') == 'starting'


def held(s):
    """This run was started for drawings or research. Files join only when the lead says so (hads_run)."""
    return bool(s['build']['auto']['run'].get('files_held'))


def files(s, priority):
    return [] if held(s) else priority(s)


def queue(s, futures, priority):
    from . import agent_clients, assets, planning, questions
    only = selected(s)
    run = s['build']['auto']['run']
    if only:
        first = [] if run.get('single_call') or only in futures else [only]
        if run.get('testing_paused_client'):
            return [] if futures else first
        # One file on trial. Drawings and research do not touch files, so they go on beside it.
        return first + ['job:' + k for k in planning.ready(s) if 'job:' + k not in futures]
    jobs = ((prefix + key) for prefix, keys in (
        ('job:', planning.ready(s)), ('ask:', questions.ready(s)), ('asset:', assets.ready(s)))
        for key in keys)
    todo = [k for k in files(s, priority) if k not in futures and
            not agent_clients.manual(s['tasks'][k].get('engine', 'opencode-go'))]
    jobs = [job for job in jobs if job not in futures]
    # Side by side: the kind of work with fewer workers goes first, so neither has to wait for all of the other.
    busy = [sum(':' in k for k in futures), sum(':' not in k for k in futures)]
    out = []
    while jobs or todo:
        kind = 0 if jobs and (not todo or busy[0] <= busy[1]) else 1
        out.append((jobs if kind == 0 else todo).pop(0))
        busy[kind] += 1
    return out


def stop_reason(s):
    run = s['build']['auto']['run']
    key = run.get('only')
    if key and run.get('single_call'):
        task = s['tasks'][key]
        from .reviews import pending
        review = next((r for r in pending(s).values() if r['task'] == key), None)
        state = ("waiting for the lead's review" if review.get('delegated') else "waiting for the user's review") if review else task['status']
        return f"One attempt finished for {task['path']} ({state}). Other work paused."


CLIENT_PAUSE = ('Dispatch paused after repeated OpenCode startup failures. '
                'Check Connections, then try one file with hads_run task.')


def startup_signature(phase, diagnostic):
    # Never treat bad generated content or a responding provider as a local startup fault.
    if phase == 'Client launch failed':
        return 'launch'
    info = diagnostic or {}
    if (phase == 'Client error' and info.get('exit_code') and not info.get('stages')
            and not (info.get('stream') or {}).get('requests')):
        return 'exit-' + str(info['exit_code'])
    return None


def observe_startup(run, call, phase, diagnostic):
    signature = startup_signature(phase, diagnostic)
    if not signature or run.get('client_pause'):
        return False
    previous = run.get('startup_fault', {})
    if previous.get('signature') == signature and previous.get('call') != call:
        run['client_pause'] = True
        return True
    run['startup_fault'] = dict(call=call, signature=signature)
    return False

def expired(s,now):
    run=s['build']['auto']['run']
    return bool((s.get('owner') and s.get('lease',0)<=now) or
        (not s.get('owner') and run.get('state')=='starting' and run.get('requested')
         and now-run['requested']>180))


def pause_expired(store,s):
    """Operator recovery only. No dispatch, retry, file acceptance or automatic resume."""
    import time
    from .claude_project import check_project
    from .workspace import manifest
    from .recovery import verify_objects
    repo=s['binding']['repo']
    require(expired(s,time.time()),'Run still active')
    require(check_project(store,s['id'],repo)==s,'Project changed. Refresh.')
    verify_objects(store,s)
    with store.edit({'run':'interrupted'},'operator',acquire=True) as now:
        require(now==s and expired(now,time.time()),'Runner returned or project changed')
        require(manifest(repo)==now['snapshot'],'Workspace changed. Inspect recovery before proceeding.')
        run=now['build']['auto']['run']
        for row in now['usage'].values():
            if row.get('generation')==now['generation'] and row['state']=='reserved':
                row.update(state='interrupted',phase='Interrupted')
        for task in now['tasks'].values():
            if task['status']=='running':
                task.update(status='failed',owner='',reason='Interrupted. Check the previous attempt before retrying.')
        if run.pop('testing_paused_client',False):
            run['client_pause']=True
        run.pop('only',None)
        run.pop('single_call',None)
        run.update(state='stopped',stop=True,hold_resume=True,ended=time.time(),
                   reason='Interrupted. No calls replayed. Check holds and explicitly resume.')
        now.update(mode='paused',owner='',lease=0,generation=now['generation']+1)
        from .settings_queue import settle
        settle(now)
