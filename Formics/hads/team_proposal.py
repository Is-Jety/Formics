"""Explainable team proposal for a draft plan. Read only: nothing is saved or authorised.

build(args) turns a plan draft (the shape hads_plan / hads_amend accept) into a proposal for
departments and temporary managers, with the facts behind each suggestion:

  - dependency clusters from deps and parent links;
  - output roles / expertise area inferred from paths, extensions and briefs;
  - proposed manager (an existing assignment that becomes a temporary manager), helpers, scope
    paths, dependencies, owner (the lead), a suggested share of the project spend cap and the
    review authority that actually decides each member's output.

Simple plans stay flat: fewer than FLAT_BELOW assignments, areas below MIN_DEPT, a depth limit of
1, max_children below 2 or a dependency layout where no assignment can lead helpers all stay flat
with a stated reason. New managers never add files; the existing plan path remains the only way to
accept or edit the proposal: adopt['plan'] is a plan draft to submit (and edit) with hads_plan,
adopt['amendment'] is a departments-only hads_amend request for existing manager envelopes (an
amendment cannot reparent existing tasks, so new teams apply through the plan draft).
"""
import copy
import fnmatch
import re
from pathlib import PurePosixPath
from . import profiles, review_policy, run_limits
from .workspace import require

MIN_DEPT = 3          # manager + at least two helpers
FLAT_BELOW = 4        # a plan with fewer assignments always stays flat
MAX_DEPTS = 16        # existing amend/plan department cap

# Ordered area rules: name, label, output role, path/brief tokens, suffixes, extra path test.
RULES = [
    ('ui', 'UI', 'interface',
     ('ui', 'ux', 'hud', 'menu', 'menus', 'interface', 'screen', 'screens', 'dialog', 'dialogs', 'widget',
      'widgets', 'layout', 'theme', 'theme', 'styles', 'style', 'styling', 'dashboard', 'overlay', 'button',
      'buttons', 'canvas', 'frontend', 'view', 'views', 'page', 'pages', 'navigation', 'panel', 'panels'),
     ('.html', '.htm', '.css', '.scss', '.sass', '.jsx', '.tsx', '.vue', '.svelte', '.xaml', '.qml', '.ui')),
    ('audio', 'Audio', 'audio',
     ('audio', 'sound', 'sounds', 'sfx', 'music', 'ambience', 'ambient', 'voice', 'voices', 'speech', 'song',
      'songs', 'track', 'tracks', 'mixer', 'synth', 'soundtrack'),
     ('.ogg', '.wav', '.mp3', '.flac')),
    ('art', 'Art & assets', 'visual asset',
     ('art', 'sprite', 'sprites', 'texture', 'textures', 'tile', 'tiles', 'tileset', 'image', 'images',
      'concept', 'animation', 'animations', 'anim', 'rig', 'rigs', 'model', 'models', 'asset', 'assets',
      'shader', 'shaders', 'palette', 'background', 'portrait', 'icon', 'icons', 'drawing', 'illustration'),
     ('.png', '.jpg', '.jpeg', '.gif', '.webp', '.glb', '.gltf', '.svg', '.bmp')),
    ('data', 'Data & config', 'data/config',
     ('data', 'config', 'configuration', 'schema', 'save', 'saves', 'balance', 'inventory', 'items', 'level',
      'levels', 'map', 'maps', 'world', 'quest', 'quests', 'dialogue', 'database', 'table', 'tables', 'stats',
      'loot', 'catalog'),
     ('.json', '.toml', '.csv', '.yaml', '.yml', '.ini')),
    ('test', 'Tests', 'tests',
     ('test', 'tests', 'testing', 'spec', 'specs', 'fixture', 'fixtures', 'assert', 'assertions'), ()),
    ('tooling', 'Tooling', 'tooling',
     ('tool', 'tools', 'build', 'script', 'scripts', 'tooling', 'ci', 'deploy', 'server', 'network', 'api',
      'cli', 'pipeline', 'migration', 'index', 'indexer', 'package', 'setup', 'lint', 'formatter'),
     ('.sh', '.ps1', '.bat')),
    ('gameplay', 'Gameplay', 'gameplay logic',
     ('game', 'gameplay', 'player', 'physics', 'enemy', 'enemies', 'combat', 'battle', 'movement', 'collision',
      'rules', 'ai', 'npc', 'spawn', 'mechanic', 'mechanics', 'controller', 'logic'), ()),
    ('docs', 'Docs', 'docs',
     ('docs', 'doc', 'readme', 'guide', 'manual', 'notes', 'changelog', 'documentation'),
     ('.md', '.txt', '.rst', '.adoc')),
    ('core', 'Core', 'core logic',
     ('core', 'main', 'app', 'entry', 'bootstrap', 'shared', 'lib', 'library', 'util', 'utils', 'common',
      'service', 'engine', 'runtime', 'state', 'system', 'systems'), ()),
]
AREA_ORDER = [r[0] for r in RULES]
AREA_LABEL = {r[0]: r[1] for r in RULES}
AREA_ROLE = {r[0]: r[2] for r in RULES}


def _words(text):
    text = re.sub(r'([a-z])([A-Z])', r'\1 \2', str(text or ''))
    return [w.lower() for w in re.findall(r'[A-Za-z]+', text)]


def _classify(spec):
    """Infer an expertise area and output role from path tokens, suffixes and brief tokens."""
    path = str(spec.get('path') or '')
    brief = str(spec.get('brief') or '')[:800]
    lower = path.lower()
    pwords = set(_words(path))
    bwords = set(_words(brief))
    best, best_score, best_ev = 'core', 0, []
    for name, label, role, tokens, suffixes in RULES:
        toks = set(tokens)
        score, ev = 0, []
        path_hits = sorted(toks & pwords)
        if path_hits:
            score += 3 * min(2, len(path_hits))
            ev.append('path ' + ', '.join(path_hits[:3]))
        suffix_hits = [s for s in suffixes if lower.endswith(s)]
        if suffix_hits:
            score += 4
            ev.append(suffix_hits[0])
        if name == 'test' and (lower.startswith('tests/') or '/tests/' in '/' + lower or
                               '_test.' in lower.rsplit('/', 1)[-1] or '.test.' in lower or '.spec.' in lower):
            score += 4
            ev.append('test path')
        brief_hits = sorted(toks & bwords)
        if brief_hits:
            score += min(2, len(brief_hits))
            ev.append('brief ' + ', '.join(brief_hits[:2]))
        if score > best_score:
            best, best_score, best_ev = name, score, ev
    return dict(area=best, label=AREA_LABEL[best], role=AREA_ROLE[best],
                reason=(best + ' from ' + '; '.join(best_ev)) if best_ev else 'core default (no area tokens)')


def _review_reason(spec, cfg, limits, depth, role, children=False):
    """Plan-time mirror of profiles.review_reason. Empty means checked auto-write."""
    path = str(spec.get('path') or '')
    brief = str(spec.get('brief') or '')
    if spec.get('review'):
        return 'Lead requested review'
    for p in profiles.split_list(cfg.get('patterns', '')):
        if fnmatch.fnmatchcase(path.lower(), p) or fnmatch.fnmatchcase(str(spec.get('id', '')).lower(), p):
            return 'Operator path or task rule'
    roles = {str(role or 'worker').lower(), str(spec.get('model') or '').lower(), str(depth)}
    if roles.intersection(profiles.split_list(cfg.get('roles', ''))):
        return 'Operator role rule'
    label = re.sub(r'([a-z])([A-Z])', r'\1 \2', path + ' ' + brief)
    if cfg.get('visual', True) and (path.lower().endswith(profiles.MARKUP) or profiles.VISUAL.search(label)
                                    or profiles.DRAW.search(brief)):
        return 'Visual or interaction review'
    if not limits.get('auto_writes', True):
        return 'Manual file approval'
    return ''


def _reach(start, deps_map, limit=512):
    """Tasks reachable from start by following deps; includes start."""
    out, stack = set(), [start]
    while stack and len(out) < limit:
        k = stack.pop()
        if k in out or k not in deps_map:
            continue
        out.add(k)
        stack.extend(deps_map.get(k) or ())
    return out


def _authority(member_ids, info, spec_of, cfg, L, manager, existing):
    """Who actually decides each member's output under existing review rules."""
    rules, operator, lead, managers, automatic = {}, [], [], [], []
    go_models = ()
    try:
        from .free_provider import GO_MODELS
        go_models = tuple(GO_MODELS)
    except Exception:
        pass
    for k in member_ids:
        spec = spec_of[k]
        if existing:
            depth = info[k]['depth']
            org = 'manager' if info[k]['children'] else ('helper' if info[k]['parent'] else 'worker')
        else:
            depth = 1 if k == manager else 2
            org = 'manager' if k == manager else 'helper'
        reason = _review_reason(spec, cfg, L, depth, org, bool(info[k]['children']))
        rules[k] = reason or 'Checked auto-write'
        model = spec.get('model')
        eligible = (bool(L.get('lead_reviews')) and reason in ('', 'Manual file approval')
                    and not spec.get('review') and model in go_models
                    and PurePosixPath(str(spec.get('path') or '')).suffix.lower() in review_policy.CODE)
        if reason == '':
            automatic.append(k)
        elif eligible:
            parent = info[k]['parent'] if existing else manager
            parent_leads = bool(parent and parent in member_ids and parent != k
                                and (parent == manager or info.get(parent, {}).get('children')))
            if L.get('manager_reviews') and parent_leads:
                managers.append(k)
            else:
                lead.append(k)
        else:
            operator.append(k)
    return dict(operator=sorted(operator), lead=sorted(lead), manager=sorted(managers),
                automatic=sorted(automatic), rules=rules,
                note=('Operator review is kept for visual, creative or explicit human rules; delegated code '
                      'routing only applies under the existing lead_reviews / manager_reviews settings and '
                      'never changes authority.'))


def build(args, *, limits=None, profile=None):
    """Pure builder for a draft plan. Returns an explainable proposal dict; never saves anything."""
    require(isinstance(args, dict) and isinstance(args.get('assignments'), list) and args['assignments'],
            'Supply a plan draft with a non-empty assignments list')
    L = dict(run_limits.DEFAULT_LIMITS, **(limits or {}))
    cfg = dict(profiles.DEFAULT, **(profile or {}))
    from .auto import expand_outputs
    raw = args['assignments']
    require(all(isinstance(x, dict) for x in raw), 'Each assignment must be an object')
    items = expand_outputs([dict(x) for x in raw])
    require(isinstance(items, list) and items and all(isinstance(x, dict) for x in items), 'Supply valid assignments')
    by_id, spec_of = {}, {}
    for x in items:
        k = x.get('id')
        require(isinstance(k, str) and k and k not in by_id, 'Each assignment needs a unique string id')
        by_id[k] = x
        spec_of[k] = dict(x)
    ids = list(by_id)
    total = len(ids)
    info = {}
    for k in ids:
        x = by_id[k]
        parent = x.get('parent') if isinstance(x.get('parent'), str) and x.get('parent') in by_id and x.get('parent') != k else None
        deps = [d for d in (x.get('deps') or []) if isinstance(d, str) and d in by_id and d != k]
        info[k] = dict(deps=deps, parent=parent, children=[], area=None, role=None, depth=1)
    for k in ids:
        p = info[k]['parent']
        if p:
            info[p]['children'].append(k)
    for k in ids:
        info[k]['children'].sort()
        area = _classify(by_id[k])
        info[k].update(area=area['area'], label=area['label'], role=area['role'], area_reason=area['reason'])
    # parent-chain depths (guarding malformed cycles by stopping after len(ids) steps).
    for k in ids:
        d, cur, seen = 1, info[k]['parent'], set()
        while cur and cur not in seen and d <= len(ids):
            seen.add(cur)
            d += 1
            cur = info[cur]['parent']
        info[k]['depth'] = d

    kept, flat, teams = [], [], []
    # Existing managers already in the draft keep their structure; a department is only proposed
    # for an existing manager subtree at or above the threshold and only when none is recorded yet.
    existing_ids = set()
    for root in [k for k in ids if info[k]['parent'] is None and info[k]['children']]:
        members, stack = set(), [root]
        while stack:
            cur = stack.pop()
            if cur in members:
                continue
            members.add(cur)
            stack.extend(info[cur]['children'])
        ordered = [root] + sorted(members - {root})
        existing_ids.update(members)
        existing_dept = next((by_id[m].get('department') for m in ordered if isinstance(by_id[m].get('department'), dict)), None)
        if existing_dept:
            kept.append(dict(manager=root, department=existing_dept.get('name'), members=ordered,
                             reason='Already has a department envelope; left unchanged.'))
            continue
        if total < FLAT_BELOW:
            flat.append(dict(manager=root, tasks=ordered, area=info[root]['area'],
                             reason=f'Simple plan of {total} assignments stays flat.'))
            continue
        if len(ordered) < MIN_DEPT:
            flat.append(dict(manager=root, tasks=ordered, area=info[root]['area'],
                             reason=f'Existing manager {root} has {len(ordered) - 1} helper(s); below the '
                                    f'{MIN_DEPT}-assignment department threshold.'))
            continue
        teams.append(dict(manager=root, helpers=sorted(members - {root}), existing=True, is_new=False,
                          area=info[root]['area'], label=info[root]['label']))

    standalone = [k for k in ids if k not in existing_ids and info[k]['parent'] is None and not info[k]['children']]
    area_groups = {}
    for k in standalone:
        area_groups.setdefault(info[k]['area'], []).append(k)
    can_new = (L.get('depth', 2) >= 2 and int(L.get('max_children', 4)) >= 2)
    capacity = max(1, int(L.get('max_children', 4)))
    for area in AREA_ORDER:
        members = sorted(area_groups.get(area, []))
        if not members:
            continue
        if len(members) < MIN_DEPT:
            for k in members:
                flat.append(dict(task=k, path=by_id[k]['path'], area=area,
                                 reason=f'{AREA_LABEL[area]} has {len(members)} assignment(s); below {MIN_DEPT}, keep flat.'))
            continue
        if total < FLAT_BELOW:
            for k in members:
                flat.append(dict(task=k, path=by_id[k]['path'], area=area,
                                 reason=f'Simple plan of {total} assignments stays flat.'))
            continue
        if not can_new:
            why = 'the project depth limit is 1' if L.get('depth', 2) < 2 else 'max_children is below 2'
            for k in members:
                flat.append(dict(task=k, path=by_id[k]['path'], area=area,
                                 reason=f'Cannot add a temporary manager while {why}; keep flat.'))
            continue
        remaining = list(members)
        deps_map = {k: info[k]['deps'] for k in remaining}
        reach = {k: _reach(k, deps_map) for k in remaining}
        # dependents[cand]: tasks that (transitively) depend on cand. A planned helper must not
        # depend on its manager: the plan validator would see a parent/dependency cycle.
        dependents = {k: {j for j in remaining if j != k and k in reach[j]} for k in remaining}
        squads = []
        while len(remaining) >= MIN_DEPT:
            best, best_key = None, None
            for cand in remaining:
                valid = [h for h in remaining if h != cand and h not in dependents[cand]]
                n = min(len(valid), capacity)
                if n < MIN_DEPT - 1:
                    continue
                key = (-n, len(reach[cand]), cand)
                if best_key is None or key < best_key:
                    best, best_key = cand, key
            if best is None:
                break
            valid = [h for h in remaining if h != best and h not in dependents[best]]
            helpers = sorted(valid, key=lambda h: (h not in reach[best], h))[:capacity]
            squads.append(dict(manager=best, helpers=sorted(helpers)))
            used = {best, *helpers}
            remaining = [k for k in remaining if k not in used]
        if not squads:
            for k in members:
                flat.append(dict(task=k, path=by_id[k]['path'], area=area,
                                 reason='No temporary manager can lead helpers here without a dependency cycle; keep flat.'))
            continue
        for q in squads:
            teams.append(dict(manager=q['manager'], helpers=[h for h in q['helpers'] if h != q['manager']],
                              existing=False, is_new=True, area=area, label=AREA_LABEL[area]))
        for k in remaining:
            flat.append(dict(task=k, path=by_id[k]['path'], area=area,
                             reason=f'{AREA_LABEL[area]} team smaller than {MIN_DEPT} or manager capacity reached; stays flat.'))

    # Deterministic distinct department names; cap the number of proposed departments.
    base_counts = {}
    for t in teams:
        base_counts[t['label']] = base_counts.get(t['label'], 0) + 1
    seen, final, overflow = {}, [], []
    for t in teams:
        if len(final) >= MAX_DEPTS:
            overflow.append(t)
            continue
        if base_counts[t['label']] == 1:
            t['name'] = t['label']
        else:
            seen[t['label']] = seen.get(t['label'], 0) + 1
            t['name'] = f"{t['label']} {seen[t['label']]}"
        final.append(t)
    teams = final
    for t in overflow:
        for k in [t['manager'], *t['helpers']]:
            flat.append(dict(task=k, path=by_id[k]['path'], area=t['area'],
                             reason=f'Proposal is limited to {MAX_DEPTS} departments; review and re-plan the rest.'))

    cap = float(L.get('spend_cap', 0.0) or 0.0)
    departments_out = []
    for t in teams:
        mgr = t['manager']
        member_ids = [mgr] + [k for k in sorted(t['helpers']) if k != mgr]
        helper_ids = [k for k in member_ids if k != mgr]
        mset = set(member_ids)
        internal = [dict(task=k, depends_on=[d for d in info[k]['deps'] if d in mset])
                    for k in member_ids if any(d in mset for d in info[k]['deps'])]
        outgoing = [dict(task=k, depends_on=[d for d in info[k]['deps'] if d not in mset])
                    for k in member_ids if any(d not in mset for d in info[k]['deps'])]
        incoming = [dict(task=j, depends_on=[d for d in info[j]['deps'] if d in mset])
                    for j in ids if j not in mset and any(d in mset for d in info[j]['deps'])]
        budget = round(cap * len(member_ids) / total, 6) if cap > 0 else None
        if budget is not None:
            budget = min(budget, round(cap, 6))
        envelope = dict(name=t['name'], **({'budget': budget} if budget is not None else {}))
        authority = _authority(member_ids, info, spec_of, cfg, L, mgr, t['existing'])
        area_list = sorted({info[k]['area'] for k in member_ids})
        roles = sorted({info[k]['role'] for k in member_ids})
        rationale = [
            f"{t['name']} · expertise {', '.join(area_list)}: {len(member_ids)} assignments with output role(s) "
            + ', '.join(roles) + '.',
            (f"Existing manager {mgr} already leads {len(helper_ids)} helper(s); the department records its envelope "
             'without changing parents.' if t['existing'] else
             f"{mgr} can lead {len(helper_ids)} helper(s) without a parent/dependency cycle: no chosen helper depends "
             f"on {mgr}. Helpers: {', '.join(helper_ids)}."),
            (f"{len(internal)} internal dependency relation(s); {len(outgoing)} outgoing and {len(incoming)} incoming "
             f"cross-team dependency relation(s).")
            if outgoing or incoming else f"{len(internal)} internal dependency relation(s); no cross-team dependencies.",
            (f"Suggested budget ${budget:.4f} is {len(member_ids)}/{total} of the ${cap:.2f} project spend cap; "
             'tools are not narrowed. Edit before applying.' if budget is not None else
             'No project spend cap is available to share; no budget is proposed. Edit before applying.'),
        ]
        if authority['operator']:
            rationale.append('Operator review is kept for: ' + ', '.join(authority['operator']) + '.')
        if authority['lead'] or authority['manager']:
            rationale.append('Delegated code review candidates: lead ' + (', '.join(authority['lead']) or 'none')
                             + '; manager ' + (', '.join(authority['manager']) or 'none') + '.')
        departments_out.append(dict(
            name=t['name'], area=t['area'], area_label=AREA_LABEL[t['area']], members=member_ids,
            manager=dict(task=mgr, path=by_id[mgr]['path'], owner='lead', temporary=True, existing=bool(t['existing']),
                         role='manager', model=by_id[mgr].get('model'), why=str(by_id[mgr].get('why') or '')[:200],
                         scope=dict(paths=[by_id[k]['path'] for k in member_ids], tasks=len(member_ids)),
                         dependencies=list(info[mgr]['deps'])),
            helpers=helper_ids,
            scope=dict(paths=[by_id[k]['path'] for k in member_ids], count=len(member_ids), areas=area_list),
            dependencies=dict(internal=internal, outgoing=outgoing, incoming=incoming),
            budget=dict(usd=budget, share_of_cap=(round(len(member_ids) / total, 4) if total else 0.0),
                        basis=('share of the project spend cap by member count; edit before applying'
                               if budget is not None else 'no spend cap available; no budget proposed')),
            envelope=envelope, review_authority=authority, rationale=rationale, existing=bool(t['existing'])))

    # Dependency clusters for explanation (undirected components over deps and parent links).
    adj = {k: set() for k in ids}
    for k in ids:
        for d in info[k]['deps']:
            adj[k].add(d)
            adj[d].add(k)
        p = info[k]['parent']
        if p:
            adj[k].add(p)
            adj[p].add(k)
    seen, clusters = set(), []
    for k in ids:
        if k in seen:
            continue
        comp, stack = [], [k]
        while stack:
            cur = stack.pop()
            if cur in seen:
                continue
            seen.add(cur)
            comp.append(cur)
            stack.extend(adj[cur] - seen)
        comp = sorted(comp)
        clusters.append(dict(tasks=comp, areas=sorted({info[x]['area'] for x in comp}),
                             internal_dependencies=sum(1 for x in comp for d in info[x]['deps'] if d in comp)))

    grouped = sum(len(d['members']) for d in departments_out)
    areas_count = len({info[k]['area'] for k in ids})
    if departments_out:
        summary = (f"Propose {len(departments_out)} department(s) with temporary manager(s) for {grouped} of {total} "
                   f"assignments across {len(clusters)} dependency cluster(s) and {areas_count} area(s); {total - grouped} "
                   f"stay flat." + (f" {len(kept)} existing department(s) kept." if kept else '')
                   + ' Nothing changes until the plan or an amendment is approved.')
    elif kept:
        summary = (f"No new department is proposed; {len(kept)} existing department(s) stay unchanged. Keep the rest of "
                   f"the plan flat: {total} assignment(s) in {len(clusters)} dependency cluster(s) across {areas_count} "
                   f"area(s); no remaining team reaches {MIN_DEPT} assignments with an available temporary manager.")
    else:
        summary = (f"Keep this plan flat: {total} assignment(s) in {len(clusters)} dependency cluster(s) across "
                   f"{areas_count} area(s); no team reaches {MIN_DEPT} assignments with an available temporary manager. "
                   'No department envelope or temporary manager is proposed.')

    # Adoption stays on the existing paths: a plan draft (editable before hads_plan), or the
    # departments-only amendment for existing managers (an amendment cannot reparent existing tasks).
    plan = copy.deepcopy(args)
    plan['assignments'] = copy.deepcopy(items)
    index = {x.get('id'): x for x in plan['assignments'] if isinstance(x, dict)}
    for d in departments_out:
        node = index.get(d['manager']['task'])
        if node is not None:
            node['department'] = dict(d['envelope'])
        if not d['existing']:
            for h in d['helpers']:
                if h in index:
                    index[h]['parent'] = d['manager']['task']
    amend_depts = [dict(task=d['manager']['task'], department=dict(d['envelope'])) for d in departments_out if d['existing']]
    amendment = (dict(summary=('Team proposal: ' + summary)[:2000], departments=amend_depts) if amend_depts else None)
    if departments_out and any(not d['existing'] for d in departments_out):
        action = ('Submit adopt.plan with hads_plan (edit first if wanted). New teams assign parent links, which only '
                  'the plan path supports; adopt.amendment covers existing manager envelopes only.')
    elif amendment:
        action = 'Submit adopt.amendment with hads_amend for existing managers; nothing applies until it is approved.'
    else:
        action = 'No plan change is proposed.'
    return dict(kind='team_proposal', shape=('departments' if (departments_out or kept) else 'flat'), summary=summary,
                scope=dict(assignments=total, areas=areas_count, clusters=len(clusters), spend_cap=cap,
                           thresholds=dict(min_dept=MIN_DEPT, flat_below=FLAT_BELOW, max_depts=MAX_DEPTS)),
                departments=departments_out, clusters=clusters, flat=flat, kept=kept,
                adopt=dict(plan=plan, amendment=amendment, action=action),
                note=('Read-only proposal. Accept or edit only through the existing hads_plan or hads_amend path; '
                      'this builder saves, plans, amends and authorises nothing.'))


def amend_args(proposal):
    """The departments-only hads_amend argument for existing managers (or None)."""
    return copy.deepcopy((proposal or {}).get('adopt', {}).get('amendment'))


def explain(proposal):
    """Plain-text explanation for the operator/lead."""
    lines = [proposal.get('summary', ''), '']
    for d in proposal.get('departments', []):
        m = d['manager']
        lines.append(f"DEPARTMENT {d['name']} · manager {m['task']} ({m['path']}) · "
                     + ('existing manager' if m['existing'] else 'temporary manager') + ' · owner ' + m['owner'])
        lines.append('  Scope: ' + ', '.join(d['scope']['paths'])[:400])
        lines.append('  Helpers: ' + (', '.join(d['helpers']) or 'none'))
        dep = d['dependencies']
        cross = [f"{x['task']} depends on {', '.join(x['depends_on'])}" for x in dep['outgoing']]
        cross += [f"{x['task']} depends on team {', '.join(x['depends_on'])}" for x in dep['incoming']]
        lines.append('  Dependencies: internal ' + (
            '; '.join(f"{x['task']}→{', '.join(x['depends_on'])}" for x in dep['internal']) or 'none')
            + '; cross-team ' + ('; '.join(cross) or 'none'))
        lines.append('  Budget: ' + ('$%.4f' % d['budget']['usd'] if d['budget']['usd'] is not None else 'not set')
                     + ' (' + d['budget']['basis'] + ')')
        a = d['review_authority']
        lines.append('  Review authority: operator [' + (', '.join(a['operator']) or 'none') + '] · lead ['
                     + (', '.join(a['lead']) or 'none') + '] · manager [' + (', '.join(a['manager']) or 'none')
                     + '] · checked auto-write [' + (', '.join(a['automatic']) or 'none') + ']')
        for r in d['rationale']:
            lines.append('  - ' + r)
        lines.append('')
    for f in proposal.get('flat', []):
        lines.append('FLAT ' + str(f.get('task') or f.get('manager') or '') + ': ' + str(f.get('reason', '')))
    for k in proposal.get('kept', []):
        lines.append('KEPT ' + str(k.get('manager')) + ': ' + str(k.get('reason', '')))
    lines.append('')
    lines.append('Apply: ' + (proposal.get('adopt') or {}).get('action', ''))
    lines.append(proposal.get('note', ''))
    return '\n'.join(lines)
