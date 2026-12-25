"""Operator-initiated check of the saved OpenCode Go key. One tiny request, fixed result labels.
Never returns response text, headers or the key. Run only from the local key tool."""
import http.client
import json
import ssl

HOST='opencode.ai'
PATH='/inference/go/openai/v1/chat/completions'
MODEL='deepseek-v4.1-flash'
MAX_TOKENS=16

RESULTS={200:'Key accepted. OpenCode Go answered a test request.',
         401:'Key rejected (HTTP 401). Replace the saved key.',
         403:'Key not permitted (HTTP 403). Check the Go Plus subscription for this key.',
         402:'Payment required (HTTP 402). Check Go Plus billing or balance.',
         429:'Rate or quota limit (HTTP 429). The key was not confirmed. Try later.'}


def request_body():
    return json.dumps({'model':MODEL,'messages':[{'role':'user','content':'Reply with OK.'}],
                       'max_tokens':MAX_TOKENS,'reasoning_effort':'low','stream':False}).encode()


def check(key,connect=None):
    from .free_provider import valid_key
    if not valid_key(key):
        return 'No valid saved key. Save a key first.'
    conn=(connect or (lambda:http.client.HTTPSConnection(HOST,timeout=30,context=ssl.create_default_context())))()
    try:
        conn.request('POST',PATH,body=request_body(),headers={'Authorization':'Bearer '+key,
                     'Content-Type':'application/json','Accept':'application/json'})
        response=conn.getresponse()
        response.read(65536)
        status=response.status
    except (OSError,http.client.HTTPException):
        return 'No connection to OpenCode Go. Check the network. The key was not tested.'
    finally:
        key=None
        conn.close()
    if status in RESULTS:
        return RESULTS[status]
    if status in (400,404,422):
        return f'Request not accepted (HTTP {status}). The service or model may have changed. Key not confirmed.'
    return f'OpenCode Go error (HTTP {status}). The key was not confirmed.'
