"""One disposable LangGraph task, real OpenCode CLI, scripted loopback model."""
import json, os, subprocess, tempfile, threading
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import TypedDict
for key in ('LANGSMITH_TRACING','LANGCHAIN_TRACING_V2','LANGCHAIN_TRACING'):
    os.environ[key]='false'
from langgraph.graph import StateGraph, START, END
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import interrupt, Command
ROOT=Path(__file__).resolve().parent
CLI=ROOT/'node_modules/opencode-ai/bin/opencode.exe'
TASK='Return just this replacement line for our synthetic fixture: return a + b'
ANSWER='return a + b'

class Provider(BaseHTTPRequestHandler):
    def log_message(self,*args): pass
    def do_POST(self):
        body=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        if body.get('model')!='fixture':
            self.send_error(400)
            return
        self.server.calls+=1
        self.send_response(200)
        self.send_header('Content-Type','text/event-stream')
        self.end_headers()
        for delta,stop in [({'role':'assistant','content':ANSWER},None),({},'stop')]:
            msg={'id':'chatcmpl-test','object':'chat.completion.chunk','created':1,'model':'fixture',
                 'choices':[{'index':0,'delta':delta,'finish_reason':stop}]}
            self.wfile.write(('data: '+json.dumps(msg)+'\n\n').encode())
        self.wfile.write(b'data: [DONE]\n\n')

def invoke(folder,port):
    url=f'http://127.0.0.1:{port}/v1'
    cfg={'enabled_providers':['hadsfixture'],'provider':{'hadsfixture':{
        'npm':'@ai-sdk/openai-compatible','name':'Synthetic',
        'options':{'baseURL':url,'apiKey':'fixture'},
        'models':{'fixture':{'name':'fixture'}}}},
        'model':'hadsfixture/fixture','small_model':'hadsfixture/fixture',
        'permission':{'*':'deny'},'share':'disabled','autoupdate':False}
    env={k:v for k,v in os.environ.items() if k.upper() in
         ('PATH','SYSTEMROOT','WINDIR','COMSPEC','PATHEXT','TEMP','TMP','LANG','LOCALAPPDATA')}
    for k in ('HOME','USERPROFILE','XDG_DATA_HOME','XDG_CONFIG_HOME','XDG_CACHE_HOME','XDG_STATE_HOME','APPDATA','LOCALAPPDATA'):
        env[k]=str(folder/k)
        Path(env[k]).mkdir(exist_ok=True)
    env.update(OPENCODE_CONFIG_CONTENT=json.dumps(cfg),OPENCODE_DISABLE_MODELS_FETCH='1',
               OPENCODE_DISABLE_AUTOUPDATE='1',OPENCODE_DISABLE_DEFAULT_PLUGINS='1',NO_PROXY='127.0.0.1,localhost')
    r=subprocess.run([str(CLI),'run','--title','HADS fixture','--pure','--format','json','--model','hadsfixture/fixture',TASK],
        cwd=folder,env=env,text=True,encoding='utf8',capture_output=True,timeout=60,stdin=subprocess.DEVNULL)
    events=[json.loads(line) for line in r.stdout.splitlines() if line.startswith('{')]
    if r.returncode or any(e.get('type')=='error' for e in events) or not events:
        raise RuntimeError((r.stderr+r.stdout)[-1400:])
    return ''.join(e['part']['text'] for e in events if e.get('type')=='text').strip()

class State(TypedDict,total=False):
    task:str
    line:str
    verified:bool

def graph(db,folder,port):
    def gate(s):
        if interrupt(s['task'])!='allow fixture': raise ValueError('Denied')
        return {'task':s['task']}
    def worker(s): return {'line':invoke(folder,port)}
    def check(s):
        if s['line']!=ANSWER: raise ValueError('Unexpected output')
        (folder/'fixture.py').write_text('def add(a, b):\n    '+s['line']+'\n')
        return {'verified':True}
    g=StateGraph(State)
    for name,fn in [('gate',gate),('worker',worker),('check',check)]: g.add_node(name,fn)
    for a,b in [(START,'gate'),('gate','worker'),('worker','check'),('check',END)]: g.add_edge(a,b)
    return g.compile(checkpointer=db)

def main():
    with tempfile.TemporaryDirectory() as tmp, ThreadingHTTPServer(('127.0.0.1',0),Provider) as server:
        folder=Path(tmp)
        server.calls=0
        threading.Thread(target=server.serve_forever,daemon=True).start()
        cfg={'configurable':{'thread_id':'smoke-1'}}
        path=str(folder/'test.sqlite')
        try:
            with SqliteSaver.from_conn_string(path) as db:
                app=graph(db,folder,server.server_port)
                app.invoke({'task':TASK},cfg)
                assert app.get_state(cfg).next==('gate',) and server.calls==0
            print('PASS paused with zero model requests, checkpoint closed')
            with SqliteSaver.from_conn_string(path) as db:
                app=graph(db,folder,server.server_port)
                result=app.invoke(Command(resume='allow fixture'),cfg)
                assert result['verified'] and server.calls==1 and not app.get_state(cfg).next
            with SqliteSaver.from_conn_string(path) as db:
                state=graph(db,folder,server.server_port).get_state(cfg)
                assert state.values['verified'] and not state.next
            print('PASS resumed, OpenCode exited, exact fixture checked, completion persisted')
            print('Scripted HTTP requests:',server.calls,'Live AI calls: 0')
        finally: server.shutdown()
if __name__=='__main__': main()
