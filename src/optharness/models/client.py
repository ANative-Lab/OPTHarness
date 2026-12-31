from __future__ import annotations
import json, os, time, random, urllib.request, urllib.error
import http.client
from dataclasses import dataclass, field
from pathlib import Path
from .catalog import base_url_env, credential_env, model_api_key, model_base_url
from .task_budget import task_budget

def _load_project_env():
    """Read only this project's .env file."""
    path=Path(__file__).resolve().parents[3]/".env"
    if not path.is_file(): return
    for line in path.read_text(encoding="utf-8").splitlines():
        line=line.strip()
        if not line or line.startswith("#") or "=" not in line: continue
        key,value=line.split("=",1); os.environ.setdefault(key.strip(),value.strip().strip('"').strip("'"))
if __package__ == "optharness.models":
    _load_project_env()

@dataclass
class Usage:
    input_tokens:int=0; output_tokens:int=0; requests:int=0; retries:int=0; latency_ms:float=0
    errors:list[dict]=field(default_factory=list)
    accounting_exact:bool=True
    response_details:list[dict]=field(default_factory=list)
    def add(self, other):
        self.input_tokens += other.input_tokens; self.output_tokens += other.output_tokens
        self.requests += other.requests; self.retries += other.retries; self.latency_ms += other.latency_ms
        self.errors.extend(other.errors)
        self.accounting_exact = self.accounting_exact and other.accounting_exact
        self.response_details.extend(other.response_details)
    def to_dict(self): return self.__dict__.copy()

class ModelError(RuntimeError):
    def __init__(self,message,category="unknown",status=None,usage=None):
        super().__init__(message); self.category=category; self.status=status; self.usage=usage or Usage()

def _read_response(resp, deadline, limit=16*1024*1024, truncate=False):
    """Bound complete bodies, including HTTP error bodies, by time and size."""
    chunks=[]; size=0
    while True:
        remaining=deadline-time.perf_counter()
        if remaining<=0: raise TimeoutError('API response exceeded request deadline')
        sock=getattr(getattr(getattr(resp,'fp',None),'raw',None),'_sock',None)
        if sock is not None: sock.settimeout(remaining)
        reader=resp.read1 if hasattr(resp,'read1') else resp.read
        chunk=reader(min(65536,limit-size+1))
        if not chunk: break
        chunks.append(chunk); size+=len(chunk)
        if size>=limit and truncate: return b''.join(chunks)[:limit]
        if size>limit: raise ModelError('API response exceeds size limit','response')
    return b''.join(chunks)

def _read_stream_response(resp, deadline, observe=None, limit=16*1024*1024):
    """Read bounded SSE events; never score a disconnected partial answer.

    Reasoning deltas keep the connection active but are not answer content.
    Every socket read shares one wall-clock deadline, even with heartbeats.
    """
    pending=b''; event=[]; size=0; parts=[]; finish=None; model=None; usage={}; reasoning_chars=0
    def consume():
        nonlocal finish,model,usage,reasoning_chars
        if not event:return False
        raw=b'\n'.join(event).strip();event.clear()
        if raw==b'[DONE]':return True
        data=json.loads(raw)
        if not isinstance(data,dict):raise ModelError('API stream event must be an object','response')
        if data.get('error'):
            raise ModelError('API stream error: '+json.dumps(data['error'],ensure_ascii=False),'provider')
        if data.get('model'):model=data['model']
        if data.get('usage') is not None:
            usage=data['usage']
            if not isinstance(usage,dict):raise ModelError('API usage must be an object','response')
        if observe:observe(usage,model)
        choices=data.get('choices') or []
        if not isinstance(choices,list):raise ModelError('API stream choices must be a list','response')
        for choice in choices:
            if not isinstance(choice,dict):raise ModelError('API stream choice must be an object','response')
            if choice.get('index',0)!=0:continue
            delta=choice.get('delta') or {}
            if not isinstance(delta,dict):raise ModelError('API stream delta must be an object','response')
            content=delta.get('content')
            reasoning=delta.get('reasoning_content') or delta.get('reasoning')
            if isinstance(reasoning,str):reasoning_chars+=len(reasoning)
            if content is not None:
                if not isinstance(content,str):raise ModelError('API stream content must be text','response')
                parts.append(content)
            if choice.get('finish_reason') is not None:finish=choice['finish_reason']
        return False
    while True:
        remaining=deadline-time.perf_counter()
        if remaining<=0:raise TimeoutError('API stream exceeded request deadline')
        sock=getattr(getattr(getattr(resp,'fp',None),'raw',None),'_sock',None)
        if sock is not None:sock.settimeout(remaining)
        reader=resp.read1 if hasattr(resp,'read1') else resp.read
        chunk=reader(min(65536,limit-size+1))
        if not chunk:
            raise ModelError('API stream disconnected before [DONE]; partial answer discarded','network')
        size+=len(chunk)
        if size>limit:raise ModelError('API response exceeds size limit','response')
        pending+=chunk
        while b'\n' in pending:
            line,pending=pending.split(b'\n',1);line=line.rstrip(b'\r')
            if line.startswith(b'data:'):event.append(line[5:].lstrip(b' '))
            elif not line and consume():
                if finish is None:raise ModelError('API stream completed without finish_reason','response')
                return dict(model=model,usage=usage,reasoning_chars=reasoning_chars,choices=[dict(message={'content':''.join(parts)},finish_reason=finish)])

def output_expansion_steps(initial, ceiling):
    """Number of doubling retries in a predeclared output policy."""
    initial=int(initial); ceiling=int(ceiling or initial); steps=0
    while initial<ceiling:
        initial=min(initial*2,ceiling); steps+=1
    return steps

class LocalHeuristicModel:
    """Deterministic offline model for reproducible engineering tests.

    It performs answer extraction/arithmetic and is deliberately exposed as a
    model provider, so no external project or key is required for a smoke run.
    """
    name="local-heuristic"
    def complete(self, messages, **kwargs):
        question=messages[-1].get("content","")
        system = messages[0].get("content", "") if messages[0].get("role") == "system" else ""
        answer = self.answer(question)
        if system and not kwargs.get("_structured"):
            from optharness.runtime.loops.react import LEGACY_REACT_INSTRUCTIONS, REACT_INSTRUCTIONS
            from optharness.runtime.memory import REVIEW_PROMPT
            if system == REVIEW_PROMPT:
                answer = json.dumps({"thought": "", "action": {"name": "skip", "arguments": ""}})
            elif REACT_INSTRUCTIONS in system or LEGACY_REACT_INSTRUCTIONS in system:
                answer = json.dumps({"thought": "", "action": {"name": "finish", "arguments": answer}})
        u=Usage(input_tokens=max(1,len(question.split())), output_tokens=max(1,len(answer.split())), requests=1)
        return answer,u
    @staticmethod
    def answer(q):
        l=q.lower()
        known={"capital of france":"Paris","red planet":"Mars","wrote hamlet":"William Shakespeare",
          "largest ocean":"Pacific Ocean","plants absorb":"Carbon dioxide","12 multiplied by 3":"36",
          "spoken in brazil":"Portuguese","continents":"7","chemical symbol for water":"H2O",
          "mona lisa":"Leonardo da Vinci","fastest land":"Cheetah","world war ii end":"1945",
          "currency of japan":"yen","discovered gravity":"Isaac Newton","tallest mountain":"Mount Everest",
          "instrument has 88":"piano","boiling point":"100","best friend":"dog","smallest prime":"2",
          "mixing blue and yellow":"green","statue of liberty":"France","opposite of north":"south",
          "where was shakespeare born":"England","mars's position":"fourth","fahrenheit":"32",
          "humans breathe":"oxygen","brazil's largest":"Sao Paulo","what decade":"1940s"}
        for k,v in known.items():
            if k in l:return v
        import re
        nums=[int(x) for x in re.findall(r"\d+",l)]
        if "half" in l and nums:return str(nums[-1]//2)
        if "remain" in l and len(nums)>=2:return str(nums[-1]-nums[-2])
        if "shared" in l and len(nums)>=2:return str(nums[-2]//nums[-1])
        if "rows" in l and len(nums)>=2:return str(nums[-2]*nums[-1])
        if "each day" in l and len(nums)>=2:return str(nums[-2]*nums[-1])
        if "area" in l and len(nums)>=2:return str(nums[-2]*nums[-1])
        if "distance" in l and len(nums)>=2:return str(nums[-2]*nums[-1])
        if "discount" in l and len(nums)>=2:return str(nums[-2]-nums[-1])
        if "fly away" in l and len(nums)>=2:return str(nums[-2]-nums[-1])
        if "apples" in l and len(nums)>=2:return str(sum(nums[-2:]))
        return "I do not know"

class OpenAICompatibleClient:
    def __init__(self, base_url=None, api_key=None, model=None, temperature=.2, max_tokens=512, timeout=60, retries=2, thinking=None, stream=True, max_output_tokens=None):
        self.model=model or os.getenv("OPTHARNESS_TARGET_MODEL","glm-5.3-flash")
        self.base_url=(base_url or model_base_url(self.model)).strip().rstrip("/")
        self.api_key=api_key if api_key is not None else model_api_key(self.model)
        self.temperature=float(temperature); self.max_tokens=int(max_tokens); self.timeout=float(timeout); self.retries=int(retries)
        self.thinking=thinking
        self.max_output_tokens=int(max_output_tokens) if max_output_tokens is not None else None
        if self.max_output_tokens is not None and self.max_output_tokens<self.max_tokens:
            raise ValueError('max_output_tokens must be at least max_tokens')
        self.stream=stream
        self.local = self.model in {"local","local-heuristic","mock"}
        self.provider = "local-heuristic" if self.local else "openai-compatible"
        self._fallback=LocalHeuristicModel()
        self._fatal_error=None
    def complete(self,messages, model=None, **kwargs):
        if self.local:
            return self._complete(messages, model=model, **kwargs)
        from .concurrency import limiter
        budget = task_budget.get()
        try:
            with limiter.slot(deadline=budget.deadline if budget is not None else None):
                return self._complete(messages, model=model, **kwargs)
        except TimeoutError as exc:
            if budget is None:
                raise
            raise ModelError(str(exc), 'timeout') from exc

    def _complete(self,messages, model=None, **kwargs):
        budget = task_budget.get()
        before=kwargs.pop('_before_attempt',None); after=kwargs.pop('_after_attempt',None)
        structured=kwargs.pop('_return_message',False)
        payload={"model":model or self.model,"messages":messages,"temperature":kwargs.get("temperature",self.temperature),"max_tokens":kwargs.get("max_tokens",self.max_tokens)}
        if structured:
            for key in ('tools','tool_choice','stop'):
                if key in kwargs: payload[key]=kwargs[key]
        if self.thinking is not None: payload['thinking']={'type':self.thinking}
        if self.local:
            if before: before(payload)
            text,u=self._fallback.complete(messages, _structured=structured, **kwargs)
            if after: after(u,self.model)
            return ({'role':'assistant','content':text} if structured else text),u
        if self.stream and not structured:
            payload.update(stream=True,stream_options={'include_usage':True})
        if not self.api_key: raise ModelError(f'{self.model} requires {credential_env(self.model)} in the environment or project .env file','auth')
        if not self.base_url:
            env_hint = base_url_env(self.model)
            hint = f'{env_hint} or OPTHARNESS_BASE_URL' if env_hint != 'OPTHARNESS_BASE_URL' else 'OPTHARNESS_BASE_URL'
            raise ModelError(f'{self.model} requires {hint} (or base_url) to be configured','config')
        if self._fatal_error: raise self._fatal_error
        headers={"Content-Type":"application/json","Authorization":f"Bearer {self.api_key}","X-API-Key":self.api_key,"User-Agent":"OptHarness/0.3"}; usage=Usage()
        last=None; transient_retries=0
        ceiling=self.max_output_tokens or int(payload['max_tokens'])
        if int(payload['max_tokens'])>ceiling:
            raise ValueError('requested max_tokens exceeds the frozen output ceiling')
        for attempt in range(self.retries+1+output_expansion_steps(payload['max_tokens'],ceiling)):
            if budget is not None and budget.remaining() <= 0:
                raise ModelError('Task deadline reached before a model request', 'timeout', usage=usage)
            if before:
                try: before(payload)
                except ModelError as exc:
                    exc.usage.add(usage)
                    raise
            started=time.perf_counter(); current=Usage(requests=1,retries=int(attempt>0),accounting_exact=False); retry=True; response_model=None; retry_after=0; expand=False
            request_deadline = started + self.timeout
            if budget is not None and budget.deadline is not None:
                request_deadline = min(request_deadline, budget.deadline)
            try:
                req=urllib.request.Request(self.base_url+"/chat/completions",data=json.dumps(payload).encode(),headers=headers,method="POST")
                timeout = request_deadline - time.perf_counter()
                if timeout <= 0:
                    raise TimeoutError('Task deadline reached before a model request')
                with urllib.request.urlopen(req,timeout=timeout) as resp:
                    def observe(u,m):
                        nonlocal response_model
                        response_model=m
                        current.input_tokens=int(u.get('prompt_tokens',0));current.output_tokens=int(u.get('completion_tokens',0))
                        current.accounting_exact=all(k in u for k in ('prompt_tokens','completion_tokens'))
                    if 'text/event-stream' in (resp.headers.get('Content-Type') or '').lower():
                        data=_read_stream_response(resp,request_deadline,observe)
                    else:
                        data=json.loads(_read_response(resp,request_deadline))
                if not isinstance(data,dict): raise ModelError('API response must be a JSON object','response')
                u=data.get('usage') or {}; response_model=data.get('model')
                if not isinstance(u,dict): raise ModelError('API usage must be an object','response')
                current.input_tokens=int(u.get('prompt_tokens',0)); current.output_tokens=int(u.get('completion_tokens',0))
                current.accounting_exact=all(k in u for k in ('prompt_tokens','completion_tokens'))
                choices=data.get('choices') or []
                if not isinstance(choices,list) or (choices and not isinstance(choices[0],dict)):
                    raise ModelError('API choices must be a list of objects','response')
                message=(choices[0].get('message') or {}) if choices else {}
                if not isinstance(message,dict): raise ModelError('API message must be an object','response')
                current.response_details.append(dict(
                    max_tokens=payload['max_tokens'],max_output_tokens=ceiling,
                    context_tokens=current.input_tokens + current.output_tokens,
                    finish_reason=choices[0].get('finish_reason') if choices else None,
                    content_chars=len(message.get('content') or '') if isinstance(message.get('content'),str) else 0,
                    reasoning_chars=data.get('reasoning_chars',len(message.get('reasoning_content') or '') if isinstance(message.get('reasoning_content'),str) else 0),
                    reasoning_tokens=(u.get('completion_tokens_details') or {}).get('reasoning_tokens') if isinstance(u.get('completion_tokens_details'),dict) else None))
                if choices and choices[0].get('finish_reason')=='length':
                    raise ModelError(f'API response exhausted max_tokens={payload["max_tokens"]}; truncated content cannot be scored as a complete answer. Frozen output ceiling={ceiling}.','output_limit')
                text=message.get('content')
                if structured and (message.get('tool_calls') or isinstance(text,str) and text.strip()):
                    return message,usage
                if not isinstance(text,str) or not text.strip():
                    finish=choices[0].get('finish_reason') if choices else None
                    category='output_limit' if finish=='length' else 'response'
                    raise ModelError(f'API returned no answer content (finish_reason={finish}; max_tokens={payload["max_tokens"]}). '+('Create a separate comparison with a larger shared max_tokens; completed predictions are retained.' if category=='output_limit' else ''),category)
                return text,usage
            except urllib.error.HTTPError as e:
                try:retry_after=min(max(float(e.headers.get('Retry-After',0)),0),30)
                except (ValueError,TypeError):retry_after=0
                # Some gateways return 400 for an upstream routing failure. Keep
                # its body and distinguish that from a genuinely invalid request.
                read_failure=None
                try:
                    body=_read_response(e,request_deadline,8192,truncate=True).decode('utf-8',errors='replace')
                except (OSError,TimeoutError) as read_error:
                    body=''; read_failure=read_error
                finally:
                    e.close()
                # Never persist a credential echoed by a provider.
                body=body.replace(self.api_key,'[REDACTED]') if self.api_key else body
                try: error_text=json.dumps(json.loads(body),ensure_ascii=False).lower()
                except (ValueError,TypeError): error_text=body.lower()
                # A gateway can route the same payload to different upstream
                # channels. These observed 400s are bounded provider failures,
                # not evidence that every later task has invalid parameters.
                unsupported_thinking=e.code in (400,422) and any(x in error_text for x in (
                    '不支持关闭思考', 'does not support disabling thinking',
                    'unsupported thinking', 'thinking is not supported'))
                transient=e.code==400 and not unsupported_thinking and any(x in error_text for x in (
                    'upstream','temporarily','overload','timeout','no available channel',
                    '无可用渠道','product is not activated'))
                category="capability" if unsupported_thinking else "auth" if e.code in (401,403) else "rate_limit" if e.code==429 else "provider" if transient else "server" if e.code>=500 else "request"
                if read_failure is not None:category='timeout' if isinstance(read_failure,TimeoutError) else 'network'
                last=ModelError(f'HTTP {e.code}: {body or read_failure or e.reason}',category,e.code)
                current.errors.append({"category":category,"status":e.code,"message":str(last),'response_body':body})
                retry=read_failure is not None or transient or e.code in (408,425,429,500,502,503,504,524)
                # Cache only authentication rejection. A request error can be
                # task-specific; poisoning this shared client loses good tasks.
                if category == 'auth':
                    self._fatal_error=ModelError(f'model request failed: HTTP {e.code}: {body or e.reason}',category,e.code)
            except (urllib.error.URLError,OSError,http.client.HTTPException) as e:
                reason=getattr(e,'reason',e)
                category='timeout' if isinstance(reason,TimeoutError) else 'network'
                err_msg=str(e).replace(self.api_key,'[REDACTED]') if self.api_key else str(e)
                last=e; current.errors.append({"category":category,"message":err_msg})
            except (ModelError,ValueError,KeyError,TypeError) as e:
                category=e.category if isinstance(e,ModelError) else 'response'
                last=e; current.errors.append({'category':category,'message':str(e)})
                expand=category=='output_limit' and int(payload['max_tokens'])<ceiling
                if category == 'output_limit' and budget is not None:
                    budget.output_limit_seen = True
                    expand = expand and budget.reserve_output_retry()
                retry=expand or category!='output_limit'
            finally:
                current.latency_ms=(time.perf_counter()-started)*1000
                usage.add(current)
                if after: after(current,response_model)
            if not retry: break
            if expand:
                # Retry the exact original messages. Never append, score or
                # feed a truncated answer back to the optimizer.
                payload['max_tokens']=min(int(payload['max_tokens'])*2,ceiling)
                continue
            if transient_retries>=self.retries:break
            transient_retries+=1
            if attempt<self.retries+output_expansion_steps(self.max_tokens,ceiling):
                # Spread retries from concurrent experiments. Retry-After is
                # advisory and bounded so a gateway cannot freeze a worker.
                delay=min(2**attempt,16)+random.uniform(0,.5)
                if isinstance(last,ModelError) and last.status==429:delay=max(delay,retry_after)
                if budget is not None:
                    delay = min(delay, budget.remaining())
                time.sleep(delay)
        message=str(last).replace(self.api_key,'[REDACTED]')
        raise ModelError(f"model request failed: {message}", usage.errors[-1].get("category","unknown"), getattr(last,"status",getattr(last,"code",None)),usage=usage)
    def check(self):
        if self.local:return {"ok":True,"provider":self.provider,"model":self.model,"message":"offline heuristic provider ready"}
        try:
            text,u=self.complete([{"role":"user","content":"Reply with OK."}],max_tokens=max(64,self.max_tokens))
            return {"ok":True,"provider":self.provider,"model":self.model,"response":text,"usage":u.to_dict()}
        except ModelError as e:return {"ok":False,"provider":self.provider,"model":self.model,"error":str(e),"category":e.category}
