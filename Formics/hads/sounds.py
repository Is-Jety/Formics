"""Listen to the sounds a project makes in code, without playing it up to that moment.

The lead names a script for each sound. The hidden, locked browser (render.py) runs it with an audio device that writes down
instead of playing, and hands the samples back as the colours of its picture. Formics keeps them as WAV files. The user hears
them in Reviews and says which are not right, or the lead does under lead_looks, as for design pictures.

state['sounds'] = {key: dict(title, sounds=[dict(title, wav, seconds, peak, loud, shape)], status, wrong, note, by, stages)}"""
import io
import json
import math
import struct
import time
import wave
from html import escape

from . import looks, pixels, render
from .store import uid
from .workspace import digest, require

RATE, WIDTH, HEIGHT = 32000, 1024, 600           # one picture holds 19 seconds
LONGEST, MOST, KEPT = 15, 12, 40
LONG = 60                                        # in the engine, where no picture has to hold it

# The page's own audio device and its own clock. The clock runs ahead first, so that a melody made with setTimeout writes down
# all of its notes at their right moment. Then everything is recorded in one go. What the page does "now" (start, stop, a new
# volume) gets the time of that clock, and disconnecting does nothing, or notes would be gone before they are recorded.
# The browser takes its picture when it has nothing to do, so a short busy loop keeps it
# waiting. It counts, because the clock of the browser stands still while a script is busy.
PAGE = '''<!doctype html><body style="margin:0"><canvas id="formics-out" width="%(w)d" height="%(h)d" style="display:block"></canvas>
<script>(function(){var A=new OfflineAudioContext(1,%(n)d,%(rate)d),tick=window.setInterval.bind(window),stop=window.clearInterval.bind(window),Q=[],id=1,now=0,over=false;
A.resume=function(){return Promise.resolve()};A.close=A.suspend=A.resume;Object.defineProperty(A,"currentTime",{get:function(){return now/1000}});
AudioNode.prototype.disconnect=function(){};["start","stop"].forEach(function(n){[OscillatorNode,AudioBufferSourceNode,ConstantSourceNode].forEach(function(T){var f=T.prototype[n];T.prototype[n]=function(w){var a=[].slice.call(arguments);a[0]=Math.max(+w||0,now/1000);return f.apply(this,a)}})});
var V=Object.getOwnPropertyDescriptor(AudioParam.prototype,"value");Object.defineProperty(AudioParam.prototype,"value",{get:V.get,set:function(v){if(now>0)this.setValueAtTime(v,now/1000);else V.set.call(this,v)}});
window.AudioContext=window.webkitAudioContext=function(){return A};
var add=function(f,ms,every,a){var k=id++;Q.push({k:k,f:f,at:now+Math.max(1,+ms||0),every:every?Math.max(1,+ms||0):0,a:a});return k};
window.setTimeout=function(f,ms){return add(f,ms,false,[].slice.call(arguments,2))};window.setInterval=function(f,ms){return add(f,ms,true,[].slice.call(arguments,2))};
window.requestAnimationFrame=function(f){return add(f,16.7,false,[now+16.7])};window.clearTimeout=window.clearInterval=window.cancelAnimationFrame=function(k){Q=Q.filter(function(q){return q.k!==k})};
performance.now=function(){return now};
var run=function(to){for(var g=0;g<500;g++){var n=null;Q.forEach(function(q){if(q.at<=to&&(!n||q.at<n.at))n=q});if(!n)break;now=Math.max(now,n.at);if(n.every)n.at=now+n.every;else Q=Q.filter(function(q){return q!==n});if(typeof n.f==="function")n.f.apply(window,n.a)}now=Math.max(now,to)};
var paint=function(put){var c=document.getElementById("formics-out").getContext("2d"),im=c.createImageData(%(w)d,%(h)d);for(var i=0;i<im.data.length/4;i++){put(i,im.data,i*4);im.data[i*4+3]=255}c.putImageData(im,0,0);over=true};
var fail=function(e){if(over)return;var m=unescape(encodeURIComponent(String(e&&e.message||e))).slice(0,300);paint(function(i,d,o){if(i<m.length){d[o]=m.charCodeAt(i);d[o+2]=90}})};
window.addEventListener("error",function(e){fail(e.message)});
window.formicsRecord=function(play){try{play();for(var t=0;t<%(sec)s*1000;t+=10)run(t);
A.startRendering().then(function(b){if(over)return;var s=b.getChannelData(0);paint(function(i,d,o){if(i<s.length){var v=Math.max(0,Math.min(65535,Math.round((s[i]+1)*32767.5)));d[o]=v>>8;d[o+1]=v&255;d[o+2]=200}})}).catch(fail)}catch(e){fail(e)}};
var I=tick(function(){if(over)return stop(I);for(var x=0;x<4e6;x++);},2)})();</script>'''


def capture(code, play, seconds):
    """Samples from -1 to 1 of what play does after the scripts in code ran."""
    n = int(RATE*seconds)
    inner = (PAGE % dict(w=WIDTH, h=HEIGHT, n=n, rate=RATE, sec=seconds)+''.join('<script>'+c.replace('</script', '<\\/script')+'</script>' for c in code)
             + '<script>formicsRecord(function(){'+play.replace('</script', '<\\/script')+'\n});</script>')
    policy = render.POLICY.format("script-src 'unsafe-inline'; ")
    document = ('<!doctype html><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="'+policy+'"><style>html,body{margin:0;overflow:hidden}iframe{border:0;width:100vw;height:100vh;display:block}</style>'
                '<iframe sandbox="allow-scripts" srcdoc="'+escape(inner, quote=True)+'"></iframe>')
    raw = pixels.Bitmap(render.shoot(document, WIDTH, HEIGHT)).raw()
    if raw[2] == 90:
        text = bytes(raw[i] for i in range(0, 900, 3) if raw[i+2] == 90).decode('utf8', 'replace')
        raise ValueError('The script stopped: '+''.join(c for c in text if c.isprintable())[:200])
    require(raw[2] == 200 and raw[n*3-1] == 200, 'The sound was not finished in time. Use fewer seconds')
    return [(raw[i]*256+raw[i+1])/32767.5-1 for i in range(0, n*3, 3)]


def pitch(samples):
    """The strongest tone in the loudest quarter second, in Hz. Someone who can not hear finds a wrong octave with it."""
    size = min(8192, len(samples))
    at = max(range(0, max(1, len(samples)-size+1), size//2 or 1), key=lambda i: sum(v*v for v in samples[i:i+size:4]))
    part = [v*(.5-.5*math.cos(2*math.pi*i/size)) for i, v in enumerate(samples[at:at+size])]
    best = (0, 0)
    for n in range(24, 109):                    # the notes of a piano and a little more
        hz = 440*2**((n-69)/12)
        c, a, b = 2*math.cos(2*math.pi*hz/RATE), 0.0, 0.0
        for v in part:
            a, b = v+c*a-b, a
        best = max(best, (a*a+b*b-c*a*b, hz))
    return round(best[1])


def pack(samples):
    """(WAV bytes, facts) with silence at the end cut off."""
    peak = max(map(abs, samples))
    last = next((i for i in range(len(samples)-1, -1, -1) if abs(samples[i]) > .001), 0)
    samples = samples[:min(len(samples), last+RATE//20)]
    out = io.BytesIO()
    with wave.open(out, 'wb') as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(struct.pack(f'<{len(samples)}h', *(int(max(-1, min(1, v))*32767) for v in samples)))
    step = max(1, len(samples)//160)
    shape = [round(max(map(abs, samples[i:i+step])), 3) for i in range(0, len(samples), step)][:160]
    # Loudness of its loudest tenth of a second, which is what an ear notices.
    part = RATE//10
    loud = max(math.sqrt(sum(v*v for v in samples[i:i+part])/part) for i in range(0, len(samples), part))
    return out.getvalue(), dict(seconds=round(len(samples)/RATE, 2), pitch=pitch(samples), peak=round(peak, 3), loud=round(20*math.log10(loud)) if loud > .00001 else -99, shape=shape)


# ---------------------------------------------------------------- the ledger

def view(s):
    return s.get('sounds') or {}


def waiting(s):
    """Sets nobody has listened to yet."""
    return [k for k, r in view(s).items() if r['status'] == 'open']


def version(r):
    return digest([r['title'], r['created'], [x['wav'] for x in r['sounds']]])


def summary(s):
    """For hads_status."""
    return [dict(id=k, title=r['title'], state='waits for '+('you' if looks.with_lead(s) else 'the user') if r['status'] == 'open' else r['status'],
                 **({'not_right': r['wrong']} if r['wrong'] else {}), **({'note': r['note'][:300]} if r['note'] else {}))
            for k, r in sorted(view(s).items(), key=lambda kv: kv[1]['created'])[-6:]]


def schema():
    text = lambda n, about: dict(type='string', minLength=1, maxLength=n, description=about)
    return dict(
        record=dict(type='object', additionalProperties=False, required=['title', 'files', 'sounds'], properties=dict(
            title=text(100, 'What this set is, for example Sounds of the night. The same title takes the place of the older set'),
            files=dict(type='array', minItems=1, maxItems=16, items=dict(type='string'), description='Scripts to load, in order'),
            setup=text(2000, 'JavaScript before every sound, for example Game.sound.start()'),
            sounds=dict(type='array', minItems=1, maxItems=MOST, items=dict(type='object', additionalProperties=False, required=['title', 'play'], properties=dict(
                title=text(60, 'What the user hears, in plain words'), play=text(2000, 'JavaScript that plays it, at the volume of the game. In a Godot project GDScript with stage (a Node3D to add players to) and tree'),
                seconds=dict(type='number', minimum=.2, maximum=LONG, description=f'Longest it can last, 4 if left out, up to {LONGEST} for a web page. Silence at the end is cut')))),
            private=dict(type='boolean', description='true: only measure, the user does not get it'))),
        decide=dict(type='object', additionalProperties=False, required=['id', 'good', 'note'], properties=dict(
            id=text(20, 'From hads_status'), good=dict(type='boolean'), wrong=dict(type='array', maxItems=MOST, items=dict(type='string')), note=text(1000, 'Your reason'))))


def lead(store, s, args):
    """The hads_sounds tool."""
    require(isinstance(args, dict) and len(args) <= 1 and set(args) <= set(schema()), 'Use {} to read, or one of record and decide')
    if not args:
        return dict(sounds=summary(s), note='Record the sounds of a project so that the user can hear each one in Reviews. Each sound takes some seconds to record.')
    if 'decide' in args:
        a = args['decide']
        require(looks.with_lead(s), 'The user decides about sounds here, in Monitor > Reviews. Tell them that they can listen')
        require(isinstance(a, dict) and {'id', 'good', 'note'} <= set(a) <= {'id', 'good', 'note', 'wrong'} and a['id'] in view(s) and str(a['note']).strip(), 'decide needs id, good and note')
        decide(store, a['id'], version(view(s)[a['id']]), bool(a['good']), a.get('wrong', []), a['note'], actor='lead')
        return dict(sounds=summary(store.read()))
    return record(store, s, args['record'])


def record(store, s, a):
    from . import design, succession
    from .run_limits import limits
    require(limits(s).get('pictures'), 'The user has not allowed Formics to run code for pictures and sounds yet: Settings, Approvals, Take pictures of code')
    need = schema()['record']
    require(isinstance(a, dict) and set(need['required']) <= set(a) <= set(need['properties']), 'record needs title, files and sounds')
    title = str(a['title']).strip()
    require(0 < len(title) <= 100, 'title: 1-100 characters')
    design.check_text(title, 'title')
    require(isinstance(a['files'], list) and 0 < len(a['files']) <= 16 and all(isinstance(p, str) for p in a['files']), 'files: list the scripts')
    require(isinstance(a['sounds'], list) and 0 < len(a['sounds']) <= MOST, f'sounds: 1-{MOST}')
    used = {}
    read = looks.reader(store, s, used)
    code = [read(p) for p in a['files']]
    missing = [p for p, body in zip(a['files'], code) if body is None]
    require(not missing, 'These files are not written yet: '+', '.join(missing)[:200])
    from . import godot
    engine = godot.is_godot(s)
    longest = LONG if engine else LONGEST
    code, names, made = [c.decode('utf8', 'replace') for c in code], set(), []
    for x in a['sounds']:
        require(isinstance(x, dict) and {'title', 'play'} <= set(x) <= {'title', 'play', 'seconds'} and all(isinstance(x[k], str) and x[k].strip() for k in ('title', 'play')), 'Each sound needs title and play')
        name, seconds = x['title'].strip()[:60], x.get('seconds', 4)
        require(name not in names, 'Two sounds have the same title: '+name)
        require(type(seconds) in (int, float) and .2 <= seconds <= longest, f'seconds: 0.2-{longest}')
        design.check_text(name, 'title')
        names.add(name)
        try:
            wav, facts = pack(godot.capture(store, s, (str(a['setup'])+'\n' if a.get('setup') else '')+x['play'], seconds) if engine else capture(code, str(a.get('setup') or '')+';\n'+x['play'], seconds))
        except ValueError as exc:
            require(False, f'{name}: {str(exc)[:220]}')
        require(facts['loud'] > -80, f'{name}: nothing to hear. Does it need setup, or a click first?')
        made.append(dict(facts, title=name, wav=store.put(wav) if not a.get('private') else ''))
    heard = [dict(title=x['title'], seconds=x['seconds'], loudness_db=x['loud'], peak=x['peak'], strongest_tone_hz=x['pitch']) for x in made]
    if a.get('private'):
        return dict(heard=heard, note='Only measured. Around -20 dB is clear, below -40 dB is hard to hear, a peak of 1 is cut off.')
    key = uid()[:10]
    with store.edit({'sounds': key}, 'lead', acquire=True) as now:
        require(succession.epoch(now) == succession.epoch(s), 'Lead changed')
        sets = now.setdefault('sounds', {})
        for old in [k for k, r in sets.items() if r['title'] == title]+sorted(sets, key=lambda k: sets[k]['created'])[:max(0, len(sets)-KEPT+1)]:
            sets.pop(old, None)
        sets[key] = dict(id=key, title=title, sounds=made, status='open', wrong=[], note='', by='', stages=used, created=time.time())
    from .catalog import heard as catalog_heard
    catalog_heard(store, title, made)
    return dict(id=key, heard=heard, note=('Decide with decide.' if looks.with_lead(s) else 'The user can listen in Reviews and says what is not right. Tell them.')
                + ' Around -20 dB is clear, below -40 dB is hard to hear, a peak of 1 is cut off.')


def decide(store, key, expected, good, wrong=(), note='', actor='operator'):
    """All of it sounds right, or some of it does not."""
    from . import notices
    from .context import safe
    note = safe((note or '').strip())[:1000]
    with store.edit({'sounds_decided': key, 'good': bool(good)}, actor, acquire=True) as s:
        r = view(s).get(key)
        require(r and version(r) == expected and r['status'] == 'open', 'These sounds changed or were already decided. Listen again')
        wrong = [x['title'] for x in r['sounds'] if x['title'] in set(wrong)]
        require(good or wrong or note, 'Mark the sounds that are not right, or write what bothers you')
        r.update(status='good' if good else 'changes', wrong=[] if good else wrong, note=note, by=actor, ended=time.time())
        if actor == 'operator':
            notices.add(s, 'sounds', f"Sounds, {r['title']}: the user "+('likes them' if good else 'wants changes'+(' to '+', '.join(wrong) if wrong else ''))+(' · '+note[:300] if note else ''))


# ---------------------------------------------------------------- hearing them

def play(store, ident):
    """Play a stored WAV on this PC. A new one stops the one before. None stops."""
    import winsound
    if ident is None:
        return winsound.PlaySound(None, 0)
    folder = store.folder/'previews'
    folder.mkdir(exist_ok=True)
    file = folder/(ident[:16]+'.wav')
    if not file.exists():
        file.write_bytes(store.get(ident))
    winsound.PlaySound(str(file), winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
