"""Replaceable lead for autonomous projects.

The ledger holds a lead epoch. Each MCP server process adopts the epoch current when it first serves the
project. A new chat, client or machine takes over with hads_lead_claim, which the operator approves in a
local window; the epoch then advances and the previous lead's server can only read. Two successors racing
from the same epoch cannot both win: the claim commits only if the epoch is still the one it saw.
hads_lead_packet returns a bounded summary a new lead needs instead of the old conversation.
"""
import time
from . import consent
from .workspace import encode, require

READ_ONLY = {'hads_status', 'hads_design_read', 'hads_capabilities', 'hads_repo_read', 'hads_lead_packet', 'hads_connections',
             # Read-only tools (registered by the lead in auto.TOOLS/call)
             'hads_resume_receipts', 'hads_team_proposal', 'hads_lead_recovery', 'hads_model_suggest',
             # Read-only diagnostics; hads_manager_closeout is deliberately NOT here (write, current lead)
             'hads_run_diagnostics',
             # Read-only content-store inventory/prune preview (lead registers the tool)
             'hads_storage'}
HOSTS = ('codex', 'claude', 'other')
PACKET_BYTES = 24000
SESSION = {}   # project id -> epoch adopted by this server process


def epoch(s):
    return s.get('lead', {}).get('epoch', 0)


def check(s, ident, name):
    """Adopt the epoch on first use; refuse changes from a lead that was replaced since."""
    seen = SESSION.setdefault(ident, epoch(s))
    if name not in READ_ONLY and name != 'hads_lead_claim':
        require(seen == epoch(s), 'Another lead took over this project. Read hads_lead_packet and ask the user '
                'before continuing; only the current lead can make changes.')


def continuity(s):
    """Keep recovery pointers even when detailed design status is omitted."""
    from . import context, design
    live = design.current(s)
    baseline = design.approved_baseline(s)
    notes = context.active(s, 'global')
    keys = {x['key'] for x in s.get('knowledge', []) if x['scope']=='global'}
    first = ('VISION', 'ART-STYLE', 'CORE-LOOP', 'OPEN-QUESTIONS')
    ordered = sorted(live, key=lambda k: (first.index(k) if k in first else len(first), k))
    shared = (s.get('build') or {}).get('shared', '')
    return dict(department_count=sum(bool(t.get('department')) for t in s.get('tasks',{}).values()),
                plan_excerpt=shared[:650], plan_excerpt_truncated=len(shared)>650,
                current_sections=len(live), start_here=[f'{k}@{live[k]}' for k in ordered[:10]],
                approved_baseline=baseline['number'] if baseline else None,
                baseline_matches=design.matches(s,baseline), pending=len(design.pending(s)),
                active_global=len(notes), global_needing_review=len(keys-set(notes)),
                recent_requirements=[x['key'][:64] for x in reversed(s.get('knowledge',[]))
                                     if notes.get(x['key']) is x and x['kind']=='requirement'][:6],
                memory_gaps=context.gap_summary(s),
                recover='Use hads_design_read with departments=true for all department pages, section for current text, impact for citations, memory for active global '
                        'notes, lessons for advisory examples, history for versions or review_queue=true for outstanding prerequisites. '
                        'memory_gaps=true lists assignments missing requirements; memory_record reads one global record in full. Check frozen revisions before relying on the plan excerpt.')


def packet(s):
    from . import auto
    st = auto.status(s)
    keep = ('project', 'title', 'run', 'counts', 'limits', 'spent_usd', 'provider_usage', 'requests', 'pending_reviews',
            'escalations', 'revision_requests', 'amendments', 'planning', 'capabilities', 'design', 'handoff',
            'run_notes', 'awaiting_worker', 'preflight', 'recent_failures', 'reservations',
            # 3.22.0: hierarchy state a replacement lead needs before acting
            'questions', 'departments', 'hierarchy', 'user_decisions', 'waiting_for_user', 'book', 'steps', 'linked')
    out = dict(lead=s.get('lead', dict(epoch=0)), goal=(s.get('goal') or '')[:4000], continuity=continuity(s),
               files=[{k: f[k] for k in ('id', 'path', 'state', 'model', 'depends_on', 'reason')} for f in st['files']],
               **{k: st.get(k) for k in keep},
               media_attention=(st.get('assets') or {}).get('operator_attention'),
               next=('Review pending files in the monitor' if st['pending_reviews'] else
                     'Resolve escalations with the user' if st['escalations'] else
                     'Answer worker questions in questions.for_lead with hads_answer'
                     if (st.get('questions') or {}).get('for_lead') else
                     'Plan the project' if st['can_plan'] else 'Check status and continue the plan'))
    # bounded recovery index (active managers, blockers, pending changes with source
    # pointers + manager closed-out status) for the current or a replacement lead. Dropped first
    # with the other optional parts when the packet would exceed its byte budget.
    try:
        from . import lead_recovery
        out['recovery'] = lead_recovery.view(s)
    except Exception:
        pass
    if st.get('total_files',len(out['files']))>len(out['files']) or len(s['tasks'])>len(out['files']):
        out['files_truncated'] = True
    # Stay bounded: drop the bulkiest optional parts first, then shorten the file list.
    for key in ('design', 'planning', 'capabilities', 'recent_failures', 'amendments', 'run_notes',
                'hierarchy', 'departments', 'media_attention', 'recovery'):
        if len(encode(out)) <= PACKET_BYTES:
            break
        out[key] = 'omitted for size; read with hads_status'
    if len(encode(out)) > PACKET_BYTES:
        _shrink(out)
    while len(encode(out)) > PACKET_BYTES and len(out['files']) > 8:
        out['files'] = out['files'][:len(out['files'])//2]
        out['files_truncated'] = True
    if len(encode(out)) > PACKET_BYTES:
        # Escaped Unicode, long handoffs and review lists can exceed the cap on their own.
        compact = dict(lead=dict(epoch=epoch(s)), continuity=out['continuity'],
                       next='Read hads_status for outstanding decisions and paged files before continuing.',
                       truncated=True)
        for key in ('project','title','counts','waiting_for_user','questions','user_decisions','goal',
                    'pending_reviews','escalations','files'):
            if len(encode({**compact,key:out[key]})) <= PACKET_BYTES:
                compact[key] = out[key]
        return compact
    return out


def _shrink(out):
    """Shorten decision lists before anything actionable is dropped (3.24.0). Non-ASCII text is
    escaped in the packet, so one character can cost six bytes."""
    q = out.get('questions')
    if isinstance(q, dict):
        out['questions'] = dict(
            for_lead=[dict(id=x['id'], task=x['task'], scope=x['scope'], question=x['question'][:160])
                      for x in q.get('for_lead', [])[:8]],
            for_lead_total=q.get('for_lead_total', len(q.get('for_lead', []))),
            with_managers=q.get('with_managers', [])[:6], read_all='hads_status questions')
    d = out.get('user_decisions')
    if isinstance(d, dict) and d.get('notices'):
        out['user_decisions'] = dict(d, notices=[dict(n, text=n['text'][:120]) for n in d['notices'][:6]],
                                     shortened=True, acknowledge=None,
                                     remaining=d['unseen']-min(6,len(d['notices'])),
                                     read_all='Read full notices in hads_status before acknowledging.')


def claim(store, ident, s, args):
    require(isinstance(args, dict) and set(args) <= {'host', 'reason'} and args.get('host') in HOSTS
            and isinstance(args.get('reason', ''), str) and len(args.get('reason', '')) <= 400,
            'Supply host (codex, claude or other) and an optional short reason')
    seen = epoch(s)
    current = s.get('lead', {})
    if not consent.review('Hand this project to a new lead?',
                          f"{store.name}: lead epoch {seen} ({current.get('host', 'original lead')}) to a new "
                          f"{args['host']} lead. The previous lead keeps read access only. {args.get('reason', '')}",
                          encode(packet(s))[:4000], 'Transfer'):
        return dict(claimed=False, reason='Declined by the user')
    with store.edit({'lead_claim': seen+1, 'host': args['host']}, 'operator', acquire=True) as now:
        require(epoch(now) == seen, 'Another lead claimed this project first. Read hads_lead_packet.')
        history = now.get('lead', {}).get('history', [])[-19:]
        history.append(dict(epoch=seen, host=current.get('host', 'original'), ended=time.time()))
        now['lead'] = dict(epoch=seen+1, host=args['host'], claimed=time.time(), reason=args.get('reason', ''),
                           history=history)
    SESSION[ident] = seen+1
    return dict(claimed=True, packet=packet(store.read()))
