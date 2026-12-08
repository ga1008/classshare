"""Prepare blinded, redacted reading material for an offline expression-quality trial.

Use inside an authorized read-only inspection. The caller supplies a fresh secret
for pseudonyms. Only the blind export contains excerpts and it is temporary.
No login impersonation, scoring, database updates or network calls happen here.
"""
from __future__ import annotations

from collections import Counter, defaultdict
import argparse
from contextlib import ExitStack
import hashlib
import hmac
import html
import json
import math
import re
from pathlib import Path
import secrets
import unicodedata

from classroom_app.db.schema_interaction_expression import EXPRESSION_MODEL_VERSION
from classroom_app.services import interaction_expression_facts as facts
from classroom_app.services.offering_membership_service import offering_student_where


def alias(secret: bytes, prefix: str, *parts) -> str:
    data = json.dumps([prefix, *parts], ensure_ascii=False, separators=(',', ':')).encode()
    return prefix + '-' + hmac.new(secret, data, hashlib.sha256).hexdigest()[:20]


def normalize(text):
    return ''.join(c for c in unicodedata.normalize('NFKC', text).casefold() if c.isalnum())


def equivalent_text(text):
    # Operators and case can reverse the meaning of a student's expression.
    return ' '.join(unicodedata.normalize('NFKC', text).split())


def redactor(names, secret):
    known = sorted({s for s in names if s and len(s) > 1}, key=lambda s: (-len(s), s))
    roster = re.compile('|'.join(map(re.escape, known))) if known else None
    def redact(value):
        value = html.unescape(str(value or ''))
        value = re.sub(r'<(?:br|p|div)(?:\s[^>]*)?/?>', '\n', value, flags=re.I)
        value = re.sub(r'</?(?:a|span|p|div|img|video|audio|font|br|em|b|strong|i|pre|code|blockquote)(?:\s[^>]*)?/?>', '', value, flags=re.I)
        value = re.sub(r'data:[^\s>]+|https?://[^\s<>"）】]+|[\w.+-]+@[\w.-]+\.[a-zA-Z]{2,}', '[链接或联系方式]', value, flags=re.I)
        value = re.sub(r'(?i)\b(?:[A-Z]:[\\/]|/(?:Users|home)/)[^\s，。；;]+', '[个人路径]', value)
        value = re.sub(r'(?i)@(?:\[[^\]]+\]|[^\s@，。,:：；;!?！？]+)|\b[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\b', '[标识]', value)
        value = re.sub(r'(?i)(?:密[码钥]|令牌|password|token|secret|api[_-]?key)\s*[:=：]\s*\S+', '[凭据已隐藏]', value)
        def host(match):
            return '[设备' + alias(secret, 'H', match.group().casefold())[2:8] + ']'
        def address(match):
            return '[地址' + alias(secret, 'A', match.group().casefold())[2:8] + ']'
        value = re.sub(r'(?i)\b(?:[0-9a-f]{2}[:-]){5}[0-9a-f]{2}\b', address, value)
        value = re.sub(r'(?<![\d.])\d{1,3}(?:\.\d{1,3}){3}(?![\d.])', address, value)
        value = re.sub(r'(?i)(?<![\w:])(?:[\da-f]{1,4}:){1,7}:?[\da-f:]+(?:%\w+)?', address, value)
        value = re.sub(r'(?ai)(?<![a-z0-9])(?:[LB]\d{1,4}(?:[-_][a-z\d]{1,16})+[-_]*|(?:desktop|laptop|pc|win|host|computer)[-_][a-z\d_-]+)', host, value)
        value = re.sub(r'(?i)((?:验收)?口令|主机名|Host Name)(?:[\s.。：:=]+)([a-z\d_-]+)', r'\1 [已隐藏]', value)
        value = re.sub(r'(?:\d[ -]?){7,}\d|\b[A-Za-z0-9+/=_-]{28,}\b', '[标识]', value)
        if roster:
            value = roster.sub('[称呼]', value)
        return ' '.join(value.split())
    return redact


def snippets(texts, *, limit=500, turns=12):
    unique = list(dict.fromkeys(v for v in texts if v))
    truncated = len(unique) > turns or any(len(v) > limit for v in unique)
    if len(unique) > turns:
        unique = [unique[round(i * (len(unique)-1)/(turns-1))] for i in range(turns)]
    return [v if len(v) <= limit else v[:limit*2//3] + ' […] ' + v[-limit//3:] for v in unique], truncated


def ai_overlap(conn, offering, works, sanitize, secret):
    """Only disclose positions and match types. Similar wording alone does not establish authorship."""
    source = conn.execute("""SELECT a.created_at, question->>'text' AS question
        FROM assignments a JOIN exam_papers p ON p.id=a.exam_paper_id
        CROSS JOIN LATERAL jsonb_array_elements(COALESCE(p.questions_json::jsonb->'pages','[]'::jsonb)) page
        CROSS JOIN LATERAL jsonb_array_elements(COALESCE(page->'questions','[]'::jsonb)) question
        WHERE a.class_offering_id=? AND a.status IN ('published','closed')""", (offering,))
    stems = {(facts._day(r['created_at']), normalize(r['question'] or '')) for r in source}
    authored = defaultdict(set)
    turns = []
    for work in works:
        if work['kind'] not in ('legacy_ai','workspace_ai'):
            continue
        eid = alias(secret, 'E', offering, work['author'])
        wid = alias(secret, 'W', eid, work['occasion'])
        seen = set()
        for text in work['texts']:
            visible = sanitize(text)
            if visible in seen:
                continue
            seen.add(visible)
            # Compare exact long strings and, for option-form questions, the stem
            # before A. Labels only assert matching wording; no model score is set.
            whole = normalize(text)
            parts = re.split(r'(?m)(?:^|\s)[AaＡ][.．、)）:：]\s*', text, maxsplit=1)
            choice = normalize(parts[0]) if len(parts)>1 else ''
            keys = {('same_message_other_learner',whole), ('same_choice_stem_other_learner',choice)}
            keys = {(k,v) for k,v in keys if len(v)>=15}
            for k in keys:
                authored[k].add(eid)
            turns.append((wid, len(seen), whole, work['occasion'][-1], keys))
    matches=[]
    for wid, i, whole, day, keys in turns:
        reasons={k for k,v in keys if len(authored[(k,v)])>1}
        if any(created and day and created<=day and len(stem)>=12 and stem in whole for created,stem in stems):
            reasons.add('same_offering_assigned_question_stem')
        if reasons:
            matches.append({'work_id':wid,'student_turn':i,'matches':sorted(reasons)})
    return matches


def course_sources(conn, offering, students):
    """Use the published projection's joins and group-day classification."""
    marks = ','.join('?' for _ in students)
    guard = 'AND NOT EXISTS (SELECT 1 FROM wanderer_agents w WHERE w.student_id=s.id)'
    def read(template, args, extra=''):
        query = template.format(ids=marks, agent_guard=guard)
        return list(conn.execute(query + extra, (offering, *args)))
    works = {}
    def put(kind, source_id, occasion, family, author, text, context=None):
        work = works.setdefault((kind, source_id, author), {
            'author': author, 'kind': kind, 'occasion': occasion, 'family': family,
            'texts': [], 'context': []})
        work['texts'].append(text)
        if context:
            work['context'].append(context)
    for query in (facts._LEGACY_AI, facts._WORKSPACE_AI):
        for row in read(query, students, ' ORDER BY stamp, m.id'):
            body = str(row['body'] or '').strip()
            if not facts._has_text(body) or body in facts._GENERATED_AI_PROMPTS:
                continue
            key = [row['kind'], row['work_id'], facts._day(row['stamp'])]
            put(row['kind'], tuple(key), key, key[:-1], int(row['author']), body)

    rows = read(facts._GROUP, students, ' ORDER BY g.id, m.created_at, m.id')
    admissible = {(author, key[1], day): kind for author, key, kind, day, ok in facts._group_works(rows, students) if ok}
    last = {}
    recent_peer = {}
    for row in rows:
        author, group, day = int(row['author']), row['work_id'], facts._day(row['stamp'])
        body = str(row['body'] or '').strip()
        if not facts._has_text(body):
            continue
        pair = (group, day)
        previous = last.get(pair)
        if previous and author != previous[0]:
            recent_peer[(author, *pair)] = previous[1]
        kind = admissible.get((author, group, day))
        if kind:
            occasion = ['group', group, day]
            family = ['assignment', row['assignment_id']] if kind == 'group_task_discussion' else ['group', group]
            put(kind, pair, occasion, family, author, body, recent_peer.get((author, *pair)))
        last[pair] = (author, body)

    query = facts._DISCUSSION.replace('m.message AS body,', 'm.message AS body, q.message AS original, q.quote_message_id AS parent,')
    for row in read(query, [str(v) for v in students], ' ORDER BY m.logged_at, m.id'):
        body = str(row['body'] or '').strip()
        if row['kind'] == 'discussion_reply' and facts._has_text(body):
            put(row['kind'], row['work_id'], ['reply', row['work_id']],
                ['reply', row['parent'] or row['work_id']], int(row['author']), body, row['original'])
    return list(works.values())


def extract(conn, secret, *, cohort=None):
    if len(secret) < 32:
        raise ValueError('Use at least 32 random bytes for trial-specific pseudonyms')
    view = conn.execute("""SELECT current_setting('transaction_read_only') AS ro,
        current_setting('transaction_isolation') AS iso, now() AS observed""").fetchone()
    if view['ro'] != 'on' or view['iso'] != 'repeatable read':
        raise RuntimeError('A repeatable-read, read-only PostgreSQL transaction is required')
    rows = list(conn.execute(f"""SELECT o.id AS offering, c.name AS course, s.id AS student,
        x.teacher_json, p.metrics_json FROM class_offerings o JOIN courses c ON c.id=o.course_id
        JOIN students s ON {offering_student_where()} LEFT JOIN interaction_expression_snapshots x ON
        x.class_offering_id=o.id AND x.student_id=s.id AND x.model_version=?
        LEFT JOIN learning_progress_snapshots p ON p.class_offering_id=o.id AND p.student_id=s.id
        WHERE coalesce(s.enrollment_status,'active')='active' AND lower(coalesce(s.control_mode,'human'))<>'ai'
        AND NOT EXISTS(SELECT 1 FROM wanderer_agents w WHERE w.student_id=s.id) ORDER BY o.id,s.id""",
        (EXPRESSION_MODEL_VERSION,)))
    sanitize = redactor([row['name'] for row in conn.execute('SELECT name FROM students UNION SELECT name FROM teachers')], secret)
    courses = defaultdict(dict)
    expression_enrollments = 0
    indexed, identity, blind, expanded, overlap = [], [], [], [], []
    for row in rows:
        if not row['teacher_json']:
            raise ValueError('Unpublished enrollment encountered; wait for source reconciliation')
        fact = json.loads(row['teacher_json'])['facts']
        if fact['expression_count']:
            expression_enrollments += 1
            if cohort is not None and alias(secret, 'E', row['offering'], row['student']) not in cohort:
                continue
            courses[row['offering']][row['student']] = (row, fact)
    channels = {'legacy_ai':'ai','workspace_ai':'ai','group_task_discussion':'group',
                'group_exchange':'group','discussion_reply':'reply'}
    for oid, roster in courses.items():
        entries = course_sources(conn, oid, list(roster))
        overlap.extend(ai_overlap(conn,oid,entries,sanitize,secret))
        counts = defaultdict(Counter)
        for item in entries:
            author, kind = item['author'], item['kind']
            counts[author][kind] += 1
            eid = alias(secret, 'E', oid, author)
            wid = alias(secret, 'W', eid, item['occasion'])
            # Hash the source's normalized content in process, never the abbreviated excerpts.
            original = sorted(set(filter(None, map(equivalent_text, item['texts']))))
            student_texts = [sanitize(t) for t in item['texts']]
            context_texts = [sanitize(t) for t in item['context']]
            texts, shortened = snippets(student_texts)
            context, ctx_short = snippets(context_texts, limit=275, turns=4)
            blind.append({'work_id':wid,'channel':channels[kind],'course_topic':roster[author][0]['course'],'student_texts':texts,
                          'context_texts':context,'truncated':shortened or ctx_short})
            if shortened or ctx_short:
                expanded.append(dict(blind[-1], student_texts=list(dict.fromkeys(student_texts)),
                                     context_texts=list(dict.fromkeys(context_texts)), truncated=False))
            identity.append({'work_id':wid,'enrollment_id':eid,'channel':channels[kind],
                'occasion_id':alias(secret,'O',oid,item['occasion']), 'family_id':alias(secret,'F',oid,item['family']),
                'text_equivalence':alias(secret,'T',eid,original),
                'message_equivalences':[alias(secret,'M',eid,t) for t in original]})
        for student,(row,fact) in roster.items():
            expected = Counter({k:v for k,v in fact['expression_source_counts'].items() if v})
            if expected != counts[student] or sum(expected.values()) != fact['expression_count']:
                raise ValueError(f'Business works differ from published snapshot in offering {oid}')
            raw = json.loads(row['metrics_json'] or '{}').get('interactions',{}).get('interaction_ratio')
            value = float(raw) if raw is not None else None
            score = round(100*value) if value is not None and math.isfinite(value) and 0<=value<=1 else None
            indexed.append({'enrollment_id':alias(secret, 'E', oid, student),'course_id':oid,'course_name':row['course'],
                            'old_score':score,'published_count':sum(expected.values())})
    if len({w['work_id'] for w in identity}) != len(identity):
        raise RuntimeError('Duplicate review alias')
    if cohort is not None and {r['enrollment_id'] for r in indexed} != set(cohort):
        raise ValueError('Some locked enrollments no longer have a published sample')
    return {'blind':sorted(blind, key=lambda v:v['work_id']),
            'expanded':sorted(expanded,key=lambda v:v['work_id']),
            'ai_source_overlap':sorted(overlap,key=lambda v:(v['work_id'],v['student_turn'])),
            'index':{'enrollments':sorted(indexed,key=lambda v:v['enrollment_id']),
                     'works':sorted(identity,key=lambda v:v['work_id']),
                     'metadata':{'observed':str(view['observed']),'isolation':view['iso'],'read_only':view['ro'],
                                 'active_enrollments':len(rows),'all_expression_enrollments':expression_enrollments,
                                 'excluded_later_enrollments':expression_enrollments-len(indexed),
                                 'projection':EXPRESSION_MODEL_VERSION}}}


def run_readonly(secret, *, cohort=None):
    """Open a fresh unpooled connection. Read-only applies at connection startup."""
    import psycopg
    from classroom_app import config
    from classroom_app.db.postgres import LanSharePostgresConnection, sqlite_compatible_dict_row
    settings = '-c default_transaction_read_only=on -c statement_timeout=15000 -c lock_timeout=750'
    with psycopg.connect(config.DATABASE_URL, row_factory=sqlite_compatible_dict_row,
                         options=settings, connect_timeout=8) as raw:
        raw.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
        result = extract(LanSharePostgresConnection(raw), secret, cohort=cohort)
        raw.rollback()
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--scratch-dir', type=Path, required=True, help='Private directory for blinded excerpts and key')
    parser.add_argument('--evidence-dir', type=Path, required=True, help='Directory for the text-free trial index and hashes')
    parser.add_argument('--cohort-manifest', type=Path, help='JSON mapping of the locked pseudonymous enrollment keys')
    parser.add_argument('--key-file', type=Path, help='Same private key used when locking the cohort')
    args = parser.parse_args()
    scratch, evidence = args.scratch_dir.resolve(), args.evidence_dir.resolve()
    if scratch == evidence or scratch in evidence.parents or evidence in scratch.parents:
        parser.error('Keep temporary reading material separate from retained evidence')
    if bool(args.cohort_manifest) != bool(args.key_file):
        parser.error('A locked cohort needs both its manifest and its matching key')
    secret = args.key_file.read_bytes() if args.key_file else secrets.token_bytes(32)
    cohort = json.loads(args.cohort_manifest.read_bytes()) if args.cohort_manifest else None
    result = run_readonly(secret, cohort=cohort)
    files = {
        scratch/'blind.jsonl': ''.join(json.dumps(v,ensure_ascii=False)+'\n' for v in result['blind']).encode(),
        scratch/'expanded-review.jsonl': ''.join(json.dumps(v,ensure_ascii=False)+'\n' for v in result['expanded']).encode(),
        evidence/'index.json': json.dumps(result['index'],ensure_ascii=False,indent=2).encode(),
        evidence/'ai-source-overlap.json': json.dumps(result['ai_source_overlap'],indent=2).encode(),
    }
    if args.key_file is None:
        files[scratch/'trial-key.bin'] = secret
    hashes = {p.name:hashlib.sha256(data).hexdigest() for p,data in files.items() if p.suffix != '.bin'}
    hashes[Path(__file__).name] = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    files[evidence/'input-hashes.json'] = json.dumps(hashes,indent=2).encode()
    with ExitStack() as rollback:
        for path,data in files.items():
            path.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
            with path.open('xb') as stream:
                rollback.callback(path.unlink,missing_ok=True)
                path.chmod(0o600)
                stream.write(data)
        rollback.pop_all()
    print(f"{len(result['index']['enrollments'])} enrollments, {len(result['blind'])} blinded works")


if __name__ == '__main__':
    main()
