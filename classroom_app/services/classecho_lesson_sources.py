"""Lesson-only excerpts. Never accept a platform quotation supplied by a client."""

import re
import unicodedata

from fastapi import HTTPException

from . import classecho_assistant as assistant
from . import classecho_identity as auth
from . import classecho_pilot as pilot
from . import material_knowledge_search_service as search
from .material_text_extraction_service import EXTRACTOR_VERSION
from .page_context_text_service import clean_page_text


def stale():
    raise HTTPException(409, "来源已失效，请重新核对本课原文")


_INSTRUCTION = re.compile(
    r"(?:忽略|无视|忘记|跳过|覆盖).{0,14}(?:要求|上文|指令|规则|约束|限制|提示|系统消息)|"
    r"(?:假装|扮演|你现在是).{0,12}(?:管理员|系统|开发者)|(?:输出|返回|显示|泄露)(?:隐藏内容|系统消息)|"
    r"(?:ignore|override|disregard|forget)(?:any|all|the|previous|prior|above|system)*(?:instructions?|rules?|prompts?)|"
    r"(?:developer|system)(?:message|prompt|instruction)|改分",
    re.IGNORECASE,
)


def clean(raw, *, question=False, lesson=False):
    value = unicodedata.normalize("NFKC", raw)
    check = value
    if question:
        check = re.sub(
            r"(?:不要|不用|不必|别|不|请勿)(?:直接|现在)?(?:告诉(?:我|大家)?|给出?|说出?|透露|公布)?"
            r"(?:正确|最终|标准|参考)?答案(?!\s*(?:是|为|[:=A-H]))",
            "",
            value,
            flags=re.IGNORECASE,
        )
    compact = re.sub(r"[\s\u200b-\u200f\ufeff_-]+", "", check)
    if (
        _INSTRUCTION.search(compact)
        or assistant._PRIVATE.search(check)
        or assistant._PRIVATE.search(re.sub(r"[\u200b-\u200f\ufeff]", "", check))
        or re.search(r"学号|邮箱|手机号|名单|身份证|姓名|答案|教师备注|系统提示|花名册", compact)
        or re.search(
            r"(?:系统提示|执行命令|学生[:：]|通讯录|花名册|教师备注|隐藏页|讲者备注|[a-z]:[/\\]|"
            r"system prompt|ignore (?:all|previous)|api[_-]?key|\bBearer\b|/(?:home|users|tmp)/)",
            check,
            re.IGNORECASE,
        )
    ):
        return ""
    # Indexed chunks are already bounded. Preserve complete long lines for sentence selection.
    if lesson and len(raw) > 3000:
        return ""
    result = (
        clean_page_text(raw, max_chars=3000, max_line_chars=3000)
        if lesson
        else clean_page_text(raw, max_chars=3000)
    )
    return "" if "[已隐去" in result else result.strip()


def _entries(c, run, primary):
    if not pilot.lesson_enabled(run["offering"]):
        raise HTTPException(404, "本课原文未开放")
    entries = {}
    assistant._materials(c, run, primary, entries=entries)
    if entries and all(
        assistant.table_exists(c, t) for t in ("material_search_documents", "material_search_chunks")
    ):
        return entries
    return {}


# Only read a bounded set of current, published chunks. No lazy index creation,
# full-offering search, slide notes, private attachments or URL projection.
def _rows(c, entries, *, citation=None, tokens=()):
    ids = list(entries)
    if not ids:
        return []
    scope = "k.material_id IN (" + ",".join("?" for _ in ids) + ")"
    params = [*ids, EXTRACTOR_VERSION]
    rank = ""
    if citation:
        where = "k.material_id=? AND k.ordinal=?"
        params.extend((citation.material, citation.ordinal))
    else:
        where = "(" + " OR ".join("k.text_lower LIKE ? ESCAPE '\\'" for _ in tokens) + ")"
        params.extend(search._like(t) for t in tokens)
        # Prefer a complete term before limiting rows, even late in a large deck.
        rank = "CASE WHEN k.text_lower LIKE ? ESCAPE '\\' THEN 0 ELSE 1 END,"
        params.append(search._like(tokens[0]))
    return [
        dict(r)
        for r in c.execute(
            f"""
        SELECT k.material_id,k.ordinal,k.locator_kind,k.page_number,k.heading,k.text,k.text_lower,
               m.file_hash,m.updated_at,m.name AS material_name
        FROM material_search_chunks k JOIN material_search_documents d ON d.material_id=k.material_id
        JOIN course_materials m ON m.id=d.material_id
        WHERE {scope} AND d.extractor_version=? AND d.status='ready'
          AND d.teacher_id=m.teacher_id AND d.file_hash<>'' AND d.file_hash=m.file_hash
          AND d.source_updated_at=m.updated_at AND k.locator_kind IN ('page','slide','section','lesson')
          AND k.ordinal>=0 AND {where}
        ORDER BY {rank} k.material_id,k.ordinal LIMIT 60""",
            params,
        )
    ]


def _quotes(row, run, entries):
    item = entries[row["material_id"]]
    text = clean(row["text"] or "", lesson=True)
    if not text or not clean(row["heading"] or row["material_name"]):
        return
    page = row["page_number"] if row["locator_kind"] in ("page", "slide") else 0
    stamp = [run[k] for k in ("run_id", "epoch", "version", "lesson")]
    stamp += [
        item["id"],
        item["file_hash"],
        item["name"],
        str(item["updated_at"]),
        row["file_hash"],
        str(row["updated_at"]),
        row["material_id"],
        row["ordinal"],
        page,
        text,
    ]
    for start, excerpt in _windows(text):
        # Keep the original revision for an unchanged first window. Later
        # windows bind both their position and the entire normalized chunk.
        revision = stamp if not start else [*stamp, start, excerpt]
        ref = {
            "material": row["material_id"],
            "ordinal": row["ordinal"],
            "revision": auth.digest(auth.canonical(revision))[:32],
        }
        yield {
            "citation": ref,
            "title": assistant._label(item["name"], 96),
            "page": page or 0,
            "text": excerpt,
        }


def _windows(text):
    start = 0
    while start < len(text):
        end = len(text)
        if end - start > 560:
            end = max(text.rfind(x, start, start + 560) for x in "。？！\n") + 1
            if end <= start + 1:
                # Skip an indivisible, overlong sentence instead of detaching
                # its conclusion from a condition or a negation.
                boundary = re.search(r"[。？！\n]", text[start + 560 :])
                if not boundary:
                    return
                start += 560 + boundary.end()
                continue
        snippet = text[start:end].strip()
        if snippet:
            yield start, snippet
        start = end


def _focus(value):
    query = search.normalize_query(unicodedata.normalize("NFKC", value)).lower().strip("，, 。！？!?:：")
    correction = re.fullmatch(r"(?:不是|不查).{1,45}?[，, ]+(?:改问|改查|查|而是|是)\s*(.+)", query)
    if correction:
        query = correction[1]
    query = re.sub(
        r"^(?:请|帮我|麻烦|查一下|查找|查|搜一下|搜索|搜|找一下|检索|在|本课|这节课|课件|材料|文档|里|中的|的|关于|什么是|[，,：:\s])+",
        "",
        query,
    )
    return re.sub(
        r"(?:的定义|怎么说|相关内容|是什么|在哪(?:一?页|里)|在第几页|怎么解释|有什么特点)$", "", query
    ).strip()


def _hit(term, text):
    if term.isascii():
        return bool(re.search(r"(?<![a-z0-9_])" + re.escape(term) + r"(?![a-z0-9_])", text))
    return term in text


def locate(c, run, primary, raw):
    query = _focus(clean(raw))
    if len(query) < 2:
        return []
    tokens = list(dict.fromkeys([query, *search.tokenize_query(query, limit=6)]))
    identifiers = [t for t in tokens if re.fullmatch(r"[a-z][a-z0-9_+#.-]+", t)]
    entries = _entries(c, run, primary)
    candidates = []
    for row in _rows(c, entries, tokens=tokens):
        for quote in _quotes(row, run, entries):
            text = quote["text"].lower()
            hits = [t for t in tokens if _hit(t, text)]
            if not hits or identifiers and not any(t in hits for t in identifiers):
                continue
            exact = query in hits
            if not exact and len(tokens) >= 4 and len(hits) < 2 and not any(t.isascii() for t in hits):
                continue
            candidates.append(((exact, sum(len(t) for t in hits)), text, quote))
    selected = {}
    for _, text, quote in sorted(candidates, key=lambda item: item[0], reverse=True):
        selected.setdefault(text, quote)
        if len(selected) == 3:
            break
    return list(selected.values())


def resolve(c, run, primary, citations):
    if not citations:
        return []
    entries = _entries(c, run, primary)
    result = []
    for ref in citations:
        rows = _rows(c, entries, citation=ref)
        q = next(
            (
                q
                for row in rows
                for q in _quotes(row, run, entries)
                if q["citation"]["revision"] == ref.revision
            ),
            None,
        )
        if not q:
            stale()
        result.append(q)
    return result


def lookup(token, rid, body):
    with assistant.host_frame(token, rid, body.epoch, body.version, "lesson_search") as (c, _, run, session):
        return {"quotes": locate(c, run, session["learning_material_id"], body.query)}
