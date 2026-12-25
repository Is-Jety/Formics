"""Minimal MCP stdio client for operator-enrolled tool servers (initialize, tools/list, tools/call).

HADS starts the enrolled command itself with a fixed argument list (never a model-supplied command line),
a reduced environment, no console window and a deadline. One process per call; it is terminated
afterwards. Replies are size-limited JSON-RPC lines. Only results are returned; server stderr is
discarded so it cannot leak into prompts."""
import json
import os
import queue
import subprocess
import threading
import time
from .workspace import require

MAX_LINE=48*1024*1024
VERSION='2025-11-25'


class Server:
    def __init__(self,command,args=(),timeout=120,env=None):
        base={k:v for k,v in os.environ.items() if k.upper() in ('SYSTEMROOT','WINDIR','TEMP','TMP','PATH','USERPROFILE','LOCALAPPDATA','APPDATA')}
        base.update(env or {})
        self.deadline=time.monotonic()+timeout
        self.p=subprocess.Popen([command,*args],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
                                env=base,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        self.lines=queue.Queue()
        threading.Thread(target=self._read,daemon=True).start()
        self.next=0

    def _read(self):
        try:
            for line in iter(lambda:self.p.stdout.readline(MAX_LINE+1),b''):
                self.lines.put(line)
        finally:
            self.lines.put(None)

    def send(self,method,params=None,notify=False):
        msg={'jsonrpc':'2.0','method':method}
        if params is not None:
            msg['params']=params
        if not notify:
            self.next+=1
            msg['id']=self.next
        self.p.stdin.write((json.dumps(msg)+'\n').encode())
        self.p.stdin.flush()
        if notify:
            return None
        while True:
            left=self.deadline-time.monotonic()
            require(left>0,'Tool server deadline')
            try:
                line=self.lines.get(timeout=left)
            except queue.Empty:
                raise TimeoutError('Tool server deadline') from None
            require(line is not None,'Tool server exited')
            require(len(line)<=MAX_LINE,'Tool reply too large')
            try:
                reply=json.loads(line)
            except ValueError:
                continue    # servers may print non-protocol lines; ignore them
            if reply.get('id')==msg['id']:
                require('error' not in reply,'Tool server returned an error')
                return reply.get('result',{})

    def close(self):
        try:
            self.p.stdin.close()
        except OSError:
            pass
        try:
            self.p.wait(timeout=3)
        except subprocess.TimeoutExpired:
            self.p.kill()
            self.p.wait(timeout=5)
        self.p.stdout.close()


def list_tools(command,args,timeout=60,env=None):
    """initialize + tools/list only. Returns the server's tool entries (name, description, inputSchema)."""
    s=Server(command,args,timeout,env)
    try:
        s.send('initialize',{'protocolVersion':VERSION,'capabilities':{},'clientInfo':{'name':'hads','version':'1'}})
        s.send('notifications/initialized',notify=True)
        tools=s.send('tools/list').get('tools',[])
        require(isinstance(tools,list),'Unexpected tools/list result')
        return tools
    finally:
        s.close()


def call(command,args,tool,arguments,timeout=120,env=None):
    """Run one tools/call. Returns the result's content blocks."""
    s=Server(command,args,timeout,env)
    try:
        s.send('initialize',{'protocolVersion':VERSION,'capabilities':{},'clientInfo':{'name':'hads','version':'1'}})
        s.send('notifications/initialized',notify=True)
        names=[t.get('name') for t in s.send('tools/list').get('tools',[])]
        require(tool in names,'The server does not offer '+tool)
        result=s.send('tools/call',{'name':tool,'arguments':arguments})
        require(not result.get('isError'),'The tool reported an error')
        content=result.get('content')
        require(isinstance(content,list),'Unexpected tool result')
        return content
    finally:
        s.close()
