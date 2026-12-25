"""Dormant local engine. No live backend is registered by the offline CLI."""
import http.client, json, os, re, secrets, subprocess, tempfile, threading
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from pathlib import Path
from .adapters import proposal
from .context import safe
from .workspace import encode,require

CLI=Path(__file__).resolve().parents[1]/'node_modules/opencode-ai/bin/opencode.exe'

def ollama(model,messages,limit,timeout):
    require(re.fullmatch(r'[\w.:-]+',model) and 'cloud' not in model.lower(),'Local model required')
    conn=http.client.HTTPConnection('127.0.0.1',11434,timeout=timeout)
    try:
        body=encode(dict(model=model,messages=messages,stream=False,format='json',keep_alive=0,
                         options=dict(num_predict=limit,temperature=0)))
        conn.request('POST','/api/chat',body,{'Content-Type':'application/json'})
        response=conn.getresponse()
        require(response.status==200,'Local provider failed')
        result=json.loads(response.read(1024*1024))
        require(result.get('done') and not result.get('error'),'Incomplete reply')
        text=result['message']['content']
        return text,result.get('prompt_eval_count',len(encode(messages))),result.get('eval_count',len(text.encode()))
    finally:
        conn.close()

class Gateway(BaseHTTPRequestHandler):
    """One authenticated model request. Disallow ancillary inference and native tools."""
    def log_message(self,*args):
        pass

    def do_POST(self):
        server=self.server
        with server.lock:
            if self.headers.get('Authorization')!='Bearer '+server.key or self.path!='/v1/chat/completions':
                self.send_error(403)
                return
            server.count+=1
            if server.audit is not None:
                try:
                    server.audit(server.count)
                except Exception:
                    server.failure='Provider authorization expired'
                    self.send_error(403)
                    return
            if server.count!=1:
                self.send_error(409)
                return
        try:
            size=int(self.headers['Content-Length'])
            require(0<size<=1024*1024,'Oversized request')
            body=json.loads(self.rfile.read(size))
            require(body['model']=='bounded' and encode_content(body['messages']) in
                    (server.prompt,encode(server.prompt)),'Unknown request')
            # Use only the normalized user contract. CLI helper/system prompts
            # have no authority and must not silently increase model costs.
            req=server.req
            messages=[{'role':'user','content':server.prompt}]
            require(len(encode(messages))<=req['input_limit']+256,'Exceeded reserved input')
            text,i,o=server.backend(server.model,messages,req['output_limit'],req['timeout'])
            server.usage=(i,o)
            proposal(req,text)
            self.send_response(200)
            self.send_header('Content-Type','text/event-stream')
            self.end_headers()
            for delta,stop in [({'role':'assistant','content':text},None),({},'stop')]:
                event=dict(id='chatcmpl-bounded',object='chat.completion.chunk',created=1,model='bounded',
                           choices=[dict(index=0,delta=delta,finish_reason=stop)])
                self.wfile.write(('data: '+encode(event)+'\n\n').encode())
            self.wfile.write(b'data: [DONE]\n\n')
        except Exception as e:
            server.failure=type(e).__name__+(': '+str(e) if isinstance(e,ValueError) else '')
            self.send_error(400)

def encode_content(messages):
    parts=[]
    for m in messages:
        if m['role']=='user':
            content=m['content']
            parts.append(content if isinstance(content,str) else ''.join(p.get('text','') for p in content))
    return '\n'.join(parts)

class LocalOpenCode:
    def __init__(self,models,backend,permit,audit=None):
        self.models=models
        self.backend=backend
        self.permit=permit
        self.audit=audit

    def __call__(self,req):
        model=self.models[req['model']]
        require(self.permit(req,model) is True,'Live execution locked')
        with tempfile.TemporaryDirectory() as tmp, ThreadingHTTPServer(('127.0.0.1',0),Gateway) as server:
            folder=Path(tmp)
            server.lock=threading.Lock()
            server.key=secrets.token_hex(24)
            server.count=0
            server.audit=self.audit
            server.model=model
            server.backend=self.backend
            server.req=req
            prefix=('Return only JSON {"choice":"...","reason":"..."}. ' if req['tools']==['decide'] else
                    'Return only JSON {"path":'+encode(req['scope'])+',"content":"..."} or {"question":"..."}. ')
            server.prompt=safe(prefix+encode(req['messages']))
            server.failure=''
            cfg={'enabled_providers':['hads'],'provider':{'hads':{
                'npm':'@ai-sdk/openai-compatible','name':'HADS',
                'options':{'baseURL':f'http://127.0.0.1:{server.server_port}/v1','apiKey':server.key},
                'models':{'bounded':{'name':'bounded'}}}},'model':'hads/bounded','small_model':'hads/bounded',
                'permission':{'*':'deny'},'share':'disabled','autoupdate':False}
            env={k:v for k,v in os.environ.items() if k.upper() in
                 ('PATH','SYSTEMROOT','WINDIR','COMSPEC','PATHEXT','TEMP','TMP','LANG')}
            for k in ('HOME','USERPROFILE','XDG_DATA_HOME','XDG_CONFIG_HOME','XDG_CACHE_HOME','XDG_STATE_HOME','APPDATA','LOCALAPPDATA'):
                env[k]=str(folder/k)
                Path(env[k]).mkdir()
            env.update(OPENCODE_CONFIG_CONTENT=encode(cfg),OPENCODE_DISABLE_MODELS_FETCH='1',
                       OPENCODE_DISABLE_AUTOUPDATE='1',OPENCODE_DISABLE_DEFAULT_PLUGINS='1',NO_PROXY='127.0.0.1,localhost')
            threading.Thread(target=server.serve_forever,daemon=True).start()
            try:
                p=subprocess.run([str(CLI),'run','--title','HADS assignment','--pure','--format','json',
                                  '--model','hads/bounded',server.prompt],cwd=folder,env=env,text=True,encoding='utf8',
                                 capture_output=True,timeout=req['timeout'],stdin=subprocess.DEVNULL,
                                 creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
                events=[json.loads(line) for line in p.stdout.splitlines() if line.startswith('{')]
                require(not server.failure and not p.returncode and server.count==1 and
                        not any(e['type'] in ('error','tool_use') for e in events),'OpenCode rejected '+server.failure)
                text=''.join(e['part']['text'] for e in events if e.get('type')=='text').strip()
                return proposal(req,text),*server.usage
            finally:
                server.shutdown()

def offline_engine(store,req):
    """Only the scripted callback is reachable through this controller entry point."""
    def audit(number):
        with store.edit({'gateway':req['id'],'request':number}) as s:
            u=s['usage'][req['id']]
            u.setdefault('requests',[]).append({'number':number,'at':s['cursor']+1})
        from .store import authorize
        state=store.read()
        authorize(state,store.token,True)
        require(state['tasks'][req['task']]['owner']==req['id'],'Revoked assignment')

    def scripted(model,messages,limit,timeout):
        text=encode(req['fixture'])
        return text,len(encode(messages)),len(text)

    return LocalOpenCode({req['model']:'scripted-loopback'},scripted,
                         lambda request,model:model=='scripted-loopback',audit)(req)
