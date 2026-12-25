"""Loopback relay between the OpenCode CLI and the Go endpoint. It forwards one worker's
requests unchanged and counts streamed characters so HADS can see progress while the model
reasons or writes. It never stores, logs or returns request or response content."""
import http.client
import json
import ssl
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

UPSTREAM=('https','opencode.ai',443,'/inference/go/openai/v1')
MAX_REQUESTS=2
MAX_BYTES=16*1024*1024
# Transparent relay: forward every header except hop-by-hop ones. OpenCode sends its own session
# headers (x-opencode-session, x-opencode-request, ...) to opencode-* providers. Dropping them got
# HTTP 400 from the Go service. Accept-Encoding is replaced so the stream stays
# countable.
HOP={'host','content-length','connection','keep-alive','proxy-authenticate','proxy-authorization','proxy-connection',
     'te','trailer','trailers','transfer-encoding','upgrade','accept-encoding','content-encoding'}


class Stats:
    def __init__(self):
        self.lock=threading.Lock()
        self.data=dict(requests=0,status=None,chunks=0,reasoning_chars=0,answer_chars=0,bytes=0,
                       finish=None,first=None,last=None,error=None,provider_error=None)

    def update(self,**changes):
        with self.lock:
            for k,v in changes.items():
                if k in ('chunks','reasoning_chars','answer_chars','bytes','requests'):
                    self.data[k]+=v
                else:
                    self.data[k]=v

    def snapshot(self):
        with self.lock:
            return dict(self.data)


FINISH={'stop','length','tool_calls','content_filter','function_call'}


def count(line,stats):
    """Classify one SSE line by delta field and length. Content is discarded."""
    if not line.startswith(b'data:'):
        return
    payload=line[5:].strip()
    if not payload or payload==b'[DONE]':
        return
    try:
        msg=json.loads(payload)
        choice=(msg.get('choices') or [{}])[0]
        delta=choice.get('delta') or {}
    except (ValueError,AttributeError,IndexError,TypeError):
        return
    reasoning=sum(len(delta[k]) for k in ('reasoning_content','reasoning') if isinstance(delta.get(k),str))
    answer=len(delta['content']) if isinstance(delta.get('content'),str) else 0
    finish=choice.get('finish_reason') if isinstance(choice,dict) else None
    stats.update(chunks=1,reasoning_chars=reasoning,answer_chars=answer)
    if finish in FINISH:
        stats.update(finish=finish)


def provider_error(body,key):
    """Short provider error text for a non-2xx reply, with the key and secrets removed."""
    from .context import safe
    try:
        obj=json.loads(body)
        err=obj.get('error',obj) if isinstance(obj,dict) else {}
        if isinstance(err,str):
            err={'message':err}
        parts=[str(err.get(k)) for k in ('type','code','param','message') if isinstance(err,dict) and err.get(k)]
        text=' | '.join(parts)
    except (ValueError,AttributeError,TypeError):
        text=body[:200].decode('utf8','replace')
    text=''.join(c if c.isprintable() and c.isascii() else ' ' for c in text.replace(key,'[key]'))[:240]
    try:
        safe(text)
    except ValueError:
        return '[provider message withheld: possible credential]'
    return text or None


def start(key,upstream=UPSTREAM):
    """Return (server, stats). base_url is http://127.0.0.1:PORT/v1. Caller must shutdown()."""
    scheme,host,port,base=upstream
    if upstream!=UPSTREAM and not (scheme=='http' and host=='127.0.0.1'):
        raise ValueError('Relay upstream must be OpenCode Go or a loopback fixture')
    stats=Stats()
    expected='Bearer '+key

    class Handler(BaseHTTPRequestHandler):
        protocol_version='HTTP/1.0'

        def log_message(self,*args):
            pass

        def deny(self,code):
            self.send_response(code)
            self.send_header('Content-Length','0')
            self.end_headers()

        def do_GET(self):
            self.deny(404)

        def do_POST(self):
            if (self.path!='/v1/chat/completions' or self.client_address[0]!='127.0.0.1'
                    or self.headers.get('Authorization')!=expected):
                return self.deny(403)
            if stats.snapshot()['requests']>=MAX_REQUESTS:
                return self.deny(429)
            stats.update(requests=1)
            length=int(self.headers.get('Content-Length') or 0)
            if not 0<length<=4*1024*1024:
                return self.deny(413)
            body=self.rfile.read(length)
            headers={k:v for k,v in self.headers.items() if k.lower() not in HOP}
            headers['Accept-Encoding']='identity'
            conn=(http.client.HTTPSConnection(host,port,timeout=180,context=ssl.create_default_context())
                  if scheme=='https' else http.client.HTTPConnection(host,port,timeout=180))
            try:
                conn.request('POST',base+'/chat/completions',body=body,headers=headers)
                resp=conn.getresponse()
                stats.update(status=resp.status,first=time.time(),last=time.time())
                if resp.status>=400:
                    data=resp.read(65536)
                    stats.update(provider_error=provider_error(data,key))
                    self.send_response(resp.status)
                    for k,v in resp.getheaders():
                        if k.lower() not in HOP:
                            self.send_header(k,v)
                    self.send_header('Content-Length',str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return
                self.send_response(resp.status)
                for k,v in resp.getheaders():
                    if k.lower() not in HOP:
                        self.send_header(k,v)
                self.end_headers()
                total=0
                while True:
                    line=resp.readline(1024*1024)
                    if not line:
                        break
                    total+=len(line)
                    if total>MAX_BYTES:
                        stats.update(error='Response too large')
                        break
                    stats.update(bytes=len(line),last=time.time())
                    count(line,stats)
                    self.wfile.write(line)
                    self.wfile.flush()
            except (OSError,http.client.HTTPException) as exc:
                stats.update(error=type(exc).__name__)
                if stats.snapshot()['status'] is None:
                    try:
                        self.deny(502)
                    except OSError:
                        pass
            finally:
                body=None
                conn.close()

    server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
    server.daemon_threads=True
    threading.Thread(target=server.serve_forever,daemon=True).start()
    return server,stats
