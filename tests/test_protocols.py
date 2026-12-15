import http.server, threading, json, os, subprocess, sys, tempfile, pathlib, time, http.client, re, socket

REPO = pathlib.Path(__file__).resolve().parent.parent
CC = str(REPO / 'cc.py')
hits = []
lock = threading.Lock()

def sse_chunk(headers, event, data, is_event_data=False):
    if is_event_data:
        payload = f"event: {event}\ndata: {json.dumps(data)}\n\n".encode()
    else:
        payload = f"data: {json.dumps(data)}\n\n".encode()
    headers.wfile.write(f"{len(payload):X}\r\n".encode() + payload + b"\r\n")
    headers.wfile.flush()

class MockHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    def log_message(self,*a): pass
    def _read_json(self):
        n=int(self.headers.get('content-length') or 0)
        raw=self.rfile.read(n)
        try: return json.loads(raw)
        except Exception: return {}
    def _record(self, data):
        with lock:
            hits.append({
                'path': self.path,
                'authorization': self.headers.get('Authorization'),
                'x-api-key': self.headers.get('x-api-key'),
                'api-key': self.headers.get('api-key'),
                'anthropic-version': self.headers.get('anthropic-version'),
                'body': data,
            })
    def _json(self, status, obj):
        payload=json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header('Content-Type','application/json')
        self.send_header('Content-Length',str(len(payload)))
        self.end_headers(); self.wfile.write(payload)
    def _start_sse(self):
        self.send_response(200)
        self.send_header('Content-Type','text/event-stream')
        self.send_header('Transfer-Encoding','chunked')
        self.end_headers()
    def _end_sse(self):
        self.wfile.write(b"0\r\n\r\n"); self.wfile.flush()
    def do_POST(self):
        data=self._read_json()
        self._record(data)
        path=self.path.split('?')[0]
        model=data.get('model')
        if path.endswith('/chat/completions'):
            if model=='bad-model':
                self._json(429, {"error":{"message":"rate limited by mock","type":"rate_limit"}})
                return
            if data.get('stream') and model!='json-stream':
                self._start_sse()
                sse_chunk(self,None,{"id":"chatcmpl-1","model":model,"choices":[{"index":0,"delta":{"role":"assistant","reasoning_content":"think "}}]})
                time.sleep(0.01)
                sse_chunk(self,None,{"id":"chatcmpl-1","model":model,"choices":[{"index":0,"delta":{"reasoning_content":"more"}}]})
                time.sleep(0.01)
                sse_chunk(self,None,{"id":"chatcmpl-1","model":model,"choices":[{"index":0,"delta":{"content":"Hello "}}]})
                time.sleep(0.01)
                sse_chunk(self,None,{"id":"chatcmpl-1","model":model,"choices":[{"index":0,"delta":{"content":"world"}}]})
                time.sleep(0.01)
                sse_chunk(self,None,{"id":"chatcmpl-1","model":model,"choices":[{"index":0,"delta":{"tool_calls":[{"index":0,"id":"call_abc","type":"function","function":{"name":"Bash","arguments":"{\"command\":"}}]}}]})
                time.sleep(0.01)
                sse_chunk(self,None,{"id":"chatcmpl-1","model":model,"choices":[{"index":0,"delta":{"tool_calls":[{"index":0,"function":{"arguments":"\"ls\"}"}}]}}]})
                time.sleep(0.01)
                sse_chunk(self,None,{"id":"chatcmpl-1","model":model,"choices":[{"index":0,"delta":{},"finish_reason":"tool_calls"}]})
                time.sleep(0.01)
                sse_chunk(self,None,{"id":"chatcmpl-1","model":model,"choices":[],"usage":{"prompt_tokens":20,"completion_tokens":9}})
                payload=b"data: [DONE]\n\n"
                self.wfile.write(f"{len(payload):X}\r\n".encode()+payload+b"\r\n"); self.wfile.flush()
                self._end_sse()
            else:
                self._json(200, {
                    "id":"chatcmpl-1","model":model,
                    "choices":[{"index":0,"message":{
                        "role":"assistant","content":"hi-mock","reasoning_content":"think-mock",
                        "tool_calls":[{"id":"call_1","type":"function","function":{"name":"Bash","arguments":"{\"command\":\"pwd\"}"}}]
                    },"finish_reason":"tool_calls"}],
                    "usage":{"prompt_tokens":12,"completion_tokens":7,"prompt_tokens_details":{"cached_tokens":2}},
                })
        elif path.endswith('/responses'):
            if data.get('stream'):
                self._start_sse()
                sse_chunk(self,"response.created",{"type":"response.created","response":{"id":"resp_1","model":model}},True)
                sse_chunk(self,"response.reasoning_summary_text.delta",{"type":"response.reasoning_summary_text.delta","delta":"why "},True)
                sse_chunk(self,"response.output_text.delta",{"type":"response.output_text.delta","delta":"Hi "},True)
                sse_chunk(self,"response.output_text.delta",{"type":"response.output_text.delta","delta":"there"},True)
                sse_chunk(self,"response.output_item.added",{"type":"response.output_item.added","output_index":2,"item":{"id":"fc_1","type":"function_call","call_id":"call_x","name":"Read","arguments":""}},True)
                sse_chunk(self,"response.function_call_arguments.delta",{"type":"response.function_call_arguments.delta","item_id":"fc_1","output_index":2,"delta":"{\"file\":"},True)
                sse_chunk(self,"response.function_call_arguments.delta",{"type":"response.function_call_arguments.delta","item_id":"fc_1","output_index":2,"delta":"\"a.txt\"}"},True)
                sse_chunk(self,"response.output_item.done",{"type":"response.output_item.done","output_index":2,"item":{"id":"fc_1","type":"function_call","call_id":"call_x","name":"Read","arguments":"{\"file\":\"a.txt\"}"}},True)
                sse_chunk(self,"response.completed",{"type":"response.completed","response":{
                    "id":"resp_1","model":model,"status":"completed",
                    "output":[
                        {"type":"reasoning","summary":[{"type":"summary_text","text":"why "}]},
                        {"type":"message","role":"assistant","content":[{"type":"output_text","text":"Hi there"}]},
                        {"type":"function_call","call_id":"call_x","name":"Read","arguments":"{\"file\":\"a.txt\"}"}
                    ],
                    "usage":{"input_tokens":30,"output_tokens":8}
                }},True)
                self._end_sse()
            else:
                self._json(200, {
                    "id":"resp_1","model":model,"status":"completed",
                    "output":[
                        {"type":"reasoning","summary":[{"type":"summary_text","text":"why-mock"}]},
                        {"type":"message","role":"assistant","content":[{"type":"output_text","text":"hi-resp"}]},
                        {"type":"function_call","call_id":"call_r","name":"Read","arguments":"{\"file\":\"x.txt\"}"}
                    ],
                    "usage":{"input_tokens":15,"output_tokens":6}
                })
        elif path.endswith('/messages'):
            # Anthropic passthrough mock
            if data.get('stream'):
                self._start_sse()
                resp={"id":"msg_a","type":"message","role":"assistant","model":data.get("model"),"content":[]}
                def ev(e,d):
                    p=f"event: {e}\ndata: {json.dumps(d)}\n\n".encode()
                    self.wfile.write(f"{len(p):X}\r\n".encode()+p+b"\r\n"); self.wfile.flush()
                ev("message_start",{"type":"message_start","message":{**resp,"usage":{"input_tokens":1,"output_tokens":0}}})
                ev("content_block_start",{"type":"content_block_start","index":0,"content_block":{"type":"text","text":""}})
                ev("content_block_delta",{"type":"content_block_delta","index":0,"delta":{"type":"text_delta","text":"anth"}})
                ev("content_block_stop",{"type":"content_block_stop","index":0})
                ev("message_delta",{"type":"message_delta","delta":{"stop_reason":"end_turn","stop_sequence":None},"usage":{"output_tokens":1}})
                ev("message_stop",{"type":"message_stop"})
                self._end_sse()
            else:
                self._json(200, {"id":"msg_a","type":"message","role":"assistant","model":data.get("model"),
                    "content":[{"type":"text","text":"anth-mock"}],"stop_reason":"end_turn","stop_sequence":None,
                    "usage":{"input_tokens":3,"output_tokens":2}})
        else:
            self._json(404, {"error":{"message":"not found "+path}})

srv = http.server.ThreadingHTTPServer(('127.0.0.1',0), MockHandler)
threading.Thread(target=srv.serve_forever, daemon=True).start()
mp = srv.server_address[1]
tmp = pathlib.Path(tempfile.mkdtemp(prefix='cc_proto_'))
cfgp = tmp/'providers.json'; tokp = tmp/'token'; logp = tmp/'router.log'
s = socket.socket(); s.bind(('127.0.0.1', 0)); rport = s.getsockname()[1]; s.close()
cfg = {
  "default":"oa:m1","router_port":rport,
  "providers":{
    "oa":{"name":"OA","protocol":"openai-chat","base_url":f"http://127.0.0.1:{mp}/v1","api_key":"keyoa","auth_type":"bearer","map_effort":True,
          "models":{"m1":{"model":"gpt-test"},"bad":{"model":"bad-model"},"js":{"model":"json-stream"}}},
    "ak":{"name":"AK","protocol":"openai-chat","base_url":f"http://127.0.0.1:{mp}/api/paas/v4","api_key":"keyak","auth_type":"api-key",
          "models":{"m":{"model":"ak-model"}}},
    "na":{"name":"NA","protocol":"openai-chat","base_url":f"http://127.0.0.1:{mp}/v1/","api_key":"","auth_type":"none",
          "models":{"m":{"model":"na-model"}}},
    "rs":{"name":"RS","protocol":"openai-responses","base_url":f"http://127.0.0.1:{mp}/v1","api_key":"keyrs","auth_type":"bearer","map_effort":True,
          "models":{"r1":{"model":"resp-test"}}},
    "anth":{"name":"Anth","protocol":"anthropic","base_url":f"http://127.0.0.1:{mp}/anthropic","api_key":"keyanth","auth_type":"bearer",
            "models":{"a1":{"model":"upstream-a"}}},
  }
}
cfgp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2))
env=dict(os.environ)
for k in list(env):
    if k.startswith('ANTHROPIC_') or k=='CLAUDE_CODE_SUBAGENT_MODEL': env.pop(k,None)
env.update({'CC_PROVIDERS_FILE':str(cfgp),'CC_ROUTER_TOKEN_FILE':str(tokp),'CC_ROUTER_LOG':str(logp),'CC_ROUTER_PORT':str(rport)})

def cc(*args):
    p=subprocess.run([sys.executable,CC]+list(args),env=env,capture_output=True,text=True)
    if p.returncode!=0:
        print('CC ERR',args,p.stdout,p.stderr)
    return p
cc('router','start')
token=tokp.read_text().strip()

def post(path, payload, timeout=20):
    c=http.client.HTTPConnection('127.0.0.1',rport,timeout=timeout)
    body=json.dumps(payload,ensure_ascii=False).encode()
    c.request('POST',path,body=body,headers={'Authorization':'Bearer '+token,'Content-Type':'application/json'})
    r=c.getresponse(); raw=r.read(); headers=dict(r.getheaders()); status=r.status; c.close()
    return status, headers, raw

def parse_anthropic_sse(raw):
    text=raw.decode('utf-8','replace')
    events=[]
    for block in text.split('\n\n'):
        ev=None; datas=[]
        for line in block.splitlines():
            if line.startswith('event:'): ev=line[6:].strip()
            elif line.startswith('data:'): datas.append(line[5:].lstrip())
        if datas:
            events.append((ev, json.loads('\n'.join(datas))))
    return events

def check(cond, msg):
    if not cond:
        raise AssertionError(msg)

# ---- Test 1: OpenAI chat non-stream ----
payload={
 "model":"oa:m1","max_tokens":1000,"temperature":0.2,"stream":False,
 "system":[{"type":"text","text":"sys1"},{"type":"text","text":"sys2"}],
 "output_config":{"effort":"max"},
 "tools":[{"name":"Bash","description":"run","input_schema":{"type":"object","properties":{"command":{"type":"string"}}}}],
 "tool_choice":{"type":"auto"},
 "messages":[
   {"role":"user","content":[{"type":"text","text":"hello"},{"type":"image","source":{"type":"base64","media_type":"image/png","data":"AAAA"}}]},
   {"role":"assistant","content":[{"type":"thinking","thinking":"hmm","signature":"x"},{"type":"text","text":"calling"},{"type":"tool_use","id":"toolu_1","name":"Bash","input":{"command":"ls"}}]},
   {"role":"user","content":[{"type":"tool_result","tool_use_id":"toolu_1","content":[{"type":"text","text":"out"}],"is_error":False},{"type":"text","text":"thanks"}]}
 ]}
hits.clear()
st,hdr,raw=post('/v1/messages?beta=true',payload)
check(st==200, f"chat nonstream status {st} {raw[:300]}")
up=hits[-1]; b=up['body']
check(up['path'].startswith('/v1/chat/completions'), up['path'])
check(up['authorization']=='Bearer keyoa', up)
check(b['model']=='gpt-test' and b['stream'] is False, b)
check(b['messages'][0]=={'role':'system','content':'sys1\nsys2'}, b['messages'])
check(b['messages'][1]['role']=='user' and isinstance(b['messages'][1]['content'],list) and b['messages'][1]['content'][1]['type']=='image_url', b['messages'][1])
check(b['messages'][2]['tool_calls'][0]['function']['arguments']=='{"command":"ls"}', b['messages'][2])
check(b['messages'][3]['role']=='tool' and b['messages'][3]['tool_call_id']=='toolu_1' and b['messages'][3]['content']=='out', b['messages'][3])
check(b['tools'][0]['type']=='function' and b['tools'][0]['function']['name']=='Bash', b['tools'])
check(b['tool_choice']=='auto' and b['max_tokens']==1000 and b['temperature']==0.2 and b['reasoning_effort']=='high', b)
msg=json.loads(raw)
types=[x['type'] for x in msg['content']]
check(types==['thinking','text','tool_use'], msg)
check(msg['content'][2]['input']=={'command':'pwd'}, msg)
check(msg['stop_reason']=='tool_use' and msg['usage']['input_tokens']==12 and msg['usage']['output_tokens']==7, msg)
check(msg['usage'].get('cache_read_input_tokens')==2, msg)
print('TEST 1 chat non-stream OK')

# ---- Test 2: OpenAI chat streaming ----
hits.clear()
payload2={"model":"oa:m1","max_tokens":500,"stream":True,"messages":[{"role":"user","content":"hi"}],"output_config":{"effort":"max"}}
st,hdr,raw=post('/v1/messages?beta=true',payload2)
check(st==200 and 'text/event-stream' in hdr.get('Content-Type',''), (st,hdr))
up=hits[-1]; b=up['body']
check(b['stream'] is True and b['stream_options']=={'include_usage':True} and b['reasoning_effort']=='high', b)
events=parse_anthropic_sse(raw)
names=[e for e,_ in events]
check(names[0]=='message_start' and names[-1]=='message_stop', names)
starts=[(d['index'],d['content_block']) for e,d in events if e=='content_block_start']
check(any(cb['type']=='thinking' for _,cb in starts) and any(cb['type']=='text' for _,cb in starts) and any(cb['type']=='tool_use' for _,cb in starts), starts)
tool_starts=[cb for _,cb in starts if cb['type']=='tool_use']
check(tool_starts[0]['id']=='call_abc' and tool_starts[0]['name']=='Bash', tool_starts)
thinking=''.join(d['delta']['thinking'] for e,d in events if e=='content_block_delta' and d['delta'].get('type')=='thinking_delta')
text=''.join(d['delta']['text'] for e,d in events if e=='content_block_delta' and d['delta'].get('type')=='text_delta')
tool_json=''.join(d['delta']['partial_json'] for e,d in events if e=='content_block_delta' and d['delta'].get('type')=='input_json_delta')
check(thinking=='think more', thinking)
check(text=='Hello world', text)
check(tool_json=='{"command":"ls"}', tool_json)
md=[d for e,d in events if e=='message_delta'][0]
check(md['delta']['stop_reason']=='tool_use' and md['usage']['output_tokens']==9 and md['usage'].get('input_tokens')==20, md)
print('TEST 2 chat stream OK')

# ---- Test 3: Responses non-stream ----
hits.clear()
payload_r={
 "model":"rs:r1","max_tokens":800,"stream":False,
 "system":"You are sys","output_config":{"effort":"max"},
 "tools":[{"name":"Read","description":"read file","input_schema":{"type":"object","properties":{"file":{"type":"string"}}}}],
 "tool_choice":{"type":"tool","name":"Read"},
 "messages":[
   {"role":"user","content":"read x"},
   {"role":"assistant","content":[{"type":"tool_use","id":"toolu_r","name":"Read","input":{"file":"x.txt"}}]},
   {"role":"user","content":[{"type":"tool_result","tool_use_id":"toolu_r","content":"filedata"}]}
 ]}
st,hdr,raw=post('/v1/messages?beta=true',payload_r)
check(st==200, f"resp nonstream {st} {raw[:300]}")
up=hits[-1]; b=up['body']
check(up['path'].startswith('/v1/responses'), up['path'])
check(up['authorization']=='Bearer keyrs', up)
check(b['model']=='resp-test' and b.get('instructions')=='You are sys' and b.get('stream') is False, b)
check(b.get('max_output_tokens')==800 and b.get('store') is False, b)
check(b.get('reasoning')=={'effort':'high'}, b)
check(b['tools'][0]=={'type':'function','name':'Read','description':'read file','parameters':{'type':'object','properties':{'file':{'type':'string'}}}}, b['tools'])
check(b['tool_choice']=={'type':'function','name':'Read'}, b['tool_choice'])
check(any(i.get('type')=='function_call' and i.get('call_id')=='toolu_r' and i.get('name')=='Read' for i in b['input']), b['input'])
check(any(i.get('type')=='function_call_output' and i.get('call_id')=='toolu_r' and i.get('output')=='filedata' for i in b['input']), b['input'])
msg=json.loads(raw)
check([x['type'] for x in msg['content']]==['thinking','text','tool_use'], msg)
check(msg['content'][0]['thinking']=='why-mock' and msg['content'][1]['text']=='hi-resp', msg)
check(msg['content'][2]['input']=={'file':'x.txt'}, msg)
check(msg['stop_reason']=='tool_use' and msg['usage']['input_tokens']==15 and msg['usage']['output_tokens']==6, msg)
print('TEST 3 responses non-stream OK')

# ---- Test 4: Responses streaming ----
hits.clear()
payload_rs={"model":"rs:r1","max_tokens":500,"stream":True,"messages":[{"role":"user","content":"hi"}],"output_config":{"effort":"max"}}
st,hdr,raw=post('/v1/messages?beta=true',payload_rs)
check(st==200 and 'text/event-stream' in hdr.get('Content-Type',''), (st,hdr))
events=parse_anthropic_sse(raw)
names=[e for e,_ in events]
check(names[0]=='message_start' and names[-1]=='message_stop', names)
starts=[cb for e,d in events if e=='content_block_start' for cb in [d['content_block']]]
check([cb['type'] for cb in starts]==['thinking','text','tool_use'], starts)
thinking=''.join(d['delta']['thinking'] for e,d in events if e=='content_block_delta' and d['delta'].get('type')=='thinking_delta')
text=''.join(d['delta']['text'] for e,d in events if e=='content_block_delta' and d['delta'].get('type')=='text_delta')
tool_json=''.join(d['delta']['partial_json'] for e,d in events if e=='content_block_delta' and d['delta'].get('type')=='input_json_delta')
check(thinking=='why ', thinking)
check(text=='Hi there', text)
check(tool_json=='{"file":"a.txt"}', tool_json)
md=[d for e,d in events if e=='message_delta'][0]
check(md['delta']['stop_reason']=='tool_use' and md['usage']['output_tokens']==8 and md['usage'].get('input_tokens')==30, md)
print('TEST 4 responses stream OK')

# ---- Test 5: auth api-key / none / trailing slash path ----
hits.clear()
st,hdr,raw=post('/v1/messages',{"model":"ak:m","max_tokens":10,"stream":False,"messages":[{"role":"user","content":"hi"}]})
check(st==200, (st,raw[:200]))
up=hits[-1]
check(up['path'].startswith('/api/paas/v4/chat/completions'), up['path'])
check(up['api-key']=='keyak' and up['authorization'] is None and up['x-api-key'] is None, up)
hits.clear()
st,hdr,raw=post('/v1/messages',{"model":"na:m","max_tokens":10,"stream":False,"messages":[{"role":"user","content":"hi"}]})
check(st==200, (st,raw[:200]))
up=hits[-1]
check(up['path'].startswith('/v1/chat/completions'), up['path'])
check(up['authorization'] is None and up['api-key'] is None and up['x-api-key'] is None, up)
print('TEST 5 auth/path OK')

# ---- Test 6: Anthropic passthrough + count_tokens ----
hits.clear()
st,hdr,raw=post('/v1/messages?beta=true',{"model":"anth:a1","max_tokens":10,"stream":False,"messages":[{"role":"user","content":"hi"}]})
check(st==200, (st,raw[:200]))
up=hits[-1]
check(up['path'].startswith('/anthropic/v1/messages'), up['path'])
check(up['authorization']=='Bearer keyanth' and up['body']['model']=='upstream-a' and up['anthropic-version']=='2023-06-01', up)
msg=json.loads(raw); check(msg['content'][0]['text']=='anth-mock', msg)
# count_tokens local for non-anthropic
n_hits=len(hits)
st,hdr,raw=post('/v1/messages/count_tokens?beta=true',{"model":"oa:m1","messages":[{"role":"user","content":"hello world"*10}]})
check(st==200 and len(hits)==n_hits, (st,len(hits)))
ct=json.loads(raw); check(isinstance(ct.get('input_tokens'),int) and ct['input_tokens']>0, ct)
# anthropic stream passthrough
st,hdr,raw=post('/v1/messages?beta=true',{"model":"anth:a1","max_tokens":10,"stream":True,"messages":[{"role":"user","content":"hi"}]})
check(st==200 and b'anth' in raw, raw[:200])
print('TEST 6 anthropic passthrough + count_tokens OK')

# ---- Test 7: error propagation ----
st,hdr,raw=post('/v1/messages',{"model":"oa:bad","max_tokens":10,"stream":False,"messages":[{"role":"user","content":"hi"}]})
check(st==429, (st,raw[:200]))
err=json.loads(raw)
check(err.get('type')=='error' and 'rate limited' in err['error']['message'], err)
print('TEST 7 error status OK')

# ---- Test 8: stream requested but upstream returns JSON -> SSE ----
hits.clear()
st,hdr,raw=post('/v1/messages',{"model":"oa:js","max_tokens":10,"stream":True,"messages":[{"role":"user","content":"hi"}]})
check(st==200 and 'text/event-stream' in hdr.get('Content-Type',''), (st,hdr))
ev=parse_anthropic_sse(raw)
check(any(e=='message_start' for e,_ in ev) and any(e=='message_stop' for e,_ in ev), ev)
txt=''.join(d['delta']['text'] for e,d in ev if e=='content_block_delta' and d['delta'].get('type')=='text_delta')
check(txt=='hi-mock', txt)
print('TEST 8 json-fallback stream OK')

cc('router','stop')
import shutil, tempfile
shutil.rmtree(tmp, ignore_errors=True)
print('ALL PROTOCOL TESTS PASSED')
