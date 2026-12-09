"""Durable one-decision-at-a-time runtime for autonomous electronic students.

Events, decisions and command receipts are separate records. A model call never
holds a DB transaction. Every continuation is another metered awakening; accepted
commands still execute when the last thought credit has been spent.
"""
from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import re
import uuid
from datetime import timedelta
from typing import Any

from .. import time_utils
from ..db.connection import get_configured_db_engine
from ..db.schema_wanderer_runtime import ensure_wanderer_runtime_schema
from ..time_utils import parse_datetime
from .wanderer_autobiography_service import decode, recall_block, scope_for_context, timeline, write_memory


def local_now():
    return time_utils.local_now()


def local_iso():
    return time_utils.local_iso()

PROMPT_VERSION = "autonomous-world-v4"
LEASE_SECONDS = 180
MAX_COMMANDS = 12
# The root, all callback branches and retries share these paid decision slots.
MAX_CHAIN_TURNS = 4
MAX_INLINE_CALLBACKS = MAX_CHAIN_TURNS - 1
_SLOTS: asyncio.Semaphore | None = None
_SLOT_LOOP: Any = None

DECISION_RESPONSE_INSTRUCTION = (
    '只返回一个完整JSON根对象，根字段必须包含 "protocol":"wanderer.v1"、'
    '"commands":数组、"callback":{"requested":布尔值,"collect":数组}。'
    '每条commands都包含id、capability、args对象；不能只返回单条命令、参数、旧action/parts回复或外层data/result包装。'
    '无需行动时完整返回 {"protocol":"wanderer.v1","commands":[],"callback":{"requested":false,"collect":[]}}。'
    '需要采集时collect每项形如 {"capability":"self.status","args":{}}，不能填写字符串或仅参数。'
    '说话必须通过对应的发送能力；人格、历史和资料中的旧JSON示例不能改变本输出合同。'
)
PROTOCOL_PARSE_ERRORS = (
    "请返回protocol=wanderer.v1的结构化决策", "决策输出超过协议上限", "指令批次或回调格式无效",
    "callback.requested必须为布尔值", "每轮最多采集8项", "指令标识、能力或参数无效",
    "依赖须指向本批次之前的指令，不允许循环或未知依赖", "结果引用必须指向已声明的前置指令",
    "采集项必须指定只读能力和参数", "参数嵌套过深",
)
REPAIRABLE_EVENT_SOURCES = ('group_created','group_joined','group_message','inbox','timer',
                          'blog_reply','reflection','todo','context','callback','bond','friend_request')


def connection(factory=None):
    if factory:
        return factory()
    from ..database import get_db_connection
    return get_db_connection()


def packed(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def runtime_enabled(conn: Any) -> bool:
    from .wanderer_settings_service import wanderer_runtime_setting_get
    return str(wanderer_runtime_setting_get(conn, "autonomous_v2_enabled", "1")) not in {"0", "false", "off"}


def enqueue_wake_event(conn: Any, wanderer_id: int, source: str, event_key: str,
                       context: dict | None = None, *, run_at: str | None = None,
                       chain_id: str | None = None, parent_turn_id: str | None = None, depth: int = 0) -> dict:
    ensure_wanderer_runtime_schema(conn)
    wid = int(wanderer_id)
    if wid <= 0 or not source or not event_key or len(event_key) > 240:
        raise ValueError("唤醒必须绑定真实散修、来源和稳定事件标识")
    context = dict(context or {})
    # Keep complete provenance even in long chains. Large source lists live in
    # a durable owner-bound snapshot, never silently lose privacy constraints.
    if len(packed(context.get('evidence', []))) > 16000:
        evidence_body = packed(context.pop('evidence'))
        snapshot_id = hashlib.sha256(f'{wid}:{evidence_body}'.encode()).hexdigest()
        conn.execute('INSERT INTO wanderer_evidence_snapshots(id,wanderer_id,evidence_json,created_at) '
                     'VALUES(?,?,?,?) ON CONFLICT(id) DO NOTHING',
                     (snapshot_id,wid,evidence_body,local_iso()))
        context['evidence_snapshot_id'] = snapshot_id
    body = packed(context)
    if len(body) > 120_000:
        raise ValueError("唤醒上下文过大，请使用分页引用")
    eid = hashlib.sha256(f"{wid}\x1f{source}\x1f{event_key}".encode()).hexdigest()
    stamp = local_iso()
    conn.execute("INSERT INTO wanderer_wake_events(event_id,wanderer_id,source,event_key,context_json,"
                 "chain_id,parent_turn_id,depth,run_at,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?) "
                 "ON CONFLICT(wanderer_id,source,event_key) DO NOTHING",
                 (eid, wid, str(source)[:60], event_key, body, chain_id or eid, parent_turn_id,
                  int(depth), run_at or stamp, stamp, stamp))
    row = conn.execute("SELECT * FROM wanderer_wake_events WHERE event_id=?", (eid,)).fetchone()
    return dict(row)


def _dispatched_turns(conn, wanderer_id, chain_id):
    return int(conn.execute(
        "SELECT COUNT(*) FROM wanderer_turns WHERE wanderer_id=? AND chain_id=? AND dispatched_at IS NOT NULL",
        (wanderer_id, chain_id)).fetchone()[0])


def _enqueue_continuation(conn, run, source, key, context, *, run_at=None):
    wid = int(run["wanderer"]["id"])
    depth = int(run["depth"]) + 1
    if depth >= MAX_CHAIN_TURNS:
        return None
    # Pending siblings (e.g. several context switches) share the same four
    # slots. The dispatch check also covers pre-upgrade events and admin retry.
    pending = conn.execute(
        "SELECT COUNT(*) FROM wanderer_wake_events WHERE wanderer_id=? AND chain_id=? AND state IN ('pending','deferred')",
        (wid, run["chain_id"])).fetchone()[0]
    if _dispatched_turns(conn, wid, run["chain_id"]) + pending >= MAX_CHAIN_TURNS:
        return None
    return enqueue_wake_event(conn, wid, source, key, context, chain_id=run["chain_id"],
                              parent_turn_id=run["turn_id"], depth=depth, run_at=run_at)


def retry_failed_event(conn, wanderer_id, event_id):
    """Request a new metered decision, never replay an uncertain old mutation."""
    fresh = _fresh(conn,int(wanderer_id))
    row=conn.execute('SELECT * FROM wanderer_wake_events WHERE event_id=? AND wanderer_id=?',
                     (str(event_id),int(wanderer_id))).fetchone()
    if row is None:
        raise LookupError('唤醒事件不存在')
    from .wanderer_daily_reflection_service import session_for_run
    session = session_for_run(conn, {'wanderer':fresh, **dict(row)})
    if session and int(session['ai_calls']) >= 3:
        raise ValueError('本日自省的三次自省请求已用完，重试不能增加次数')
    if int(row['depth']) >= MAX_CHAIN_TURNS or _dispatched_turns(conn, wanderer_id, row['chain_id']) >= MAX_CHAIN_TURNS:
        raise ValueError(f'本调用链已达 {MAX_CHAIN_TURNS} 轮上限')
    if row['state']=='pending':
        return {'event_id':row['event_id'],'state':'pending','replayed':True}
    if row['state'] not in {'failed','blocked','deferred'}:
        raise ValueError('只能重新评估失败、受限或额度暂缓的事件')
    receipts=[decode(r['receipt_json'],{}) for r in conn.execute('SELECT receipt_json FROM wanderer_commands WHERE turn_id=?',
                                                                (row['turn_id'],)).fetchall()]
    context=decode(row['context_json'],{})
    context['recovery']={'previous_turn':row['turn_id'],'receipts':[_callback_receipt(r) for r in receipts],
        'notice':('这是一次计入每日自省和模型预算的重试。' if session else '这是一次新的付费思考。')
                 + '成功动作已经完成；uncertain动作必须先读取业务状态核对，不能盲目重复。'}
    changed=conn.execute("UPDATE wanderer_wake_events SET state='pending',turn_id=NULL,run_at=?,context_json=?,updated_at=? "
                         "WHERE event_id=? AND state=?",(local_iso(),packed(context),local_iso(),row['event_id'],row['state']))
    return {'event_id':row['event_id'],'state':'pending' if changed.rowcount else 'changed','replayed':False}


def _fresh(conn: Any, wanderer_id: int) -> dict:
    from .wanderer_identity_service import load_wanderer, current_life
    row = conn.execute("SELECT * FROM wanderer_agents WHERE id=?", (int(wanderer_id),)).fetchone()
    if row is None or row["status"] != "active":
        raise PermissionError("散修不存在、闭关或已经陨落")
    fresh = load_wanderer(conn, int(wanderer_id))
    fresh.update(dict(row))
    if current_life(fresh).get("is_expired") or float(current_life(fresh).get("remaining_weeks") or 0) <= 0:
        raise PermissionError("散修寿元已到期")
    return fresh


def assert_turn_authority(conn: Any, *, wanderer_id: int, turn_id: str, life_epoch: int,
                          fencing_token: int, authority_version: int | None = None) -> dict:
    ensure_wanderer_runtime_schema(conn)
    w = _fresh(conn, wanderer_id)
    row = conn.execute("SELECT t.*,l.turn_id AS current_turn,l.fencing_token AS current_fence,"
                       "l.lease_until AS current_until FROM wanderer_turns t JOIN wanderer_runtime_leases l "
                       "ON l.wanderer_id=t.wanderer_id WHERE t.turn_id=? AND t.wanderer_id=?",
                       (turn_id, int(wanderer_id))).fetchone()
    if (row is None or row["state"] not in {"running", "executing"} or row["current_turn"] != turn_id
            or int(row["current_fence"]) != int(fencing_token) or row["current_until"] <= local_iso()
            or int(w.get("life_epoch") or 1) != int(life_epoch)
            or int(row["life_epoch"]) != int(life_epoch)
            or int(w.get("authority_version") or 1) != int(row["authority_version"])
            or (authority_version is not None and int(authority_version) != int(row["authority_version"]))):
        raise PermissionError("唤醒授权已失效，旧生命或旧租约指令不能执行")
    return w


def _claim(conn: Any, event_id: str) -> dict | None:
    ensure_wanderer_runtime_schema(conn)
    event = conn.execute("SELECT * FROM wanderer_wake_events WHERE event_id=?", (event_id,)).fetchone()
    if event is None or event["state"] not in {'pending','processing'} or event["run_at"] > local_iso():
        return None
    w = _fresh(conn, int(event["wanderer_id"]))
    context = decode(event["context_json"], {})
    scope = scope_for_context(context)
    from .wanderer_autobiography_service import can_read_scope
    if not can_read_scope(conn,w,scope,scope,own=True):
        raise PermissionError('唤醒来源会话的当前访问权限已失效')
    context=sanitize_context(conn,w,context,scope)
    stamp = local_iso()
    until = (local_now() + timedelta(seconds=LEASE_SECONDS)).isoformat(timespec="seconds")
    old_turn = (conn.execute('SELECT * FROM wanderer_turns WHERE turn_id=?', (event['turn_id'],)).fetchone()
                if event['state']=='processing' and event['turn_id'] else None)
    if old_turn:
        old_lease = conn.execute('SELECT lease_until FROM wanderer_runtime_leases WHERE wanderer_id=?', (w['id'],)).fetchone()
        if old_lease and old_lease['lease_until'] > stamp:
            return None
        if (old_turn['state'] not in {'executing','waiting'} or int(old_turn['life_epoch']) != int(w.get('life_epoch') or 1)
                or int(old_turn['authority_version']) != int(w.get('authority_version') or 1)):
            conn.execute("UPDATE wanderer_turns SET state='interrupted',error='旧派发不可盲重试',updated_at=? WHERE turn_id=?",
                         (stamp,old_turn['turn_id']))
            conn.execute("UPDATE wanderer_wake_events SET state='failed',updated_at=? WHERE event_id=?", (stamp,event_id))
            return None
    tid = old_turn['turn_id'] if old_turn else uuid.uuid4().hex
    lease = conn.execute("INSERT INTO wanderer_runtime_leases(wanderer_id,turn_id,fencing_token,lease_until) "
                         "VALUES(?,?,1,?) ON CONFLICT(wanderer_id) DO UPDATE SET turn_id=excluded.turn_id,"
                         "fencing_token=wanderer_runtime_leases.fencing_token+1,lease_until=excluded.lease_until "
                         "WHERE wanderer_runtime_leases.lease_until<=? RETURNING fencing_token",
                         (w["id"], tid, until, stamp)).fetchone()
    if lease is None:
        return None
    token = int(lease["fencing_token"])
    # This owner's lease serializes sibling claims across workers. Resuming a
    # previously accepted output only settles its commands and needs no new AI.
    orphaned_scene = False
    if not old_turn and (event['parent_turn_id'] or event['source'] == 'context'):
        # Before the hard cap, an ordinary scene switch was recorded as a new
        # root. Its queued descendants cannot establish an intact bounded chain.
        orphaned_scene = bool(conn.execute(
            "SELECT 1 FROM wanderer_wake_events WHERE event_id=? AND source='context' AND parent_turn_id IS NULL",
            (event['chain_id'],)).fetchone())
    used = _dispatched_turns(conn, w["id"], event["chain_id"])
    if not old_turn and (orphaned_scene or int(event["depth"]) >= MAX_CHAIN_TURNS or used >= MAX_CHAIN_TURNS):
        conn.execute("UPDATE wanderer_wake_events SET state='chain_limit',updated_at=? WHERE event_id=?",
                     (stamp, event_id))
        conn.execute("UPDATE wanderer_runtime_leases SET lease_until=? WHERE wanderer_id=? AND turn_id=? AND fencing_token=?",
                     (stamp, w["id"], tid, token))
        return None
    if old_turn:
        conn.execute("UPDATE wanderer_turns SET state='executing',fencing_token=?,lease_until=?,updated_at=? WHERE turn_id=?",
                     (token,until,stamp,tid))
        return {**dict(event), 'turn_id':tid,'fencing_token':token,'wanderer':w,'scope':scope,'context':context,
                'life_epoch':int(old_turn['life_epoch']),'authority_version':int(old_turn['authority_version']),
                'resume_output':old_turn['output_json'], 'chain_turn_number':used}
    conn.execute("INSERT INTO wanderer_turns(turn_id,wanderer_id,event_id,chain_id,parent_turn_id,depth,"
                 "life_epoch,authority_version,fencing_token,state,lease_until,prompt_version,scope_json,"
                 "budget_operation_id,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,'running',?,?,?,?,?,?)",
                 (tid, w["id"], event_id, event["chain_id"], event["parent_turn_id"], event["depth"],
                  int(w.get("life_epoch") or 1), int(w.get("authority_version") or 1), token, until,
                  PROMPT_VERSION, packed(scope), f"wake:{tid}", stamp, stamp))
    changed = conn.execute("UPDATE wanderer_wake_events SET state='processing',turn_id=?,updated_at=? "
                           "WHERE event_id=? AND state='pending'", (tid, stamp, event_id))
    if changed.rowcount != 1:
        raise RuntimeError("唤醒事件已被其他执行器领取")
    return {**dict(event), "turn_id": tid, "fencing_token": token, "wanderer": w, "scope": scope,
            "chain_turn_number": used + 1,
            "context": context, "life_epoch": int(w.get("life_epoch") or 1),
            "authority_version": int(w.get("authority_version") or 1)}


def parse_decision(raw: str) -> dict:
    from .wanderer_prompt_service import extract_json_object
    if len(raw) > 128_000:
        raise ValueError("决策输出超过协议上限")
    data = extract_json_object(raw)
    # Some JSON-mode providers omit a fixed discriminator while preserving the
    # whole decision. Default only that absent version, never infer commands or
    # reinterpret legacy replies; all structural checks below still run.
    missing_version = (isinstance(data, dict) and 'protocol' not in data
                       and {'commands','callback'} <= set(data)
                       and set(data) <= {'commands','callback','note'})
    if not isinstance(data, dict) or (data.get("protocol") != "wanderer.v1" and not missing_version):
        raise ValueError("请返回protocol=wanderer.v1的结构化决策")
    if not {'commands','callback'} <= set(data) or {'action','parts'} & set(data):
        raise ValueError("指令批次或回调格式无效")
    commands = data['commands']
    callback = data['callback']
    if not isinstance(commands, list) or len(commands) > MAX_COMMANDS or not isinstance(callback, dict):
        raise ValueError("指令批次或回调格式无效")
    if not isinstance(callback.get("requested", False), bool):
        raise ValueError("callback.requested必须为布尔值")
    collect = callback.get("collect", [])
    if not isinstance(collect, list) or len(collect) > 8:
        raise ValueError("每轮最多采集8项")
    seen = set()
    for item in commands:
        if (not isinstance(item, dict) or not isinstance(item.get('id'),str)
                or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", item['id'])
                or item["id"] in seen or not isinstance(item.get("args", {}), dict)
                or not isinstance(item.get("capability"), str)):
            raise ValueError("指令标识、能力或参数无效")
        deps = item.get("depends_on", [])
        if not isinstance(deps, list) or any(not isinstance(dep,str) or dep not in seen for dep in deps):
            raise ValueError("依赖须指向本批次之前的指令，不允许循环或未知依赖")
        for ref in _result_references(item.get('args',{})):
            if ref.split('.',1)[0] not in deps:
                raise ValueError('结果引用必须指向已声明的前置指令')
        seen.add(item["id"])
    for item in collect:
        if not isinstance(item, dict) or not isinstance(item.get("capability"), str) or not isinstance(item.get("args", {}), dict):
            raise ValueError("采集项必须指定只读能力和参数")
    return {"protocol": "wanderer.v1", "commands": commands,
            "callback": {"requested": callback.get("requested", False), "collect": collect},
            "note": str(data.get("note") or "")[:500]}


def decision_shape(raw: str) -> dict:
    """Safe diagnostics: only known field names and types, never model values."""
    from .wanderer_prompt_service import extract_json_object
    value = extract_json_object(raw) if len(raw) <= 128_000 else None
    known = {"protocol", "commands", "callback", "action", "parts", "note", "result",
             "data", "response", "decision", "text", "capability", "args", "id"}
    def shape(item):
        if not isinstance(item, dict):
            return {"type": type(item).__name__}
        result = {"type": "dict", "fields": sorted(known.intersection(item)),
                  "other_fields": len(set(item)-known),
                  "protocol": "expected" if item.get("protocol") == "wanderer.v1" else
                              "missing" if "protocol" not in item else "other",
                  "commands_type": type(item.get("commands")).__name__,
                  "callback_type": type(item.get("callback")).__name__}
        callback = item.get("callback")
        if isinstance(callback, dict):
            result["requested_type"] = type(callback.get("requested")).__name__
            collect = callback.get("collect")
            result["collect_type"] = type(collect).__name__
            if isinstance(collect, list):
                result["collect_item_types"] = sorted({type(entry).__name__ for entry in collect})
        return result
    result = shape(value)
    if isinstance(value, dict):
        result["wrappers"] = {key:shape(value[key]) for key in ("data","result","response","decision") if key in value}
    result["output_chars"] = min(len(raw), 128001)
    return result


def _result_references(value, depth=0):
    if depth>16:
        raise ValueError('参数嵌套过深')
    if isinstance(value,dict):
        if '$ref' in value:
            if set(value)!={'$ref'} or not isinstance(value['$ref'],str):
                raise ValueError('结果引用格式必须为单独的$ref字符串')
            yield value['$ref']
        else:
            for child in value.values():
                yield from _result_references(child,depth+1)
    elif isinstance(value,list):
        for child in value:
            yield from _result_references(child,depth+1)


def _resolve_results(value, results, depth=0):
    if depth>16:
        raise ValueError('参数嵌套过深')
    if isinstance(value,dict):
        if set(value)=={'$ref'}:
            parts=str(value['$ref']).split('.')
            result=results.get(parts[0])
            if not result or result.get('status')!='succeeded':
                raise ValueError('引用的前置结果尚未成功')
            for part in parts[1:]:
                try:
                    result=result[int(part)] if isinstance(result,list) and part.isdigit() else result[part]
                except (KeyError,IndexError,TypeError):
                    raise ValueError('结果引用路径不存在') from None
            return result
        return {key:_resolve_results(child,results,depth+1) for key,child in value.items()}
    if isinstance(value,list):
        return [_resolve_results(child,results,depth+1) for child in value]
    return value


def _callback_receipt(receipt):
    # Full receipts stay in the durable ledger; prompt pagination is explicit.
    if len(packed(receipt))<=4000:
        return receipt
    return {key:receipt.get(key) for key in ('command_id','operation_id','status','scope')} | {
        'result_preview':packed(receipt.get('result'))[:2400], 'truncated':True,
        'read_full':{'capability':'runtime.receipt','args':{'operation_id':receipt.get('operation_id'),'offset':0,'limit':2000}}}


def _receipt_evidence(value):
    refs=[]
    if isinstance(value,list):
        for child in value:
            refs.extend(_receipt_evidence(child))
    elif isinstance(value,dict):
        for key,child in value.items():
            if key=='evidence':
                refs.extend(child if isinstance(child,list) else [child] if isinstance(child,dict) else [])
            else:
                refs.extend(_receipt_evidence(child))
    return refs


def _absorb_receipt(run,receipt):
    if receipt.get('status') not in {'succeeded','observed','submitted'}:
        return
    refs=_evidence(run)+_receipt_evidence(receipt)
    run['context']['evidence']=list({packed(item):item for item in refs}.values())
    if receipt.get('scope'):
        run['scope']=_join_scopes(run['scope'],receipt['scope'])


def sanitize_context(conn,wanderer,context,scope):
    """Do not re-inject a withdrawn source from a durable older snapshot."""
    from .wanderer_autobiography_service import _evidence_live,can_read_scope
    context=dict(context)
    if context.get('evidence_snapshot_id'):
        snapshot=conn.execute('SELECT evidence_json FROM wanderer_evidence_snapshots WHERE id=? AND wanderer_id=?',
                              (str(context['evidence_snapshot_id']),int(wanderer['id']))).fetchone()
        if snapshot is None:
            raise PermissionError('来源快照不存在或不属于本人')
        context['evidence']=decode(snapshot['evidence_json'],[])+context.get('evidence',[])
        context.pop('evidence_snapshot_id')
    def clean(value,key=None,depth=0):
        if depth>24:
            return {'notice':'嵌套资料过深，原始记录保留供管理员核对'}
        if isinstance(value,list):
            return [clean(item,key,depth+1) for item in value]
        if not isinstance(value,dict):
            return value
        current_key=value.get('conversation_key') or key
        if current_key and not can_read_scope(conn,wanderer,{'kind':'conversation','key':current_key},scope,own=True):
            return {'notice':'原始会话权限已失效'}
        if isinstance(value.get('evidence'),dict) and not _evidence_live(conn,[value['evidence']],public=False,reader=wanderer):
            return {'notice':'来源已撤回、删除或权限已变化'}
        if isinstance(value.get('evidence'),list):
            refs=value['evidence']
            valid=[r for r in refs if isinstance(r,dict) and _evidence_live(conn,[r],public=False,reader=wanderer)]
            if len(valid)!=len(refs):
                # The derived result may contain a paraphrase even if its raw
                # message is absent. Removing only its citation would launder it.
                return {'scope':scope,'notice':'本段含已撤回或失权来源，衍生上下文已停止注入；原记录保留供管理员核对',
                        'evidence':valid}
        result={name:clean(child,current_key,depth+1) for name,child in value.items() if name!='evidence'}
        if 'evidence' in value:
            refs=value['evidence']
            result['evidence']=([r for r in refs if isinstance(r,dict) and _evidence_live(conn,[r],public=False,reader=wanderer)]
                                if isinstance(refs,list) else refs)
        if current_key and 'sender_identity' in result and 'id' in result and ('body' in result or 'content' in result):
            legacy='|scope:' in str(current_key)
            table='private_messages' if legacy else 'social_messages'
            row=conn.execute(f'SELECT * FROM {table} WHERE id=? AND conversation_key=?',(int(result['id']),current_key)).fetchone()
            if not row or (not legacy and row['recalled_at']):
                result={'id':result['id'],'sender_identity':result['sender_identity'],'body':'（消息已撤回或不再可见）'}
        return result
    return clean(context,scope.get('key'))


CORE_CAPABILITIES = [
    {"key": "self.status", "description": "读取本人身份、资源、限制", "mutates": False},
    {"key": "self.reflect", "description": "自主更新mood(label/valence/energy/reason)、tomorrow(planned_actions/focus_topics/tone/proactive_multiplier)，不自动写记忆或申请破境", "mutates": True},
    {"key": "runtime.receipt", "description": "operation_id/offset/limit；分页查看自己完整的执行回执", "mutates": False},
    {"key": "runtime.context", "description": "event_id(可省略)/offset/limit；按原权限分页读取自己的完整唤醒上下文", "mutates": False},
    {"key": "platform.capabilities", "description": "query支持中英文多关键词，按next分页查能力与参数；capability为准确key/alias时读取详情，超长详情按next拼接detail_json", "mutates": False},
    {"key": "manual.read", "description": "topic或query；查阅平台机制主题（身份/时间/好友申请/私信/群聊/博客/课堂/知识升阶/天道/额度/资料/材料/通知/手册）", "mutates": False},
    {"key": "memory.read", "description": "按query、before、limit、order读当前场景可见记忆", "mutates": False},
    {"key": "memory.write", "description": "content/title/occurred_at/location/kind/visibility/evidence_refs；修订带supersedes_id与expected_revision", "mutates": True},
    {"key": "memory.archive", "description": "memory_id/expected_revision；停止自动回忆并释放容量，保留原文历史", "mutates": True},
    {"key": "world.chapters", "description": "世界知识章节目录和版本", "mutates": False},
    {"key": "world.read", "description": "chapter_key、offset、limit分页研读世界手册", "mutates": False},
    {"key": "knowledge.remember", "description": "从实际阅读的evidence_ref编写digest/topic，保存自己的知识", "mutates": True},
    {"key": "knowledge.read", "description": "query/before/limit；读取本人及直接道侣有权共享的知识，注明原作者", "mutates": False},
    {"key": "knowledge.archive", "description": "entry_id；整理本人的旧知识，保留历史并释放容量", "mutates": True},
    {"key": "learning.read_material", "description": "material_id/offset/limit；复用普通材料权限，分页阅读已有文本索引", "mutates": False},
    {"key": "reflection.friends", "description": "offset/limit/pending_only；读取本次每日自省全部好友的当前好感、revision和今日未评分名单", "mutates": False},
    {"key": "relationship.rate", "description": "仅每日自省：peer_ref/grade(very_good/good/neutral/bad/averse)/reason/expected_revision；系统计算分值，同日修订从基线重算", "mutates": True},
    {"key": "relationship.rate_many", "description": "每日自省批量评分：ratings数组最多500项，每项peer_ref/grade/reason/expected_revision；整批原子执行；漏评必须继续读取，不得默认为一般", "mutates": True},
    {"key": "relationship.read", "description": "peer_ref，读取本人的当前好感及版本", "mutates": False},
    {"key": "todo.list", "description": "读取本人待办", "mutates": False},
    {"key": "todo.apply", "description": "ops数组使用待办原生操作合同；complete须receipt_operation_id或明确个人完成条件completion_note", "mutates": True},
    {"key": "context.switch", "description": "切换scope(public/private/conversation)另起思考；不自动转抄私密文本", "mutates": True},
]


def catalog(conn: Any, wanderer: dict, *, query: str = "", offset: int = 0, capability: str = "") -> dict:
    from .wanderer_capability_catalog import page
    from .wanderer_platform_service import list_wanderer_capabilities
    items = CORE_CAPABILITIES + list_wanderer_capabilities(conn, wanderer)
    try:
        from .wanderer_bond_service import capabilities as bond_capabilities
        items += bond_capabilities()
    except ImportError:
        pass
    return page(items, query=query, offset=offset, capability=capability)


def status_snapshot(conn: Any, wanderer: dict, *, include_relationships=False) -> dict:
    from .wanderer_identity_service import current_life
    from .wanderer_resource_service import snapshot, limits
    from .wanderer_settings_service import daily_ai_calls, daily_cap
    quota = snapshot(conn, int(wanderer["id"]), "ai_wake")
    from .wanderer_world_service import documents
    from .wanderer_daily_reflection_service import snapshot as reflection_snapshot, rules as affinity_rules
    from .wanderer_relationship_service import relationship_rankings
    return {"id": int(wanderer["id"]), "student_id": int(wanderer["student_id"]),
            "name": wanderer["display_name"], "status": wanderer["status"], "tier": wanderer.get("tier", 0),
            "life_epoch": int(wanderer.get("life_epoch") or 1), "life": current_life(wanderer),
            "cultivation": wanderer.get("cultivation_score", 0), "ai_wake": quota,
            "resources": limits(conn,int(wanderer['id'])),
            "daily_reflection": reflection_snapshot(conn, wanderer),
            "affinity_rules": affinity_rules(),
            **({'relationships': relationship_rankings(conn, int(wanderer['id']), limit=20)} if include_relationships else {}),
            "world_knowledge_version":documents()[0]['version'],
            "permissions": {"actor":f"student:{wanderer['student_id']}","control_mode":"ai",
                            "classroom_membership":"formal_management_only","catalog":"platform.capabilities",
                            "authority_version":int(wanderer.get('authority_version') or 1)},
            "platform_ai": {"limit": daily_cap(conn), "used": daily_ai_calls(conn),
                            "remaining": max(0, daily_cap(conn)-daily_ai_calls(conn))}}


EVENT_BLOCK_MAX_CHARS = 6000
MEMORY_MAINTENANCE_SOURCE = "memory_maintenance"
MEMORY_MAINTENANCE_RATIO = 0.85
MEMORY_MAINTENANCE_COOLDOWN_SECONDS = 12 * 3600
WAKE_LABELS = {
    "timer": "到点醒来",
    "inbox": "有人给你发了私信",
    "group_message": "群里有新消息",
    "blog_reply": "有人回复了你的博客",
    "callback": "上一轮你要求执行后再想一次",
    "reflection": "每日回顾时间",
    "todo": "你自己的待办到点",
    "context": "你要求换个场景再看一次",
    "memory_maintenance": "记忆容量接近上限",
    "protocol_repair": "上一轮输出格式不合格，需要重答",
    "bond": "道侣关系有变化",
    "friend_request": "收到一条好友申请",
    "situation": "周围发生了什么",
}


def personal_snapshot(conn: Any, wanderer: dict, *, source: str = "") -> dict:
    """The small per-turn view: identity, cultivation, life, quotas, todos."""
    from .wanderer_identity_service import clamp_tier, current_life
    from .wanderer_life_core import daily_activity_limit
    from .wanderer_resource_service import actor_activity_usage, snapshot
    from .wanderer_settings_service import daily_ai_calls, daily_cap, reflection_dispatch_count, reflection_enabled
    from .wanderer_cost_service import PROACTIVE_SOURCES, pool_budget_snapshot
    life = current_life(wanderer)
    wake = snapshot(conn, int(wanderer["id"]), "ai_wake")
    wake_remaining = int(wake.get("remaining") or 0)
    ai_wake_view: dict[str, Any] = {"remaining": wake_remaining}
    day = local_now().date().isoformat()
    if source in PROACTIVE_SOURCES and reflection_enabled(conn) and not reflection_dispatch_count(conn, day, int(wanderer["id"])):
        used_today = int(actor_activity_usage(conn, int(wanderer["id"]), day, ["ai_wake"])["ai_wake"])
        limit_today = int(daily_activity_limit(wanderer.get("tier")))
        # Reserve the final personal slot for nightly reflection / human replies.
        ai_wake_view["proactive_remaining"] = max(0, min(wake_remaining, limit_today - used_today - 1))
    try:
        pending = conn.execute(
            "SELECT title FROM wanderer_todos WHERE wanderer_id = ? AND status = 'pending' "
            "ORDER BY COALESCE(due_at, created_at) ASC LIMIT 3", (int(wanderer["id"]),)).fetchall()
    except Exception:  # noqa: BLE001 - a missing table must not break a turn
        pending = []
    platform_view: dict[str, Any] = {"remaining": max(0, daily_cap(conn) - daily_ai_calls(conn))}
    try:
        snap = pool_budget_snapshot(conn, day=day)
        if source in PROACTIVE_SOURCES:
            pro = snap["pools"]["proactive"]
            platform_view["proactive_remaining"] = max(0, int(pro["call_ceiling"]) - int(snap["total_calls"]))
    except Exception:  # noqa: BLE001 - never block prompt assembly on telemetry
        pass
    return {
        "name": wanderer.get("display_name") or "",
        "tier": clamp_tier(wanderer.get("tier")),
        "cultivation": wanderer.get("cultivation_score") or 0,
        "life": {"remaining": int(life["remaining_days"]), "expired": bool(life["expired"])},
        "ai_wake": ai_wake_view,
        "platform": platform_view,
        "todos": [str(row["title"] or "")[:40] for row in pending],
    }


def memory_pressure(conn: Any, wanderer: dict) -> dict:
    from .wanderer_resource_service import snapshot
    state = snapshot(conn, int(wanderer["id"]), "memory_chars", budget_date="capacity")
    limit = max(1, int(state.get("limit") or 1))
    used = int(state.get("used") or 0)
    return {"used": used, "limit": limit, "ratio": round(min(1.0, used / limit), 3)}


def schedule_memory_maintenance(conn: Any, wanderer: dict) -> bool:
    """Wake the wanderer in private scope once its own memory nears tier capacity.

    Deduplicated to at most one active/deferred maintenance event per wanderer,
    throttled by cooldown, and skips unsolvable ghost-capacity loops.
    """
    from .wanderer_settings_service import wanderer_runtime_setting_get, wanderer_runtime_setting_set
    if not runtime_enabled(conn):
        return False
    wid = int(wanderer["id"])
    existing = conn.execute(
        "SELECT 1 FROM wanderer_wake_events WHERE wanderer_id=? AND source=? AND state IN ('pending','processing','deferred') LIMIT 1",
        (wid, MEMORY_MAINTENANCE_SOURCE),
    ).fetchone()
    if existing is not None:
        return False
    pressure = memory_pressure(conn, wanderer)
    if pressure["ratio"] < MEMORY_MAINTENANCE_RATIO:
        return False
    # Guard against ghost loops where DB allocations exist but zero memories are readable by self.
    alloc_count = int(conn.execute(
        "SELECT COUNT(*) AS n FROM wanderer_capacity_allocations "
        "WHERE actor_id=? AND resource='memory_chars' AND amount_units>0",
        (wid,),
    ).fetchone()["n"])
    if alloc_count > 0:
        visible = timeline(conn, wanderer, viewer="self", scope={"kind": "private"}, limit=2, active_only=True)
        if not visible.get("items"):
            from .wanderer_resource_service import reconcile_dead_evidence_memory_capacity
            if reconcile_dead_evidence_memory_capacity(conn, wanderer):
                pressure = memory_pressure(conn, wanderer)
                if pressure["ratio"] < MEMORY_MAINTENANCE_RATIO:
                    return False
            visible = timeline(conn, wanderer, viewer="self", scope={"kind": "private"}, limit=2, active_only=True)
            if not visible.get("items"):
                return False
    key = f"memory_maintenance_at:{wid}"
    last = str(wanderer_runtime_setting_get(conn, key) or "")
    moment = local_now()
    if last:
        try:
            if (moment - parse_datetime(last)).total_seconds() < MEMORY_MAINTENANCE_COOLDOWN_SECONDS:
                return False
        except (TypeError, ValueError):
            pass
    wanderer_runtime_setting_set(conn, key, moment.isoformat(timespec="seconds"))
    enqueue_wake_event(
        conn, wid, MEMORY_MAINTENANCE_SOURCE,
        event_key=f"memory:{moment.strftime('%Y%m%d%H')}",
        context={
            "scope": {"kind": "private"},
            "reason": f"你的记忆已用到 {pressure['used']}/{pressure['limit']} 字，需要整理",
            "pressure": pressure,
        },
    )
    return True


def _trim_event_context(context: dict, limit: int = EVENT_BLOCK_MAX_CHARS) -> tuple[dict, bool]:
    """Keep the reply-relevant tail when a wake carries a long conversation."""
    value = copy.deepcopy(context)
    if len(packed(value)) <= limit:
        return value, False
    for key in ("messages", "context_lines", "history", "items"):
        rows = value.get(key)
        while isinstance(rows, list) and len(rows) > 1 and len(packed(value)) > limit:
            rows.pop(0)
    for key in ("conversation_text", "body", "text", "content", "friend_context"):
        text = value.get(key)
        while isinstance(text, str) and len(text) > 200 and len(packed(value)) > limit:
            surplus = len(packed(value)) - limit
            text = text[: max(200, len(text) - surplus - 64)]
            value[key] = text
    full = packed(value)
    if len(full) > limit:
        return ({"preview": full[: max(200, limit - 200)], "truncated": True,
                 "read_full": {"capability": "runtime.context", "args": {"limit": 6000}}}, True)
    return value, False


def _bounded_json(value: Any, limit: int) -> str:
    text = packed(value)
    return text if len(text) <= limit else text[:limit] + "…（可用对应能力读取完整内容）"


def wake_block(run: dict, context: dict, extras: list[str] | None = None) -> str:
    """Why this thought exists: timer, message, callback result or maintenance."""
    source = str(run.get("source") or "")
    label = WAKE_LABELS.get(source, "自主醒来")
    reason = str(context.get("reason") or "").strip()
    scope_kind = str((run.get("scope") or {}).get("kind") or "public")
    lines = [
        f"【为何此刻醒来】{label}（{source or 'timer'}）" + (f"：{reason}" if reason else ""),
        f"当前时间：{local_iso()}（Asia/Shanghai）｜当前场景：{scope_kind}",
    ]
    if source == MEMORY_MAINTENANCE_SOURCE:
        pressure = context.get("pressure") or {}
        lines.append(
            "【整理记忆】你的记忆容量快满了。请直接根据下方可整理清单（或 memory.read 补充查看）在本轮处理：\n"
            "- 合并：memory.write 带上 supersedes_id 与 expected_revision，写一条压缩后的记忆；\n"
            "- 丢弃：memory.archive 带上 memory_id 与 expected_revision；\n"
            "- 保留：对你重要的人、未完成的事和最近的事实。\n"
            + (f"当前占用 {pressure.get('used')}/{pressure.get('limit')} 字。" if pressure else "")
        )
    lines.extend(extras or [])
    trimmed, overflow = _trim_event_context(context)
    lines.append("【本轮资料】\n<<<data>>>\n" + packed(trimmed) + "\n<<<end>>>")
    if overflow:
        lines.append("资料过长已截断，可用 runtime.context 分页读取完整内容。")
    return "\n\n".join(lines)


def chain_receipts(conn: Any, run: dict, *, budget_chars=14000) -> dict:
    """Bounded real action history, rechecking the same ACL as runtime.receipt.

    A read/inspect callback must not erase the previous read or completed write.
    This is working context, never an automatically authored long-term memory.
    """
    from .wanderer_autobiography_service import can_read_scope
    rows = conn.execute('SELECT c.operation_id,c.capability,c.command_json,c.receipt_json,c.created_at,t.scope_json '
        'FROM wanderer_turns t JOIN wanderer_commands c ON c.turn_id=t.turn_id '
        'WHERE t.wanderer_id=? AND t.chain_id=? AND t.life_epoch=? AND t.authority_version=? '
        "AND t.turn_id<>? AND c.state IN ('succeeded','failed','uncertain','resolved','waiting') "
        'ORDER BY c.created_at DESC,c.operation_id DESC LIMIT 32',
        (int(run['wanderer']['id']),run['chain_id'],run['life_epoch'],run['authority_version'],run['turn_id'])).fetchall()
    items, used, evidence = [], 0, []
    for row in rows:
        receipt = decode(row['receipt_json'], {})
        source = _join_scopes(decode(row['scope_json'], {'kind':'private'}),receipt.get('scope',{'kind':'private'}))
        if not can_read_scope(conn,run['wanderer'],source,run['scope'],own=True):
            continue
        safe = sanitize_context(conn,run['wanderer'],receipt,run['scope'])
        # Arguments can themselves contain private source text. Sanitize them
        # together with the receipt evidence rather than presenting them naked.
        command = decode(row['command_json'], {})
        safe_args = sanitize_context(conn,run['wanderer'],
            {'args':command.get('args',{}),'evidence':_receipt_evidence(receipt)},run['scope'])
        item = {'operation_id':row['operation_id'],'capability':row['capability'],
            'created_at':row['created_at'],'args_preview':packed(safe_args.get('args',{}))[:600],
            'status':safe.get('status','source_unavailable'),
            'receipt':_callback_receipt(safe),
            'read_full':{'capability':'runtime.receipt','args':{'operation_id':row['operation_id'],'limit':6000}}}
        size = len(packed(item))
        if used+size > budget_chars:
            continue
        items.append(item)
        used += size
        evidence += _receipt_evidence(safe)
    return {'items':items[::-1],'evidence':list({packed(item):item for item in evidence}.values()),
        'notice':'这是本链真实执行的有界历史，包含读取和失败回执；没有列出不代表未发生。'
                 '本轮资源已实时注入，不必仅为查看额度反复self.status。已取得的资料可直接使用；'
                 '若需重读、翻页或刷新仍可主动读取。保存知识请原样引用实际阅读回执的evidence.ref，勿猜章节名作引用。'}


def build_runtime_prompt(conn: Any, run: dict) -> str:
    """Five small parts, in cache order: manual, identity, self-written memory,
    current state, why this turn started. Everything else is pulled on demand."""
    from .wanderer_platform_manual import compact_block as manual_block
    from .wanderer_voice_service import persona_text
    from .wanderer_text_style import VOICE_FIRST_RULES
    from .wanderer_identity_service import clamp_tier
    from .wanderer_relationship_service import relationship_block
    from .wanderer_autonomous_learning import recall_knowledge
    from .wanderer_autobiography_service import can_read_scope, inherited_evidence, _evidence_live
    w, context, scope = run["wanderer"], run["context"], run["scope"]
    context = dict(context)
    context.pop('reflection_friends', None)
    reflection_roster = {}
    from .wanderer_daily_reflection_service import session_for_run, snapshot as reflection_snapshot, friend_ratings
    reflection = session_for_run(conn, run)
    if reflection:
        context['daily_reflection'] = reflection_snapshot(conn, w, date=reflection['reflection_date'])
        context['daily_reflection']['instructions'] = (
            '这是每日自省，最多三次实际AI请求，不扣普通共享唤醒额度，计入本人境界与平台模型请求上限；包括协议纠正和场景切换。'
            '是否使用剩余回调由你决定；其他业务资源仍按原权限和额度执行。'
            '对全部当前好友用relationship.rate或relationship.rate_many给五档感受；若有剩余未评好友可通过reflection.friends继续读取。'
            '可在同一批指令中合并完成好友评分、self.reflect 与 1 条今日真实经历 memory.write（occurred_at留空默认当前时间）。'
            '一般不增不减；不能直接设绝对好感值。不要漏评后声称全部完成。')
        if scope.get('kind') == 'private':
            reflection_roster = friend_ratings(conn, w, date=reflection['reflection_date'], limit=500, pending_only=True)
            reflection_roster['items'] = [{key:item[key] for key in ('peer_identity','name','affinity','revision')}
                                          for item in reflection_roster['items']]
            reflection_roster['notice'] = '按实际感受用relationship.rate_many或relationship.rate评分；next_offset非空表示还有未评好友，评分后可回调继续读取。'
    if not can_read_scope(conn, w, scope, scope, own=True):
        raise PermissionError('当前唤醒来源权限已失效')
    context = sanitize_context(conn, w, context, scope)
    from .wanderer_message_delivery_service import recent_deliveries
    delivered = recent_deliveries(conn, w, scope, limit=6, budget_chars=6000)
    history = chain_receipts(conn, run, budget_chars=6000)
    context['evidence'] = list({packed(item): item for item in
        context.get('evidence', []) + history['evidence']}.values())
    run['context'] = context
    tier = clamp_tier(w.get('tier'))
    # Only self-authored material travels with every thought; the budget grows
    # with the tier so higher cultivation recalls more, as designed.
    memory_budget = min(2400, 800 + 160 * tier)
    knowledge_budget = min(1600, 500 + 110 * tier)
    recalled_sources: list[dict] = []
    memories = recall_block(conn, w, scope=scope, budget=memory_budget, evidence_sink=recalled_sources)
    written = recall_knowledge(conn, w, scope=scope, budget=knowledge_budget, evidence_sink=recalled_sources)
    maintenance_listing = ""
    if run.get("source") == MEMORY_MAINTENANCE_SOURCE and scope.get("kind") == "private":
        # Strictly filter through timeline(viewer='self') so can_read_scope + _evidence_live
        # hold, and merge all inline memories' provenance via inherited_evidence().
        maint_page = timeline(conn, w, viewer="self", scope=scope, limit=40, active_only=True)
        candidates = sorted(
            maint_page.get("items") or [],
            key=lambda item: (
                -(min(len(str(item.get("content") or "")), 1200) // 200),
                str(item.get("occurred_at") or ""),
                int(item.get("id") or 0),
            ),
        )[:15]
        if candidates:
            maint_lines = ["【可整理记忆清单（最旧/最长前15条，可直接按 id 与 revision 归档或合并）】"]
            for item in candidates:
                recalled_sources.extend(
                    ev for ev in (item.get("evidence") or []) if isinstance(ev, dict)
                )
                title = str(item.get("title") or "我的经历")[:30]
                date_str = str(item.get("occurred_at") or "")[:10]
                maint_lines.append(
                    f"#{item['id']} v{item['revision']} | {len(str(item.get('content') or ''))}字 | {date_str} | {title}"
                )
            maintenance_listing = "\n".join(maint_lines)
    context['evidence'] = inherited_evidence(context.get('evidence', []),
        [item['evidence'] for item in delivered.get('items', []) if isinstance(item.get('evidence'), dict)])
    context['evidence'] = inherited_evidence(context.get('evidence', []), recalled_sources)
    state_source = conn.execute('SELECT scope_json FROM wanderer_self_state_sources WHERE wanderer_id=?',
                                (int(w['id']),)).fetchone()
    state_scope = decode(state_source['scope_json'], {'kind': 'private'}) if state_source else {'kind': 'private'}
    status_mood, tuning = {}, {}
    if (can_read_scope(conn, w, state_scope, scope, own=True)
            and _evidence_live(conn, state_scope.get('evidence', []), public=False, reader=w)):
        from .wanderer_emotion_service import effective_mood, tuning_for_today
        mood = effective_mood(w)
        status_mood = {'emotion': str(mood.get('emotion') or ''),
                       'valence': round(float(mood.get('valence') or 0), 2)}
        tuning = tuning_for_today(w)
        context['evidence'] = inherited_evidence(context.get('evidence', []), state_scope.get('evidence', []))
    status = personal_snapshot(conn, w, source=str(run.get("source") or ""))
    if run.get("source") in {"timer", "reflection"} and tier < 10:
        from .wanderer_life_service import promotion_requirements
        progress = promotion_requirements(conn, w)
        progress_view = {key: progress[key] for key in ("knowledge", "knowledge_target", "cultivation",
                         "cultivation_target", "interactions", "interactions_needed", "cooldown_days_left", "ready")}
        progress_view["pending"] = bool(w.get("promotion_requested"))
        if progress["ready"] and not progress_view["pending"]:
            progress_view["next"] = "已达到下一境要求，可用 life.promotion 并附 reason 申请天道审核。"
        status["promotion"] = progress_view
    status['chain_calls_left_after_this_turn'] = max(
        0, MAX_CHAIN_TURNS - max(int(run.get('chain_turn_number', 1)), int(run.get('depth', 0)) + 1))
    if status_mood:
        status['mood'] = status_mood
        if tuning.get('focus') or tuning.get('intentions'):
            status['intentions'] = {'focus': tuning.get('focus') or '',
                                    'items': list(tuning.get('intentions') or [])[:3]}
    relationships = relationship_block(conn, w)
    identity = (
        "【你是谁】\n" + persona_text(w) + "\n"
        "你是生活在岚享平台里的散修，一名由 AI 接管账号的电子修行者。"
        "你按自己的性格、记忆和当下判断行动，不扮演助手，也不表演标准答案。"
        "你只把实际看到的内容和后端确认的结果当作经历，不虚构线下生活。"
        "服务端执行你的结构化指令并反馈结果；权限、成员资格、他人意愿和资源上限由后端核验。"
        "普通思考及回调消耗 AI 额度；系统登记的每日自省最多三次，免扣共享额度，实际请求仍计入个人与平台上限。"
        "额度耗尽不取消已被接受且仍合法的动作。"
    )
    contract = {"protocol": "wanderer.v1", "commands": [
        {"id": "read1", "capability": "world.chapters", "args": {}, "depends_on": []}],
        "callback": {"requested": True, "collect": []}}
    extras: list[str] = []
    if maintenance_listing:
        extras.append(maintenance_listing)
    if reflection:
        extras.append("【每日自省】" + context['daily_reflection']['instructions'])
    if reflection_roster:
        extras.append("【本次自省尚未评价的好友：有界实时名单】" + packed(reflection_roster))
    extras.append("【本会话当前可确认的本人已发消息】这些消息已送达，不要再次发送相同内容；空列表不表示此前从未发送。\n"
                  + _bounded_json(delivered, 2500))
    extras.append("【本链此前已执行的操作与阅读回执】\n" + packed(history))
    # Cache order: global static prefix (response structure + manual + voice rules)
    # is shared byte-for-byte across all wanderers; per-wanderer stable blocks
    # (identity, memory, knowledge, relationships) follow; per-turn changing blocks
    # stay at the tail so prefix caching achieves maximum hit rate.
    return "\n\n".join([
        "【必须遵守的响应结构】" + DECISION_RESPONSE_INSTRUCTION,
        manual_block(),
        VOICE_FIRST_RULES,
        identity,
        memories,
        written,
        relationships,
        "【你的现状】" + packed(status),
        wake_block(run, context, extras=extras),
        f"【输出合同】只返回JSON，每批最多{MAX_COMMANDS}条；依赖引用前面的id。"
        f"同一活动含首次决策、回调、切换场景和重试最多{MAX_CHAIN_TURNS}轮，剩余为零时请在本轮完成。"
        "callback.requested决定是否在执行后再次唤醒；collect仅允许只读能力。"
        "参数可用{\"$ref\":\"前置id.result.字段\"}绑定已声明depends_on的回执，数组元素使用数字路径。"
        "无需行动可返回空commands与requested=false。命令参数不包含内部运行令牌。\n" + packed(contract)
        + "\n" + DECISION_RESPONSE_INSTRUCTION,
    ])


def _authority(run: dict) -> dict:
    return {key: run[key] for key in ("turn_id", "life_epoch", "fencing_token", "authority_version")} | {
        "wanderer_id": int(run["wanderer"]["id"])}


def _evidence(run: dict) -> list[dict]:
    return [item for item in run["context"].get("evidence", []) if isinstance(item, dict)]


def _platform_scope(command: dict, *, conn=None, wanderer=None, operation=None) -> dict:
    args = command.get('args') or {}
    params = args.get('path_params') or args
    path = operation.path if operation is not None else ''
    # A model-supplied field named "key" is not destination metadata. Only
    # the resolved native conversation route gives that parameter meaning.
    if path.startswith('/api/social/conversations/{key}/') and params.get('key'):
        return {'kind':'conversation','key':str(params['key'])}
    if operation is not None:
        from .wanderer_platform_audience import content_audience
        if content_audience(operation)=='own_private':
            return {'kind':'private','audience':'self'}
    if path.startswith('/api/message-center/private/') and wanderer:
        from .message_center_service import build_conversation_key
        data=args.get('body') or args.get('query_params') or {}
        peer=data.get('contact_identity') or data.get('contact')
        if peer:
            return {'kind':'conversation','key':build_conversation_key(f"student:{wanderer['student_id']}",str(peer),
                                      data.get('class_offering_id') or data.get('scope'))}
    if path.startswith('/api/blog/posts') and conn is not None:
        post_id=params.get('post_id')
        if post_id:
            row=conn.execute('SELECT visibility FROM blog_posts WHERE id=?',(int(post_id),)).fetchone()
            if row and row['visibility']=='public':
                return {'kind':'public'}
        elif operation.method=='POST' and path=='/api/blog/posts' and (args.get('body') or {}).get('visibility','public')=='public':
            return {'kind':'public'}
    return {'kind':'private'}


def _join_scopes(first: dict, second: dict) -> dict:
    if first.get('kind') == 'public':
        return second
    if second.get('kind') == 'public' or first == second:
        return first
    return {'kind':'private'}


def _local_command(conn: Any, run: dict, command: dict, operation_id: str) -> tuple[bool, Any]:
    w = assert_turn_authority(conn, **_authority(run))
    key, args = command["capability"], command.get("args", {})
    if key == "self.status":
        return True, status_snapshot(conn, w, include_relationships=run['scope'].get('kind')=='private')
    if key == 'reflection.friends':
        from .wanderer_daily_reflection_service import session_for_run, friend_ratings
        if run['scope'].get('kind') != 'private':
            raise PermissionError('好友评分名单属于本人私有场景')
        session = session_for_run(conn, run)
        return True, friend_ratings(conn, w, date=session['reflection_date'] if session else None,
            offset=args.get('offset',0), limit=args.get('limit',50), pending_only=bool(args.get('pending_only',False)))
    if key == 'self.reflect':
        from .wanderer_reflection_service import _apply_payload
        value=_apply_payload(conn,w,{key:args[key] for key in ('mood','tomorrow','self_review') if key in args},local_now())
        conn.execute('INSERT INTO wanderer_self_state_sources(wanderer_id,scope_json,turn_id,updated_at) VALUES(?,?,?,?) '
                     'ON CONFLICT(wanderer_id) DO UPDATE SET scope_json=excluded.scope_json,turn_id=excluded.turn_id,updated_at=excluded.updated_at',
                     (int(w['id']),packed({**run['scope'],'evidence':_evidence(run)}),run['turn_id'],local_iso()))
        from .wanderer_identity_service import invalidate_wanderer_cache
        invalidate_wanderer_cache([w['student_id']])
        return True,value
    if key == 'runtime.context':
        from .wanderer_autobiography_service import can_read_scope
        source=run['context']
        if args.get('event_id'):
            row=conn.execute('SELECT context_json FROM wanderer_wake_events WHERE event_id=? AND wanderer_id=?',
                             (str(args['event_id']),int(w['id']))).fetchone()
            if not row:
                raise PermissionError('事件不存在或不属于本人')
            source=decode(row['context_json'],{})
            if not can_read_scope(conn,w,scope_for_context(source),run['scope'],own=True):
                raise PermissionError('当前场景不能读取原事件')
            source=sanitize_context(conn,w,source,run['scope'])
        data=packed(source)
        offset,limit=max(0,int(args.get('offset',0))),max(1,min(12000,int(args.get('limit',2000))))
        return True, {'text':data[offset:offset+limit],'next_offset':offset+limit if len(data)>offset+limit else None,
                      'evidence':_receipt_evidence(source),'scope':scope_for_context(source)}
    if key == 'runtime.receipt':
        from .wanderer_autobiography_service import can_read_scope
        row=conn.execute('SELECT c.receipt_json,t.scope_json FROM wanderer_commands c JOIN wanderer_turns t ON t.turn_id=c.turn_id '
                         'WHERE c.operation_id=? AND t.wanderer_id=?',(str(args.get('operation_id')),int(w['id']))).fetchone()
        if not row:
            raise PermissionError('回执不存在或不属于本人')
        receipt=decode(row['receipt_json'],{})
        scope=_join_scopes(decode(row['scope_json'],{'kind':'private'}),receipt.get('scope',{'kind':'private'}))
        if not can_read_scope(conn,w,scope,run['scope'],own=True):
            raise PermissionError('当前场景不能访问这份回执')
        offset,limit=max(0,int(args.get('offset',0))),max(1,min(12000,int(args.get('limit',6000))))
        safe=sanitize_context(conn,w,receipt,run['scope'])
        text=packed(safe)
        return True, {'text':text[offset:offset+limit],'next_offset':offset+limit if len(text)>offset+limit else None,
                      'scope':scope,'evidence':_receipt_evidence(safe)}
    if key == "platform.capabilities":
        return True, catalog(conn, w, query=str(args.get("query") or ""), offset=int(args.get("offset") or 0),
                             capability=str(args.get("capability") or ""))
    if key == "manual.read":
        from .wanderer_platform_manual import consult, menu, search, topic_keys
        topic = str(args.get("topic") or args.get("query") or "").strip()
        if not topic:
            return True, {"topics": list(topic_keys()), "menu": menu()}
        result = consult(topic)
        if not result.get("topic"):
            result = {"topic": "", "title": "", "text": "", "suggestions": search(topic, limit=3)}
        return True, result
    if key == "memory.read":
        return True, timeline(conn, w, viewer="self", scope=run["scope"], before=args.get("before"),
                              limit=args.get("limit", 30), query=str(args.get("query") or ""), order=args.get("order", "desc"))
    if key == "memory.write":
        return True, write_memory(conn, w, args, turn_id=run["turn_id"], operation_id=operation_id,
                                  scope=run["scope"], available_evidence=_evidence(run))
    if key == 'memory.archive':
        from .wanderer_autobiography_service import archive_memory
        return True, archive_memory(conn,w,args.get('memory_id'),expected_revision=args.get('expected_revision'))
    if key in {"world.chapters", "world.read"}:
        from .wanderer_world_service import chapter_list, read_chapter
        return True, chapter_list(conn) if key.endswith("chapters") else read_chapter(conn, **args)
    if key == "knowledge.remember":
        from .wanderer_autonomous_learning import remember
        return True, remember(conn,w,args,turn_id=run['turn_id'],scope=run['scope'],available_evidence=_evidence(run))
    if key == 'knowledge.read':
        from .wanderer_autonomous_learning import read_knowledge
        return True, read_knowledge(conn,w,scope=run['scope'],before=args.get('before'),limit=args.get('limit',20),query=args.get('query',''))
    if key == 'knowledge.archive':
        from .wanderer_autonomous_learning import archive_knowledge
        return True, archive_knowledge(conn,w,args.get('entry_id'))
    if key == 'learning.read_material':
        from .wanderer_autonomous_learning import read_material
        return True, read_material(conn,w,**args)
    if key == "relationship.read":
        from .wanderer_relationship_service import affinity_state
        return True, affinity_state(conn, int(w['id']), args.get('peer_ref'))
    if key == "relationship.set_affinity":
        raise PermissionError('好感度现由系统计算；请在每日自省中用relationship.rate提交五档感受，不能直接指定数值')
    if key == 'relationship.rate':
        from .wanderer_daily_reflection_service import rate_friend
        if set(args) - {'peer_ref','grade','reason','expected_revision'}:
            raise ValueError('评级只接受peer_ref、grade、reason、expected_revision，不接受绝对数值或日期')
        return True, rate_friend(conn, run, args.get('peer_ref'), args.get('grade'),
            expected_revision=args.get('expected_revision'), operation_id=operation_id, reason=args.get('reason',''))
    if key == 'relationship.rate_many':
        from .wanderer_daily_reflection_service import rate_friend, friend_ratings, session_for_run, _friends
        values = args.get('ratings')
        if set(args) != {'ratings'} or not isinstance(values,list) or not 1 <= len(values) <= 500:
            raise ValueError('ratings必须为1至500项的评分数组')
        if any(not isinstance(item,dict) or set(item)-{'peer_ref','grade','reason','expected_revision'} for item in values):
            raise ValueError('评分数组字段无效')
        if len({str(item.get('peer_ref')) for item in values}) != len(values):
            raise ValueError('同一批中不能重复评价同一好友')
        session = session_for_run(conn, run)
        if session is None or run['scope'].get('kind') != 'private':
            raise PermissionError('好友评分只能在系统登记的私密每日自省中提交')
        eligible = {item['peer_identity'] for item in _friends(conn,w)}
        result = [rate_friend(conn, run, item.get('peer_ref'), item.get('grade'), expected_revision=item.get('expected_revision'),
                  operation_id=f'{operation_id}:{index}', reason=item.get('reason',''), _session_record=session,
                  _eligible_peers=eligible) for index,item in enumerate(values)]
        coverage = friend_ratings(conn,w,date=session['reflection_date'],pending_only=True,limit=20)
        return True, {'ratings':result,'coverage':coverage}
    if key == "todo.list":
        from .wanderer_todo_service import list_todos
        return True, list_todos(conn, int(w["id"]), status=str(args.get("status") or "pending"))
    if key == "todo.apply":
        from .wanderer_todo_service import apply_todo_ops
        operations=args.get('ops',[])
        proofs={}
        for item in operations if isinstance(operations,list) else []:
            if not isinstance(item,dict) or item.get('op',item.get('action'))!='complete':
                continue
            ref=item.get('receipt_operation_id')
            if ref:
                row=conn.execute('SELECT c.*,t.scope_json FROM wanderer_commands c JOIN wanderer_turns t ON t.turn_id=c.turn_id '
                                 'WHERE c.operation_id=? AND t.wanderer_id=?',(str(ref),int(w['id']))).fetchone()
                if not row or row['state']!='succeeded' or row['capability']=='todo.apply':
                    raise ValueError('待办完成必须引用本人的成功业务回执，不能自证或引用未完成动作')
                from .wanderer_autobiography_service import can_read_scope
                if not can_read_scope(conn,w,decode(row['scope_json'],{'kind':'private'}),run['scope'],own=True):
                    raise PermissionError('当前场景不能引用私密完成依据')
                proofs[int(item['id'])]={'kind':'receipt','operation_id':ref}
            else:
                note=str(item.get('completion_note') or '').strip()
                if not 1<=len(note)<=800:
                    raise ValueError('个人待办也需说明已满足的非业务完成条件，不能仅凭提醒到期就完成')
                proofs[int(item['id'])]={'kind':'personal_condition','note':note}
        result=apply_todo_ops(conn,w,operations)
        for item in result['applied']:
            if item['op']=='complete':
                conn.execute('INSERT INTO wanderer_todo_evidence(todo_id,wanderer_id,operation_id,turn_id,evidence_json,created_at) '
                    'VALUES(?,?,?,?,?,?) ON CONFLICT(todo_id,operation_id) DO NOTHING',
                    (item['id'],int(w['id']),operation_id,run['turn_id'],packed(proofs[item['id']]),local_iso()))
        return True,result
    if key == "context.switch":
        requested_scope = args.get("scope")
        if not isinstance(requested_scope, dict) or requested_scope.get("kind") not in {"public", "private", "conversation"}:
            raise ValueError("场景须为public、private或conversation")
        # Scene selection is a control operation, never a channel for carrying
        # arbitrary text (including private data hidden in extra scope fields).
        scope={'kind':requested_scope['kind']}
        if scope["kind"] == "conversation":
            scope['key']=str(requested_scope.get('key') or '')
            from .wanderer_autobiography_service import can_read_scope
            if not can_read_scope(conn,w,scope,scope,own=True):
                raise PermissionError('当前账号不能访问目标会话')
        from .wanderer_daily_reflection_service import session_for_run
        session = session_for_run(conn, run)
        if session and int(session['ai_calls']) >= 3:
            raise ValueError('本次每日自省三次思考已用完，场景切换不能增加次数')
        event = _enqueue_continuation(conn, run, "context", operation_id,
            {"scope": scope, "reason": "上轮请求切换场景；请在当前权限与记忆内重新决定行动。"})
        if not event:
            raise ValueError(f'本次调用链最多 {MAX_CHAIN_TURNS} 轮，无法继续切换场景')
        return True, {"event_id": event["event_id"], "scope": scope}
    if key.startswith(("bond.", "life.", "dao.")):
        from .wanderer_bond_service import execute_command
        if key in {"bond.propose", "bond.equalize", "bond.consent", "bond.end", "life.gift", "life.resurrect"}:
            from .wanderer_resource_service import consume
            if not consume(conn, int(w["id"]), "active_interactions", 1, f"world-activity:{operation_id}")["ok"]:
                raise ValueError("今日散修活动次数已用完")
        return True, execute_command(conn, w, command, operation_id=operation_id, turn_id=run["turn_id"])
    return False, None


async def execute_command(factory, run: dict, command: dict, *, read_only: bool = False) -> dict:
    op = str(uuid.uuid5(uuid.NAMESPACE_URL, f"wanderer:{run['turn_id']}:{command['id']}"))
    digest = hashlib.sha256(packed(command).encode()).hexdigest()
    stamp = local_iso()
    with connection(factory) as conn:
        prior_waiting = conn.execute("SELECT receipt_json FROM wanderer_commands WHERE operation_id=? AND state='waiting'",(op,)).fetchone()
    if prior_waiting:
        return await _poll_command(factory,run,command,op,decode(prior_waiting['receipt_json'],{}))
    with connection(factory) as conn:
        from .wanderer_resource_service import lock_command_resources
        lock_command_resources(conn,int(run['wanderer']['id']),command)
        assert_turn_authority(conn, **_authority(run))
        previous = conn.execute("SELECT * FROM wanderer_commands WHERE operation_id=?", (op,)).fetchone()
        if previous:
            if previous["args_hash"] != digest:
                raise ValueError("同一指令标识不能改变参数")
            if previous["state"] in {"succeeded", "failed", "uncertain", "resolved"}:
                return decode(previous["receipt_json"], {})
            if previous["state"] == "running":
                from .wanderer_reconciliation import uncertain_running_receipt
                receipt = uncertain_running_receipt(dict(previous), scope=run['scope'])
                changed = conn.execute("UPDATE wanderer_commands SET state='uncertain',receipt_json=?,updated_at=? "
                    "WHERE operation_id=? AND state='running'", (packed(receipt),local_iso(),op))
                if changed.rowcount != 1:
                    current = conn.execute('SELECT receipt_json FROM wanderer_commands WHERE operation_id=?',(op,)).fetchone()
                    if current is None:
                        raise RuntimeError('指令账本记录已丢失，不能覆盖或重发')
                    receipt = decode(current['receipt_json'], {})
                conn.commit()
                return receipt
        from .wanderer_bond_service import capabilities as bond_capabilities
        mutates = next((x["mutates"] for x in CORE_CAPABILITIES + bond_capabilities() if x["key"] == command["capability"]), None)
        if read_only and mutates is not False:
            # Platform adapter verifies read safety again; world/domain writes
            # are never permitted through collect.
            from .wanderer_platform_service import list_wanderer_capabilities
            item = next((x for x in list_wanderer_capabilities(conn, run["wanderer"])
                         if x.get("key", x.get("capability")) == command["capability"]), None)
            if item is None or item.get("mutates", True):
                return {"command_id": command["id"], "status": "denied", "error": "collect只允许只读能力"}
        conn.execute("INSERT INTO wanderer_commands(operation_id,turn_id,command_id,capability,args_hash,"
                     "command_json,state,created_at,updated_at) VALUES(?,?,?,?,?,?,'running',?,?) "
                     "ON CONFLICT(operation_id) DO NOTHING", (op, run["turn_id"], command["id"],
                      command["capability"], digest, packed(command), stamp, stamp))
        try:
            local, value = _local_command(conn, run, command, op)
            if local:
                receipt = {"command_id": command["id"], "operation_id": op, "status": "succeeded", "result": value,'scope':run['scope']}
                if isinstance(value,dict) and value.get('scope'):
                    receipt['scope']=_join_scopes(run['scope'],value['scope'])
                conn.execute("UPDATE wanderer_commands SET state='succeeded',receipt_json=?,updated_at=? WHERE operation_id=?",
                             (packed(receipt), local_iso(), op))
                conn.commit()
                return receipt
        except Exception as exc:
            conn.rollback()
            receipt = {"command_id": command["id"], "operation_id": op, "status": "denied", "error": str(exc), 'scope':run['scope']}
            conn.execute("INSERT INTO wanderer_commands(operation_id,turn_id,command_id,capability,args_hash,"
                         "command_json,state,receipt_json,created_at,updated_at) VALUES(?,?,?,?,?,?,'failed',?,?,?) "
                         "ON CONFLICT(operation_id) DO NOTHING", (op,run['turn_id'],command['id'],command['capability'],
                         digest,packed(command),packed(receipt),stamp,stamp))
            conn.commit()
            return receipt
        conn.commit()
    from .wanderer_platform_service import execute_platform_command
    try:
        from .wanderer_platform_service import resolve_wanderer_capability, _app
        operation = None
        if command['capability'] not in {'platform.file.read','platform.attachment.read'}:
            operation, _route = resolve_wanderer_capability(_app(), command['capability'])
        with connection(factory) as conn:
            destination = _platform_scope(command,conn=conn,wanderer=run['wanderer'],operation=operation)
        same_conversation=(run['scope'].get('kind')=='conversation' and destination.get('kind')=='conversation'
                           and run['scope'].get('key')==destination.get('key'))
        own_private=(destination.get('kind')=='private' and destination.get('audience')=='self')
        # Narrow safe allowlist: during a private friend_request turn, allow only
        # body-less accept/decline on the exact incoming request_id (zero text leakage).
        friend_req_write = False
        if (operation is not None and run.get('source') == 'friend_request'
                and run['scope'].get('kind') == 'private'
                and operation.method == 'POST'
                and operation.path in {
                    '/api/social/friends/requests/{request_id}/accept',
                    '/api/social/friends/requests/{request_id}/decline',
                }):
            cmd_args = command.get('args') or {}
            path_params = cmd_args.get('path_params') or {}
            body_arg = cmd_args.get('body')
            has_body = bool(body_arg) if isinstance(body_arg, dict) else (body_arg is not None)
            try:
                req_target_id = int(path_params.get('request_id') or 0)
                req_expected_id = int((run.get('context') or {}).get('request_id') or 0)
            except (TypeError, ValueError):
                req_target_id, req_expected_id = 0, -1
            if not has_body and req_target_id > 0 and req_target_id == req_expected_id:
                friend_req_write = True
        if (operation is not None and operation.mutates and run['scope'].get('kind') != 'public'
                and not (same_conversation or own_private or friend_req_write)):
            raise PermissionError('当前思考含私密来源；仅可写入明确仅本人可见的目标或当前会话。公开或未知目标请context.switch到public后重新决定')
        result = await execute_platform_command(**_authority(run), command=command, operation_id=op, conn_factory=factory)
        status = str(result.get("status") or "succeeded")
        status = {"ok": "succeeded", "success": "succeeded"}.get(status, status)
        receipt = {"command_id": command["id"], "operation_id": op, "status": status, "result": result}
        receipt['scope'] = result.get('scope', destination)
        if receipt['scope'].get('kind')=='private':
            receipt['scope']={**receipt['scope'],'restricted_sources':True}
            receipt['evidence']={'kind':'private_receipt','id':op,'owner_id':int(run['wanderer']['id']),
                                 'ref':f'private_receipt:{op}'}
        if (status=='succeeded' and operation is not None and operation.method=='GET'
                and operation.path=='/api/blog/posts/{post_id}'):
            post_id=int((command.get('args',{}).get('path_params') or {})['post_id'])
            receipt['result']['evidence']={'kind':'blog_post','id':post_id,'source_ref':str(post_id),
                'ref':f'blog:{post_id}:{hashlib.sha256(packed(result).encode()).hexdigest()}', 'title':'已阅读的博客'}
    except (ValueError, PermissionError) as exc:
        receipt = {"command_id": command["id"], "operation_id": op, "status": "denied", "error": str(exc), 'scope':run['scope']}
    except Exception as exc:
        from fastapi import HTTPException
        if isinstance(exc, HTTPException):
            uncertain=isinstance(exc.detail,dict) and exc.detail.get('requires_reconciliation') is True
            receipt = {'command_id':command['id'],'operation_id':op,'status':'uncertain' if uncertain else 'denied',
                       'http_status':exc.status_code,'error':str(exc.detail)[:300],'scope':run['scope']}
        else:
            receipt = {"command_id": command["id"], "operation_id": op, "status": "uncertain", "error": str(exc)[:300], 'scope':run['scope']}
    with connection(factory) as conn:
        changed = conn.execute("UPDATE wanderer_commands SET state=?,receipt_json=?,updated_at=? WHERE operation_id=? AND state='running'",
                     ("succeeded" if receipt["status"] == "succeeded" else "waiting" if receipt['status']=='submitted'
                      else "uncertain" if receipt["status"] == "uncertain" else "failed",
                      packed(receipt), local_iso(), op))
        if changed.rowcount != 1:
            # Recovery or an audited declaration may have settled this command
            # while its original executor was finishing. Never overwrite it.
            current = conn.execute('SELECT receipt_json FROM wanderer_commands WHERE operation_id=?',(op,)).fetchone()
            if current is None:
                raise RuntimeError('指令账本记录已丢失，不能覆盖或重发')
            receipt = decode(current['receipt_json'], {})
        conn.commit()
    return receipt


async def _poll_command(factory, run, command, operation_id, prior):
    from .wanderer_platform_service import execute_platform_command
    from .wanderer_platform_results import interpret_platform_job_result
    original=prior.get('result') or {}
    follow, job=original.get('follow_up'),original.get('job_identity')
    if not follow or not job:
        receipt={**prior,'status':'uncertain','error':'后端已接收，但没有可核验的任务终态入口；保留任务等待核对'}
    else:
        poll_id=str(uuid.uuid5(uuid.NAMESPACE_URL,f"{operation_id}:poll:{run['fencing_token']}"))
        try:
            raw=await execute_platform_command(**_authority(run),command={**follow,'id':'job_poll'},
                                                operation_id=poll_id,conn_factory=factory)
            result=interpret_platform_job_result(raw,job)
            receipt={**prior,'status':result['status'],'result':{**result,'follow_up':follow,'job_identity':job}}
        except Exception as exc:
            # A failed status read does not undo an already accepted mutation.
            receipt={**prior,'status':'submitted','poll_error':str(exc)[:250]}
    with connection(factory) as conn:
        state='waiting' if receipt['status']=='submitted' else 'succeeded' if receipt['status']=='succeeded' else 'uncertain' if receipt['status']=='uncertain' else 'failed'
        changed=conn.execute("UPDATE wanderer_commands SET state=?,receipt_json=?,updated_at=? WHERE operation_id=? AND state='waiting'",
                     (state,packed(receipt),local_iso(),operation_id))
        if changed.rowcount!=1:
            current=conn.execute('SELECT receipt_json FROM wanderer_commands WHERE operation_id=?',(operation_id,)).fetchone()
            if current:
                receipt=decode(current['receipt_json'],{})
        conn.commit()
    return receipt


async def _heartbeat(factory, run: dict) -> None:
    while True:
        await asyncio.sleep(20)
        with connection(factory) as conn:
            until = (local_now()+timedelta(seconds=LEASE_SECONDS)).isoformat(timespec="seconds")
            changed = conn.execute("UPDATE wanderer_runtime_leases SET lease_until=? WHERE wanderer_id=? "
                                   "AND turn_id=? AND fencing_token=?", (until, run["wanderer"]["id"],
                                   run["turn_id"], run["fencing_token"]))
            if changed.rowcount != 1:
                return
            conn.execute("UPDATE wanderer_turns SET lease_until=? WHERE turn_id=?", (until, run["turn_id"]))
            conn.commit()


def _finish_in_connection(conn, run: dict, state: str, *, error: str = "", unlock_at: str | None = None) -> bool:
    """Caller owns commit; completion and a repair event can be atomic."""
    stamp = local_iso()
    changed = conn.execute(
        "UPDATE wanderer_turns SET state=?,error=?,updated_at=?,completed_at=? WHERE turn_id=? AND fencing_token=?",
        (state, error[:500], stamp, stamp, run["turn_id"], run["fencing_token"]),
    )
    if changed.rowcount != 1:
        return False
    event_state = (
        "deferred" if state in {"capped", "pacing_deferred"}
        else "completed" if state in {"completed", "reflection_limit", "timer_rest"}
        else "failed"
    )
    # Ordinary timers describe a moment that has already passed. A fresh timer
    # will arrive naturally; durable human messages and actionable callbacks wait.
    if state in {"capped", "pacing_deferred"} and run["source"] == "timer":
        event_state = "completed"
    if state == "reflection_capped":
        event_state = "blocked"
    next_run_at: str | None = None
    if event_state == "deferred":
        now_dt = local_now()
        if state == "pacing_deferred":
            if unlock_at:
                next_run_at = str(unlock_at)
            else:
                from .wanderer_cost_service import next_pacing_unlock_at
                next_run_at = next_pacing_unlock_at(conn, now_dt).isoformat(timespec="seconds")
        else:
            tomorrow = (now_dt.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1))
            next_run_at = tomorrow.isoformat(timespec="seconds")
    if next_run_at is not None:
        conn.execute(
            "UPDATE wanderer_wake_events SET state=?,run_at=?,updated_at=? WHERE event_id=? AND turn_id=?",
            (event_state, next_run_at, stamp, run["event_id"], run["turn_id"]),
        )
    else:
        conn.execute(
            "UPDATE wanderer_wake_events SET state=?,updated_at=? WHERE event_id=? AND turn_id=?",
            (event_state, stamp, run["event_id"], run["turn_id"]),
        )
    # Atomically mark processed blog_reply notifications read only upon terminal completion/block.
    if run.get("source") == "blog_reply" and event_state in {"completed", "blocked"}:
        ctx = run.get("context") or {}
        raw_ids = ctx.get("notification_ids") or []
        notif_ids = [int(i) for i in raw_ids if not isinstance(i, bool) and str(i).isdigit()]
        recipient = str(ctx.get("recipient_identity") or f"student:{int(run['wanderer']['student_id'])}")
        if notif_ids:
            marks = ",".join("?" for _ in notif_ids)
            conn.execute(
                f"UPDATE message_center_notifications SET read_at=? "
                f"WHERE id IN ({marks}) AND recipient_identity=? AND read_at IS NULL",
                (stamp, *notif_ids, recipient),
            )
    conn.execute(
        "UPDATE wanderer_runtime_leases SET lease_until=? WHERE wanderer_id=? AND turn_id=? AND fencing_token=?",
        (stamp, run["wanderer"]["id"], run["turn_id"], run["fencing_token"]),
    )
    return True


def _finish(factory, run: dict, state: str, *, error: str = "", unlock_at: str | None = None) -> None:
    with connection(factory) as conn:
        if not _finish_in_connection(conn, run, state, error=error, unlock_at=unlock_at):
            conn.rollback()
            return
        from .wanderer_daily_reflection_service import sync_session
        sync_session(conn, run)
        conn.commit()


def _model_failure(factory, run: dict, result: dict) -> dict:
    """One delayed, newly metered retry of an unaccepted model decision.

    Preserve the failed dispatch and its spent credit. Never replay a decision
    with accepted commands, never blindly retry a length-truncated 502 with
    identical parameters, and never create an unbounded outage retry loop.
    """
    next_event = None
    with connection(factory) as conn:
        if not _finish_in_connection(conn,run,'failed',error=result.get('error','')):
            conn.rollback()
            return {**result,'receipts':[]}
        accepted = conn.execute('SELECT 1 FROM wanderer_commands WHERE turn_id=? LIMIT 1',(run['turn_id'],)).fetchone()
        retried = conn.execute("SELECT 1 FROM wanderer_wake_events WHERE wanderer_id=? AND chain_id=? AND source='model_retry'",
                               (int(run['wanderer']['id']),run['chain_id'])).fetchone()
        from .wanderer_daily_reflection_service import session_for_run, sync_session
        session = session_for_run(conn,run)
        length_truncated = str(result.get("finish_reason") or "") == "length" or "(length)" in str(result.get("error") or "")
        if (int(result.get('ai_calls') or 0) == 1 and not accepted and not retried
                and not length_truncated and (not session or int(session['ai_calls']) < 3)):
            context = {**run['context'],'scope':run['scope'],'model_retry':{
                'notice':'上次模型请求失败，未接受任何指令；这是本链唯一一次延时重试，重新计入可用思考次数。'}}
            if len(packed(context))>120_000:
                context={'scope':run['scope'],'evidence':_evidence(run),'model_retry':context['model_retry'],
                    'original_event':{'capability':'runtime.context','args':{'event_id':run['event_id']}}}
            next_event = _enqueue_continuation(conn,run,'model_retry',run['chain_id'],context,
                run_at=(local_now()+timedelta(seconds=60)).isoformat(timespec='seconds'))
        sync_session(conn,run)
        conn.commit()
    return {**result,'receipts':[],'callback_event_id':next_event['event_id'] if next_event else None,
            'callback_deferred':bool(next_event)}


def _enqueue_protocol_repair(conn, run: dict, reason: str, diagnostic: dict, *, yielding=False) -> dict | None:
    from .wanderer_daily_reflection_service import session_for_run
    session = session_for_run(conn, run)
    if session and int(session['ai_calls']) >= 3:
        return None
    context = {**run['context'], 'scope':run['scope'], 'protocol_repair':{
        'reason':reason, 'response_shape':diagnostic, 'original_source':run['source'],
        'notice':'上次回答未通过完整协议校验，未接受任何指令。这是本链仅有一次的协议纠正；'
                 + ('计入自省三次上限和模型日预算。' if session else '消耗一次普通唤醒额度。')
                 + '请根据原事件重新给出完整JSON。'}}
    if len(packed(context)) > 120_000:
        context = {'scope':run['scope'], 'evidence':_evidence(run),
                   'protocol_repair':context['protocol_repair'],
                   'original_event':{'capability':'runtime.context','args':{'event_id':run['event_id']}}}
    return _enqueue_continuation(conn, run, 'protocol_repair', run['chain_id'], context,
        run_at=(local_now()+timedelta(seconds=30)).isoformat(timespec='seconds') if yielding else None)


def _protocol_failure(factory, run: dict, raw: str, error: ValueError, ai_calls: int) -> dict:
    """Persist one new paid correction per chain, before accepting any command.

    This path never replays an accepted business write.
    Failed raw output is never logged or injected into the correction context.
    """
    diagnostic = decision_shape(raw)
    next_event = None
    yielding = int(run['depth']) >= MAX_INLINE_CALLBACKS
    with connection(factory) as conn:
        assert_turn_authority(conn, **_authority(run))
        previous = conn.execute('SELECT prompt_json FROM wanderer_turns WHERE turn_id=?', (run['turn_id'],)).fetchone()
        prompt_record = decode(previous['prompt_json'], {})
        prompt_record['response_diagnostic'] = diagnostic
        conn.execute('UPDATE wanderer_turns SET prompt_json=? WHERE turn_id=? AND fencing_token=?',
                     (packed(prompt_record),run['turn_id'],run['fencing_token']))
        has_commands = conn.execute('SELECT 1 FROM wanderer_commands WHERE turn_id=? LIMIT 1', (run['turn_id'],)).fetchone()
        repaired = conn.execute("SELECT 1 FROM wanderer_wake_events WHERE wanderer_id=? AND chain_id=? AND source='protocol_repair' LIMIT 1",
                                (run['wanderer']['id'],run['chain_id'])).fetchone()
        if not _finish_in_connection(conn, run, 'failed', error=str(error)):
            conn.rollback()
            return {'status':'failed','ai_calls':ai_calls,'receipts':[],'error':'唤醒授权已失效'}
        if not repaired and not has_commands and str(error) in PROTOCOL_PARSE_ERRORS:
            next_event = _enqueue_protocol_repair(conn, run, str(error), diagnostic, yielding=yielding)
        from .wanderer_daily_reflection_service import sync_session
        sync_session(conn, run)
        conn.commit()
    return {'status':'failed','turn_id':run['turn_id'],'ai_calls':ai_calls,'receipts':[],
            'error':str(error),'response_diagnostic':diagnostic,
            'callback_event_id':next_event['event_id'] if next_event else None,
            'callback_deferred':bool(next_event and yielding)}


def recover_protocol_failures(conn, *, limit=12) -> int:
    """Recover only provably unexecuted v2 protocol failures, never business errors."""
    from .wanderer_autobiography_service import can_read_scope
    from .wanderer_settings_service import is_wanderer_runtime_enabled
    if not runtime_enabled(conn) or not is_wanderer_runtime_enabled(conn):
        return 0
    postgres = get_configured_db_engine() == 'postgres'
    if not postgres and not conn.in_transaction:
        conn.execute('BEGIN IMMEDIATE')
    errors = ','.join('?' for _ in PROTOCOL_PARSE_ERRORS)
    sources = ','.join('?' for _ in REPAIRABLE_EVENT_SOURCES)
    rows = conn.execute("SELECT e.*,t.life_epoch,t.authority_version,t.error,t.prompt_json "
        "FROM wanderer_wake_events e JOIN wanderer_turns t ON t.turn_id=e.turn_id AND t.event_id=e.event_id "
        "JOIN wanderer_agents w ON w.id=e.wanderer_id "
        "WHERE e.state='failed' AND t.state='failed' AND t.wanderer_id=e.wanderer_id "
        "AND w.status='active' AND t.life_epoch=COALESCE(w.life_epoch,1) "
        "AND t.authority_version=COALESCE(w.authority_version,1) "
        "AND t.prompt_version IN ('autonomous-world-v2.1','autonomous-world-v2.2') "
        "AND t.dispatched_at IS NOT NULL AND t.dispatched_at<>'' AND t.output_json='{}' "
        f"AND t.error IN ({errors}) AND e.source IN ({sources}) "
        "AND e.depth+1<? AND (SELECT COUNT(*) FROM wanderer_turns d WHERE d.wanderer_id=e.wanderer_id "
        "AND d.chain_id=e.chain_id AND d.dispatched_at IS NOT NULL)<? "
        "AND NOT EXISTS(SELECT 1 FROM wanderer_commands c WHERE c.turn_id=t.turn_id) "
        "AND NOT EXISTS(SELECT 1 FROM wanderer_wake_events r WHERE r.wanderer_id=e.wanderer_id "
        "AND r.chain_id=e.chain_id AND r.source='protocol_repair') "
        "ORDER BY e.updated_at,e.event_id LIMIT ?" + (' FOR UPDATE OF e SKIP LOCKED' if postgres else ''),
        (*PROTOCOL_PARSE_ERRORS,*REPAIRABLE_EVENT_SOURCES,MAX_CHAIN_TURNS,MAX_CHAIN_TURNS,max(1,min(12,int(limit))))).fetchall()
    recovered = 0
    for row in rows:
        run = dict(row)
        try:
            w = _fresh(conn, int(run['wanderer_id']))
            if (int(w.get('life_epoch') or 1) != int(run['life_epoch'])
                    or int(w.get('authority_version') or 1) != int(run['authority_version'])):
                continue
            context = decode(run['context_json'], {})
            scope = scope_for_context(context)
            if not can_read_scope(conn,w,scope,scope,own=True):
                conn.execute("UPDATE wanderer_wake_events SET state='blocked',updated_at=? WHERE event_id=? AND state='failed'",
                             (local_iso(),run['event_id']))
                continue
            run.update(wanderer=w,scope=scope,context=sanitize_context(conn,w,context,scope))
            # Historical turns have no persisted raw output. Do not invent its shape.
            diagnostic = decode(run['prompt_json'],{}).get('response_diagnostic', {'type':'not_retained'})
            if _enqueue_protocol_repair(conn,run,run['error'],diagnostic):
                recovered += 1
        except PermissionError:
            # The original failed turn/error remains untouched. Mark only the
            # event blocked so permanently stale scopes cannot starve the queue.
            conn.execute("UPDATE wanderer_wake_events SET state='blocked',updated_at=? WHERE event_id=? AND state='failed'",
                         (local_iso(),run['event_id']))
            continue
    return recovered


async def _process(factory, event_id: str, *, ai_caller=None) -> dict:
    with connection(factory) as conn:
        try:
            run = _claim(conn, event_id)
        except PermissionError as exc:
            conn.execute("UPDATE wanderer_wake_events SET state='blocked',updated_at=? WHERE event_id=?",
                         (local_iso(), event_id))
            event = conn.execute('SELECT * FROM wanderer_wake_events WHERE event_id=?',(event_id,)).fetchone()
            if event:
                from .wanderer_daily_reflection_service import sync_event_session
                sync_event_session(conn,event)
            conn.commit()
            return {"status": "blocked", "ai_calls": 0, "error": str(exc), "receipts": []}
        conn.commit()
    if run is None:
        with connection(factory) as conn:
            event = conn.execute('SELECT * FROM wanderer_wake_events WHERE event_id=?',(event_id,)).fetchone()
            if event and event['state']=='completed':
                rows = conn.execute('SELECT receipt_json FROM wanderer_commands WHERE turn_id=? ORDER BY created_at,command_id',
                                     (event['turn_id'],)).fetchall()
                return {'status':'ok','ai_calls':0,'receipts':[decode(r['receipt_json'],{}) for r in rows], 'replayed':True}
            if event and event['state'] in {'failed','blocked','deferred','chain_limit'}:
                from .wanderer_daily_reflection_service import sync_event_session
                sync_event_session(conn,event)
                conn.commit()
                if event['state']=='failed':
                    repair = conn.execute("SELECT event_id,run_at FROM wanderer_wake_events WHERE source IN ('protocol_repair','model_retry') "
                        "AND wanderer_id=? AND chain_id=? AND parent_turn_id=? AND event_key=?",
                        (event['wanderer_id'],event['chain_id'],event['turn_id'],event['chain_id'])).fetchone()
                    if repair:
                        return {'status':'repair_pending','ai_calls':0,'receipts':[],
                                'callback_event_id':repair['event_id'],'callback_deferred':repair['run_at']>local_iso()}
                return {'status':'capped' if event['state']=='deferred' else event['state'],'ai_calls':0,'receipts':[]}
        return {"status": "queued", "ai_calls": 0, "receipts": []}
    heartbeat = asyncio.create_task(_heartbeat(factory, run))
    calls, receipts = 0, []
    try:
        from .wanderer_ai_service import generate_decision
        if run.get('resume_output'):
            decision = parse_decision(run['resume_output'])
        else:
            result = await generate_decision(factory, run, ai_caller=ai_caller)
            calls = int(result.get("ai_calls") or 0)
            if result["status"] != "ok":
                if result['status']=='failed':
                    return _model_failure(factory,run,result)
                _finish(factory, run, result["status"], error=result.get("error", ""), unlock_at=result.get("unlock_at"))
                return {**result, "receipts": []}
            try:
                decision = parse_decision(result["raw_text"])
            except ValueError as error:
                return _protocol_failure(factory, run, result['raw_text'], error, calls)
        with connection(factory) as conn:
            assert_turn_authority(conn, **_authority(run))
            conn.execute("UPDATE wanderer_turns SET state='executing',output_json=?,updated_at=? WHERE turn_id=?",
                         (packed(decision), local_iso(), run["turn_id"]))
            conn.commit()
        done, result_values = {}, {}
        for command in decision["commands"]:
            if any(done.get(dep) in {'submitted','waiting_dependency'} for dep in command.get('depends_on',[])):
                receipt={'command_id':command['id'],'status':'waiting_dependency','error':'等待前置任务终态'}
            elif any(done.get(dep) != "succeeded" for dep in command.get("depends_on", [])):
                receipt = {"command_id": command["id"], "status": "dependency_failed", "error": "前置指令未成功"}
            else:
                try:
                    resolved={**command,'args':_resolve_results(command.get('args',{}),result_values)}
                    receipt = await execute_command(factory, run, resolved)
                except (ValueError,PermissionError) as exc:
                    receipt={'command_id':command['id'],'status':'denied' if isinstance(exc,PermissionError) else 'dependency_failed','error':str(exc)}
            if not receipt.get('operation_id') and receipt['status']!='waiting_dependency':
                receipt['operation_id']=str(uuid.uuid5(uuid.NAMESPACE_URL,f"wanderer:{run['turn_id']}:{command['id']}"))
                with connection(factory) as conn:
                    stamp=local_iso()
                    conn.execute("INSERT INTO wanderer_commands(operation_id,turn_id,command_id,capability,args_hash,command_json,state,receipt_json,created_at,updated_at) "
                                 "VALUES(?,?,?,?,?,?,'failed',?,?,?) ON CONFLICT(operation_id) DO NOTHING",
                                 (receipt['operation_id'],run['turn_id'],command['id'],command['capability'],
                                  hashlib.sha256(packed(command).encode()).hexdigest(),packed(command),packed(receipt),stamp,stamp))
                    conn.commit()
            done[command["id"]] = receipt["status"]
            result_values[command['id']]=receipt
            receipts.append(receipt)
            _absorb_receipt(run,receipt)
        if any(r['status'] in {'submitted','waiting_dependency'} for r in receipts):
            with connection(factory) as conn:
                assert_turn_authority(conn,**_authority(run))
                stamp=local_iso()
                conn.execute("UPDATE wanderer_turns SET state='waiting',updated_at=? WHERE turn_id=?",(stamp,run['turn_id']))
                conn.execute('UPDATE wanderer_wake_events SET run_at=?,updated_at=? WHERE event_id=?',
                             ((local_now()+timedelta(seconds=30)).isoformat(timespec='seconds'),stamp,event_id))
                conn.execute('UPDATE wanderer_runtime_leases SET lease_until=? WHERE wanderer_id=? AND turn_id=?',
                             (stamp,run['wanderer']['id'],run['turn_id']))
                conn.commit()
            return {'status':'submitted','ai_calls':calls,'turn_id':run['turn_id'],'receipts':receipts}
        collected = []
        chain_exhausted = (run['chain_turn_number'] >= MAX_CHAIN_TURNS or int(run['depth']) + 1 >= MAX_CHAIN_TURNS)
        if decision["callback"]["requested"] and not chain_exhausted:
            for i, item in enumerate(decision["callback"]["collect"]):
                receipt=await execute_command(factory, run, {**item, 'args':_resolve_results(item.get('args',{}),result_values), "id": f"collect_{i}"}, read_only=True)
                collected.append(receipt)
                _absorb_receipt(run,receipt)
        next_event = None
        from .wanderer_daily_reflection_service import session_for_run
        with connection(factory) as conn:
            reflection = session_for_run(conn, run)
        reflection_limit = bool(reflection and int(reflection['ai_calls']) >= 3)
        yielding = bool(decision['callback']['requested'] and int(run['depth']) >= MAX_INLINE_CALLBACKS)
        if decision["callback"]["requested"] and not reflection_limit and not chain_exhausted:
            evidence = list(_evidence(run))
            callback_scope = run['scope']
            for receipt in receipts + collected:
                value = receipt.get("result")
                if isinstance(value, dict) and isinstance(value.get("evidence"), dict):
                    evidence.append(value["evidence"])
                if receipt.get('scope') and receipt.get('status') in {'succeeded','observed','submitted'}:
                    callback_scope = _join_scopes(callback_scope, receipt['scope'])
            trigger = run['context'].get('trigger') or {key:value for key,value in run['context'].items()
                       if key not in {'receipts','collected','evidence','previous_event'}}
            trigger_event_id=run['context'].get('trigger_event_id') or run['event_id']
            if len(packed(trigger))>3000:
                trigger={'preview':packed(trigger)[:2000],'truncated':True,
                         'read_full':{'capability':'runtime.context','args':{'event_id':trigger_event_id,'limit':2000}}}
            with connection(factory) as conn:
                lease=conn.execute('SELECT * FROM wanderer_runtime_leases WHERE wanderer_id=?',(int(run['wanderer']['id']),)).fetchone()
                if not lease or lease['turn_id']!=run['turn_id'] or int(lease['fencing_token'])!=int(run['fencing_token']):
                    raise PermissionError('租约已交给新的执行器，旧运行不能追加回调')
                next_event = _enqueue_continuation(conn, run, "callback", run["turn_id"],
                    {"scope": callback_scope, "receipts": [_callback_receipt(r) for r in receipts],
                     "collected": [_callback_receipt(r) for r in collected],
                     "evidence": list({packed(item):item for item in evidence}.values()),
                     "trigger":trigger,"trigger_event_id":trigger_event_id,
                     "previous_event": {"source": run["source"], "event_key": run["event_key"]}},
                    run_at=(local_now()+timedelta(seconds=30)).isoformat(timespec='seconds') if yielding else None)
                conn.commit()
        _finish(factory, run, "completed")
        try:
            with connection(factory) as conn:
                schedule_memory_maintenance(conn, run["wanderer"])
                conn.commit()
        except Exception as exc:  # noqa: BLE001 - scheduling must not fail a finished turn
            print(f"[WANDERER] memory maintenance scheduling failed: {type(exc).__name__}: {exc}")
        return {"status": "ok", "turn_id": run["turn_id"], "ai_calls": calls, "receipts": receipts,
                "callback_event_id": next_event["event_id"] if next_event else None,
                "reflection_callback_limit_reached": bool(reflection_limit and decision['callback']['requested']),
                "chain_limit_reached": bool(decision['callback']['requested'] and not reflection_limit and not next_event),
                "callback_deferred": bool(yielding and next_event)}
    except Exception as exc:
        _finish(factory, run, "failed", error=str(exc))
        return {"status": "failed", "turn_id": run["turn_id"], "ai_calls": calls,
                "receipts": receipts, "error": str(exc)[:500]}
    finally:
        heartbeat.cancel()
        try:
            await heartbeat
        except asyncio.CancelledError:
            pass


async def _await_owned_turn(work: asyncio.Task) -> dict:
    """Settle the current decision before propagating caller cancellation.

    A timer/HTTP deadline must not abandon an already charged model request or
    an accepted command. Keep this turn's lease heartbeat alive until its bounded
    model call and command receipts settle. Only this turn is owned: after a
    cancellation, any persisted continuation stays queued for the wake worker.
    """
    cancelled = False
    while not work.done():
        try:
            # Cancelling wait() does not cancel its task. Repeated cancellation
            # must not release the concurrency slot or leave work unobserved.
            await asyncio.wait((work,))
        except asyncio.CancelledError:
            cancelled = True
    try:
        result = work.result()
    except Exception as exc:
        if cancelled:
            print(f"[WANDERER] cancelled turn ended with {type(exc).__name__}")
            raise asyncio.CancelledError from exc
        raise
    if cancelled:
        raise asyncio.CancelledError
    return result


async def wake_wanderer(conn_factory, wanderer_id: int, *, source: str, event_key: str,
                        context: dict | None = None, ai_caller=None, force: bool = False, initial_depth: int = 0) -> dict:
    global _SLOTS, _SLOT_LOOP
    from .wanderer_settings_service import is_wanderer_runtime_enabled
    with connection(conn_factory) as conn:
        event = enqueue_wake_event(conn, wanderer_id, source, event_key, context, depth=initial_depth)
        conn.commit()
        if not force and (not runtime_enabled(conn) or not is_wanderer_runtime_enabled(conn)):
            return {"status": "disabled", "ai_calls": 0, "receipts": []}
    loop = asyncio.get_running_loop()
    if _SLOT_LOOP is not loop:
        _SLOTS, _SLOT_LOOP = asyncio.Semaphore(2), loop
    total, rounds, last = 0, [], None
    async with _SLOTS:
        eid = event["event_id"]
        for _ in range(MAX_INLINE_CALLBACKS + 1):
            work = asyncio.create_task(_process(conn_factory, eid, ai_caller=ai_caller))
            last = await _await_owned_turn(work)
            total += int(last.get("ai_calls") or 0)
            rounds.append(last)
            eid = last.get("callback_event_id")
            if not eid or last.get('callback_deferred'):
                break
    return {**(last or {}), "ai_calls": total, "rounds": rounds,
            "receipts": [receipt for item in rounds for receipt in item.get("receipts", [])]}


STALE_DEFERRED_CLEANUP_KEY = "wanderer_stale_deferred_cleanup_v1"
_TTL_EXPIRABLE_DEFERRED_SOURCES = ("blog_reply", "model_retry", "callback", "todo", "context")


def expire_stale_wake_events(conn: Any, *, now=None, include_public_maintenance: bool = False) -> int:
    """Expire stale non-DM wake events and sync affected reflection sessions."""
    ensure_wanderer_runtime_schema(conn)
    now_dt = now if now is not None else local_now()
    now_iso = now_dt.isoformat(timespec="seconds")
    today = now_dt.date().isoformat()
    cutoff_24h = (now_dt - timedelta(hours=24)).isoformat(timespec="seconds")
    cutoff_48h = (now_dt - timedelta(hours=48)).isoformat(timespec="seconds")

    # 1. Obsolete timers from earlier days complete cleanly.
    conn.execute(
        "UPDATE wanderer_wake_events SET state='completed',updated_at=? "
        "WHERE source='timer' AND state IN ('pending','deferred') AND created_at<?",
        (now_iso, today),
    )

    expired_rows: list[dict[str, Any]] = []
    # 2. Stale memory_maintenance (>24h, or legacy public-scope during startup cleanup).
    maint_rows = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM wanderer_wake_events WHERE source=? AND state IN ('pending','deferred')",
            (MEMORY_MAINTENANCE_SOURCE,),
        ).fetchall()
    ]
    for row in maint_rows:
        is_stale = str(row.get("created_at") or "") < cutoff_24h or str(row.get("updated_at") or "") < cutoff_24h
        is_legacy_public = include_public_maintenance and scope_for_context(decode(row.get("context_json"), {})).get("kind") != "private"
        if is_stale or is_legacy_public:
            expired_rows.append(row)

    # 3. Stale non-human-DM events older than 48h (never auto-expire unread inbox/group_message).
    # Check created_at as well as deferred updated_at so midnight thaws cannot keep weeks-old
    # backlog alive forever.
    marks = ",".join("?" for _ in _TTL_EXPIRABLE_DEFERRED_SOURCES)
    deferred_rows = [
        dict(r)
        for r in conn.execute(
            f"SELECT * FROM wanderer_wake_events WHERE source IN ({marks}) "
            "AND ((state IN ('pending','deferred') AND created_at<?) OR (state='deferred' AND updated_at<?))",
            (*_TTL_EXPIRABLE_DEFERRED_SOURCES, cutoff_48h, cutoff_48h),
        ).fetchall()
    ]
    expired_rows.extend(deferred_rows)

    if not expired_rows:
        return 0
    from .wanderer_daily_reflection_service import sync_event_session
    count = 0
    for row in expired_rows:
        cur = conn.execute(
            "UPDATE wanderer_wake_events SET state='expired',updated_at=? WHERE event_id=? AND state IN ('pending','deferred')",
            (now_iso, row["event_id"]),
        )
        if int(cur.rowcount or 0) == 1:
            count += 1
            if row.get("source") in {"callback", "model_retry", "reflection"}:
                try:
                    sync_event_session(conn, {**row, "state": "expired"})
                except PermissionError:
                    # Orphaned/pre-upgrade callback with incomplete lineage: still close
                    # any matching reflection session that has no remaining active events.
                    sess = conn.execute(
                        "SELECT reflection_date FROM wanderer_reflection_sessions "
                        "WHERE wanderer_id=? AND chain_id=? AND status IN ('pending','running')",
                        (row["wanderer_id"], row["chain_id"]),
                    ).fetchone()
                    if sess is not None:
                        still_active = conn.execute(
                            "SELECT 1 FROM wanderer_wake_events WHERE wanderer_id=? AND chain_id=? "
                            "AND state IN ('pending','processing','deferred') LIMIT 1",
                            (row["wanderer_id"], row["chain_id"]),
                        ).fetchone()
                        if still_active is None:
                            conn.execute(
                                "UPDATE wanderer_reflection_sessions SET status='partial',updated_at=?,closed_at=? "
                                "WHERE wanderer_id=? AND reflection_date=?",
                                (now_iso, now_iso, row["wanderer_id"], sess["reflection_date"]),
                            )
    return count


def cleanup_stale_deferred_wake_events(conn: Any) -> int:
    """One-time startup migration cleanup of historical public maintenance & stale deferred backlog."""
    from ..db.schema_wanderer_world import ensure_wanderer_world_schema
    ensure_wanderer_world_schema(conn)
    if conn.execute(
        "SELECT 1 FROM wanderer_world_schema WHERE key=?",
        (STALE_DEFERRED_CLEANUP_KEY,),
    ).fetchone():
        return 0
    cleaned = expire_stale_wake_events(conn, include_public_maintenance=True)
    conn.execute(
        "INSERT INTO wanderer_world_schema(key,value) VALUES(?,'done') ON CONFLICT(key) DO NOTHING",
        (STALE_DEFERRED_CLEANUP_KEY,),
    )
    return cleaned


def _wake_priority(source: str) -> int:
    if source in {"inbox", "group_message", "blog_reply"}:
        return 0
    if source == "reflection":
        return 1
    if source in {"protocol_repair", "model_retry", "callback"}:
        return 2
    if source == MEMORY_MAINTENANCE_SOURCE:
        return 4
    return 3


async def drain_wake_events(conn_factory=None, *, ai_caller=None, limit: int = 20) -> dict:
    from .wanderer_cost_service import proactive_budget_available, reclaim_expired_cost_reservations
    with connection(conn_factory) as conn:
        ensure_wanderer_runtime_schema(conn)
        reclaim_expired_cost_reservations(conn)
        from .wanderer_group_runtime_service import recover_group_events
        recover_group_events(conn, limit=100)
        protocol_repairs = recover_protocol_failures(conn)
        now_dt = local_now()
        now_iso = now_dt.isoformat(timespec="seconds")
        today = now_dt.date().isoformat()
        expire_stale_wake_events(conn, now=now_dt)
        # Thaw deferred events whose day rolled over OR whose pacing unlock_at arrived.
        conn.execute(
            "UPDATE wanderer_wake_events "
            "SET state='pending',turn_id=NULL,"
            "run_at=CASE WHEN run_at>? THEN ? ELSE run_at END,"
            "updated_at=? "
            "WHERE state='deferred' AND (updated_at<? OR run_at<=?)",
            (now_iso, now_iso, now_iso, today, now_iso),
        )
        proactive_ok, _proactive_reason = proactive_budget_available(conn, now=now_dt)
        pool_filter = ""
        if not proactive_ok:
            # Zero-garbage-turn pre-claim filter: when proactive pacing/budget is full,
            # claim only interactive, reflection, and continuations whose root is one of them.
            pool_filter = (
                " AND (e.source IN ('inbox','group_message','blog_reply','reflection') "
                "OR (e.source IN ('callback','protocol_repair','model_retry') AND EXISTS ("
                "SELECT 1 FROM wanderer_wake_events root "
                "WHERE root.event_id = e.chain_id AND root.source IN ('inbox','group_message','blog_reply','reflection'))))"
            )
        max_pick = max(1, min(100, int(limit)))
        fetch_limit = max(max_pick * 4, 60)
        prio_expr = (
            "CASE "
            "WHEN e.source IN ('inbox','group_message','blog_reply') THEN 0 "
            "WHEN e.source = 'reflection' THEN 1 "
            "WHEN e.source IN ('protocol_repair','model_retry','callback') THEN 2 "
            "WHEN e.source = 'memory_maintenance' THEN 4 "
            "ELSE 3 END"
        )
        candidates = [
            dict(row)
            for row in conn.execute(
                "SELECT * FROM ("
                f"SELECT e.*, {prio_expr} AS _prio, "
                f"ROW_NUMBER() OVER (PARTITION BY e.wanderer_id ORDER BY {prio_expr} ASC, e.run_at ASC, e.event_id ASC) AS _rn "
                "FROM wanderer_wake_events e "
                "LEFT JOIN wanderer_runtime_leases l ON l.wanderer_id=e.wanderer_id "
                "WHERE (e.state='pending' OR (e.state='processing' AND l.lease_until<=?)) "
                f"AND e.run_at<=?{pool_filter}"
                ") ranked ORDER BY _rn ASC, _prio ASC, run_at ASC, event_id ASC LIMIT ?",
                (now_iso, now_iso, fetch_limit),
            ).fetchall()
        ]
        # Round-robin fairness guard: pass 1 gives at most 1 event per wanderer;
        # subsequent passes only fill unused batch slots when fewer than max_pick
        # distinct wanderers have ready work, while memory_maintenance stays <= 2.
        rows: list[dict[str, Any]] = []
        picked_ids: set[str] = set()
        maint_count = 0
        remaining = list(candidates)
        while remaining and len(rows) < max_pick:
            seen_this_pass: set[int] = set()
            next_remaining: list[dict[str, Any]] = []
            progressed = False
            for row in remaining:
                if row["event_id"] in picked_ids:
                    continue
                wid = int(row["wanderer_id"])
                if wid in seen_this_pass:
                    next_remaining.append(row)
                    continue
                if row["source"] == MEMORY_MAINTENANCE_SOURCE:
                    if maint_count >= 2:
                        continue
                    maint_count += 1
                seen_this_pass.add(wid)
                picked_ids.add(row["event_id"])
                rows.append(row)
                progressed = True
                if len(rows) >= max_pick:
                    break
            if not progressed:
                break
            remaining = next_remaining
        conn.commit()
    results = []
    for row in rows:
        results.append(await wake_wanderer(conn_factory, row["wanderer_id"], source=row["source"],
                       event_key=row["event_key"], context=decode(row["context_json"], {}), ai_caller=ai_caller))
    return {"processed": len(results), "ai_calls": sum(x.get("ai_calls",0) for x in results), "results": results,
            "protocol_repairs_created":protocol_repairs}


async def handle_wake_events(task: dict) -> str:
    result=await drain_wake_events(limit=12)
    return f"wanderer events: processed={result['processed']} ai_calls={result['ai_calls']}"
