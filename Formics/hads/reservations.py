"""Per-request token and Go dollar reservations. One calculation for batch preview, admission,
dispatch and the ledger.

What is estimated and what is enforceable:
- Prompt and system tokens are estimated from the finished text: ASCII bytes / 3 plus one token per
  non-ASCII character. Real tokenizers usually produce fewer tokens, so this errs high.
- Client overhead (instructions and tool schemas a client adds) starts at a per-client floor and
  rises to the largest overhead observed in this project's settled calls. Observations never lower it.
- Output is a bound. OpenCode Go enforces it (OPENCODE_EXPERIMENTAL_OUTPUT_TOKEN_MAX). Codex and
  Claude subscriptions do not accept an output cap here, so their bound is checked after the reply.
- Provider token, request, slot and Go dollar caps and the project spend cap are enforced at
  admission against these reservations, then reconciled to measured usage when a call settles.
- Unknown clients reserve the legacy fixed amount. Unknown models reserve at least that amount.
"""
import math
from .workspace import require

GO = 'opencode-go'
IN_TOKENS = OUT_TOKENS = 65536
LEGACY = IN_TOKENS+OUT_TOKENS+256         # the former fixed per-call reservation (131,328)
CALL_BOUND = 0.055                        # Go dollars for 65,536 input plus 65,536 output, with headroom
ROUND = 256                               # reservations round up to this many tokens
MAX_OUTPUT = 384000                       # the longest answer any known Go model gives
PROMPT_BYTES = 2_600_000                  # longest request text. What really fits is decided by the model's context
MIN_OUTPUT = 4096                         # below this a reply is not useful: block instead
USD_STEP = 0.0001
OBSERVE = 20                              # recent settled calls used to raise the overhead floor

# Floors, not constants. Authorized one-word probes reported 6,604 input tokens for Codex and 674 for
# Claude; OpenCode Go adds its own agent prompt. Settled calls in the project can only raise these.
OVERHEAD = {'codex': 8192, 'claude': 2048, GO: 4096}

# Models with known limits and relative cost tiers (1 = cheapest within the provider). The tiers order
# candidates for automatic selection; they are not prices. The Go models are as models.dev listed them
# on 2026-12-25, with dollars per million tokens (in, out). Context windows marked assumed equal the legacy reservation. Anything else is unknown: never zero cost.
CODE = frozenset({'text', 'code'})
CATALOG = {
    GO: {'glm-5.3-flash': dict(context=1000000, output=131072, cost=1, caps=CODE, source='catalog', price=(.15, .5)),
         'deepseek-v4.1-flash': dict(context=1000000, output=384000, cost=2, caps=CODE, source='catalog', price=(.15, .6)),
         'minimax-m3.1-flash': dict(context=1000000, output=524288, cost=2, caps=CODE, source='catalog', price=(.15, .6))},
    'codex': {'gpt-5.6-luna': dict(context=LEGACY, output=OUT_TOKENS, cost=1, caps=CODE, source='assumed')},
    'claude': {'haiku': dict(context=200000, output=OUT_TOKENS, cost=1, caps=CODE, source='catalog'),
               'sonnet': dict(context=200000, output=OUT_TOKENS, cost=3, caps=CODE, source='catalog'),
               'opus': dict(context=200000, output=OUT_TOKENS, cost=5, caps=CODE, source='catalog')},
}


def round_up(n, step=ROUND):
    return int(math.ceil(n/step)*step)


def usd_up(x):
    return round(math.ceil(round(x/USD_STEP, 6))*USD_STEP, 4)


def tokens(text):
    """Conservative token estimate for finished text."""
    ascii_bytes = len(text.encode('ascii', 'ignore'))
    return math.ceil(ascii_bytes/3)+(len(text)-ascii_bytes)


def _agent(client):
    if client in OVERHEAD:
        return None
    from . import agents
    return agents.get(client)


def overhead(s, client):
    base = OVERHEAD.get(client)
    if base is None:
        cfg = _agent(client)
        if not cfg:
            return None
        from .agents import OVERHEAD as AGENT_OVERHEAD
        base = AGENT_OVERHEAD[cfg['type']]
    rows = sorted((u for u in s.get('usage', {}).values() if u.get('engine') == client and u['state'] == 'settled'
                   and isinstance(u.get('estimate'), dict)), key=lambda u: u.get('started') or u.get('deadline', 0))
    seen = [u['input']-u['estimate']['prompt']-u['estimate']['system'] for u in rows[-OBSERVE:]]
    return round_up(max([base, *seen]))


def go_usd(inp, out, price=None):
    """With a known price: that, with a tenth on top. Else an upper bound: cost = in*r_in + out*r_out <= max(in/IN, out/OUT) * CALL_BOUND."""
    if price:
        return usd_up(1.1*(inp*price[0]+out*price[1])/1e6)
    return usd_up(CALL_BOUND*max(inp/IN_TOKENS, out/OUT_TOKENS))


def estimate(s, client, model, prompt, system, output=OUT_TOKENS):
    """Reservation for one finished request. Raises ValueError when it cannot fit the model."""
    p, sy = tokens(prompt), tokens(system)
    over = overhead(s, client)
    if over is None:
        return dict(prompt=p, system=sy, overhead=None, input=IN_TOKENS, output=OUT_TOKENS, total=LEGACY,
                    context=None, usd=CALL_BOUND, basis='unknown client: legacy fixed reservation',
                    enforced_output=False)
    info = CATALOG.get(client, {}).get(model)
    cfg = _agent(client)
    if info is None and cfg and cfg.get('context'):
        info = dict(context=cfg['context'], output=OUT_TOKENS, cost=1, caps=CODE, source='operator')
    inp = p+sy+over
    if client==GO:
        from .run_limits import controls
        cfg_limits=controls(s)
        ceiling=cfg_limits.get('go_input')
        require(not ceiling or inp<=ceiling,'Prompt too large for project input limit')
        output=min(output,cfg_limits.get('go_output',OUT_TOKENS))
    if info is None:
        out = output if client==GO and cfg_limits.get('go_output',OUT_TOKENS)<OUT_TOKENS else OUT_TOKENS
        total = round_up(max(LEGACY, inp+out))
        context, basis = None, 'unknown model: at least the legacy reservation'
    else:
        context = info['context']
        out = min(output, info['output'], context-inp)
        require(out >= MIN_OUTPUT, f'Prompt too large for {model}: about {inp:,} input tokens of a '
                f'{context:,}-token context. Reduce dependency excerpts in Settings.')
        total = round_up(inp+out)
        basis = 'estimated prompt + client overhead + bounded output ('+info['source']+' context)'
    return dict(prompt=p, system=sy, overhead=over, input=inp, output=out, total=total, context=context,
                usd=go_usd(inp, out, (info or {}).get('price')) if client == GO else agent_usd(cfg, inp, out), basis=basis,
                enforced_output=client == GO or bool(cfg and cfg['type'] != 'cli'))


def agent_usd(cfg, inp, out):
    """Dollar bound for an added agent with operator prices (input estimate plus output bound), else None."""
    if not cfg or cfg.get('price_in') is None or cfg.get('price_out') is None:
        return None
    return usd_up(inp*cfg['price_in']/1e6 + out*cfg['price_out']/1e6)


def need(est, count=1):
    return dict(requests=count, slots=count, tokens=est['total'], usd=est['usd'] or 0.0)


def add(total, extra):
    return {k: total.get(k, 0)+extra[k] for k in ('requests', 'slots', 'tokens', 'usd')}


def floor(client):
    """Smallest possible standard call: a coarse gate before any prompt exists."""
    return dict(requests=1, slots=1, tokens=round_up(OVERHEAD.get(client, LEGACY-MIN_OUTPUT)+MIN_OUTPUT),
                usd=CALL_BOUND if client == GO else 0.0)


def legacy():
    return dict(requests=1, slots=1, tokens=LEGACY, usd=CALL_BOUND)


def charged_tokens(u):
    """Tokens a call counts against provider caps. Measured once known, else the reservation. Never both."""
    if u['state'] == 'settled':
        return u['input']+u['output']
    measured = u.get('measured') or (u.get('diagnostic') or {}).get('reported') or {}
    if type(measured.get('input')) is int and type(measured.get('output')) is int and u['state'] == 'error':
        return measured['input']+measured['output']
    return u.get('reserved', LEGACY)


def reported_usd(u):
    """What the client said a request cost, also when its answer could not be used. None when nobody knows."""
    if u['state'] == 'settled':
        return u.get('cost')
    cost = ((u.get('diagnostic') or {}).get('reported') or {}).get('cost')
    return cost if isinstance(cost, (int, float)) and not isinstance(cost, bool) else None


def charged_usd(u):
    if u['state'] == 'settled':
        return u['cost']
    known = reported_usd(u)
    if known is not None:
        return known
    if u.get('released'):
        return 0.0          # the operator checked the bill and stopped counting it
    held = u.get('usd_reserved', CALL_BOUND)
    return held if held is not None else 0.0


def settle(u, i, o, cached, cost):
    u.update(input=i, output=o, cached=cached, cost=cost, state='settled')
    if u.get('reserved') and i+o > u['reserved']:
        u['overrun'] = i+o-u['reserved']


def describe():
    return dict(method='Per request: estimated prompt and system tokens, client overhead floor raised by '
                       'observed calls, and a bounded output. Rounded up to '+str(ROUND)+' tokens.',
                enforced='OpenCode Go output cap; provider token, request, slot and Go dollar caps; project spend cap.',
                estimated='Prompt tokens and client overhead for all clients; output for Codex and Claude subscriptions.',
                unknown='Unknown clients reserve '+f'{LEGACY:,}'+' tokens; unknown models at least that.')
