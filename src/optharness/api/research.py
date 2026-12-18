"""Bounded, read-only research endpoints; no queue or experiment writes."""
import asyncio
import json
import re
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor

from fastapi import HTTPException, Request
from fastapi.responses import StreamingResponse

from optharness.research import ReadOnlyStorage, collect_evidence, experiment_evidence, explain, model_settings

_slots = threading.BoundedSemaphore(2)
_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="research-query")


def validate(body):
    if not isinstance(body, dict) or set(body) - {"question", "context", "history", "use_llm"}:
        raise HTTPException(422, "只接受 question/context/history/use_llm；模型密钥和服务地址由服务端配置。")
    question = body.get("question")
    if not isinstance(question, str) or not question.strip() or len(question) > 6000:
        raise HTTPException(422, "问题必须为 1–6000 字符。")
    context, history = body.get("context") or {}, body.get("history") or []
    if not isinstance(context, dict) or len(json.dumps(context)) > 6000:
        raise HTTPException(422, "查询上下文必须是有效且不超过 6000 字符的对象。")
    allowed = {"run_id","run_ids","benchmark","benchmarks","algorithm","algorithms","mode","modes","model","models","protocol_key"}
    context = {k:v for k,v in context.items() if k in allowed}
    for k, v in context.items():
        if k.endswith("s"):
            if not isinstance(v, list) or len(v) > 5 or any(not isinstance(s,str) or len(s)>160 for s in v):
                raise HTTPException(422, "上下文列表最多包含 5 个短文本标识。")
        elif v is not None and (not isinstance(v,str) or len(v)>160):
            raise HTTPException(422, "上下文筛选项必须为短文本。")
    if not isinstance(history, list) or len(history)>12:
        raise HTTPException(422, "最多提供 12 条历史消息。")
    if any(not isinstance(m,dict) or m.get("role") not in ("user","assistant") or not isinstance(m.get("content"),str) or len(m["content"])>12000 for m in history):
        raise HTTPException(422, "历史消息只支持 user/assistant 文本，单条最多 12000 字符。")
    if type(body.get("use_llm",True)) is not bool:
        raise HTTPException(422, "use_llm 必须为布尔值。")
    return question.strip(), context, history, body.get("use_llm",True)


def retrieve(path, question, context, history):
    try:
        with ReadOnlyStorage(path) as db:
            if re.search(r"创建|新建|启动|create|start.*experiment", question, re.I):
                from optharness.query import answer_query
                draft = answer_query(db,question,context)
                if draft.get("draft"):
                    return dict(draft,engine="data",model_status="draft",notice="仅生成可编辑草案；没有启动或修改实验。")
            return collect_evidence(db,question,context,history)
    except sqlite3.Error:
        raise HTTPException(503, "无法只读访问实验数据库。请检查 OPTHARNESS_DB_PATH 和数据库可用性。")


def event(name, data):
    return "event: " + name + "\ndata: " + json.dumps(data, ensure_ascii=False) + "\n\n"


def register_research_routes(app, db_path):
    @app.get("/api/research/status")
    def research_status():
        settings = model_settings()
        return dict(model=settings["model"], configured=bool(settings["api_key"]), read_only=True,
                    transport="stage-sse", note="流式发送检索阶段、真实数据与心跳；现有模型客户端校验完整答案后返回报告。")

    @app.get("/api/experiments/{run_id}/analysis")
    def analysis(run_id:str):
        try:
            with ReadOnlyStorage(db_path()) as db:
                result = experiment_evidence(db,run_id)
        except sqlite3.Error:
            raise HTTPException(503, "实验数据库暂不可读，请稍后重试。")
        if result is None:
            raise HTTPException(404,"找不到该实验。请检查完整实验 ID。")
        return result

    @app.post("/api/query")
    def research_query(body:dict):
        question,context,history,use_llm = validate(body)
        if not _slots.acquire(blocking=False):
            raise HTTPException(429,"已有两个分析请求正在进行，请稍后重试。")
        try:
            evidence = retrieve(db_path(),question,context,history)
            if "draft" in evidence:
                return evidence
            return explain(evidence,question,history,use_llm)
        finally:
            _slots.release()

    @app.post("/api/query/stream")
    async def research_stream(body:dict, request:Request):
        question,context,history,use_llm = validate(body)
        if not _slots.acquire(blocking=False):
            raise HTTPException(429,"已有两个分析请求正在进行，请稍后重试。")

        async def generate():
            future = None
            try:
                yield event("status", {"stage":"retrieving", "message":"正在只读检索实验、校验协议与计算指标…"})
                # The connection is created, used and closed in the same worker task.
                evidence = await asyncio.to_thread(retrieve,db_path(),question,context,history)
                if "draft" in evidence:
                    yield event("result",evidence)
                    return
                yield event("evidence", {"sources":evidence["sources"], "coverage":evidence.get("coverage"), "scope":evidence["scope"]})
                yield event("status", {"stage":"analyzing", "message":"证据已整理，正在生成分析；完整答案校验后展示…" if use_llm else "正在整理程序数据报告…"})
                future = _pool.submit(explain,evidence,question,history,use_llm)
                while not future.done():
                    if await request.is_disconnected():
                        return
                    yield event("heartbeat", {"stage":"analyzing"})
                    await asyncio.sleep(2)
                yield event("result",future.result())
            except HTTPException as exc:
                yield event("error", {"message":exc.detail})
            except Exception:
                yield event("error", {"message":"分析请求失败。请稍后重试；实验记录未修改。"})
            finally:
                if future is not None and not future.done():
                    # Disconnect stops delivery, not a paid HTTP request already in flight.
                    # Keep the slot reserved until its bounded request actually terminates.
                    future.add_done_callback(lambda _: _slots.release())
                else:
                    _slots.release()
        return StreamingResponse(generate(),media_type="text/event-stream",
                                 headers={"Cache-Control":"no-cache", "X-Accel-Buffering":"no"})
