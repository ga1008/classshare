"""散修 blog actions: browse/like/comment, answering pending replies (design §5.2 items 1-2)
and an occasional post of its own (``write_post``, design §10.4).

Everything goes through the real platform entry points with the wanderer's
student-shaped user dict (``build_wanderer_user_dict``): ``blog_service.list_posts``
/ ``get_post_detail`` / ``add_comment`` / ``toggle_like``. Visibility, rate limits, L1
safety rules, content review and notifications therefore apply exactly as they
do for a real student.
"""
from __future__ import annotations

from typing import Any, Optional

from ..time_utils import local_iso
from . import blog_moderation_states as mod_states
from .blog_notifications import notify_new_comment, notify_post_hot
from .blog_section_service import DEFAULT_BLOG_SECTION_KEY
from .blog_service import add_comment, create_post, get_post_detail, list_posts, toggle_like
from .wanderer_actions_common import (
    ActionContext,
    as_int,
    behavior_on,
    bump_stats,
    counterpart_profile,
    day_start_iso,
    emoji_for,
    interest_score,
    outcome,
    record_action,
    remember,
    run_turn,
    speaker_label,
    turn_parts,
    weighted_choice,
)
from .wanderer_identity_service import build_wanderer_user_dict, load_wanderers_by_student_ids
from .wanderer_memory_service import load_thread
from .wanderer_persona_seeds import DEFAULT_POST_PROB
from .wanderer_prompt_service import extract_json_object
from .wanderer_settings_service import blog_posts_daily_cap
from .wanderer_repetition_guard import filter_repetition_parts, recent_self_texts
from .wanderer_style_guard import guard_parts, guard_text
from .wanderer_text_style import clip_at_sentence_boundary, strip_ai_formatting, strip_platform_meta

REPLY_NOTIFICATION_CATEGORIES = ("blog_comment", "blog_like")
PENDING_ITEMS_PER_ACTION = 2
FLOOR_CONTEXT_LIMIT = 12
RECENT_BROWSE_PENALTY = 0.2
_POST_COLUMNS = (
    "id, title, summary, tags_json, section_key, author_identity, author_role, author_user_pk, "
    "author_display_name, author_display_mode, like_count, comment_count, allow_comments"
)


def _row_dict(row: Any) -> dict[str, Any]:
    return dict(row) if row is not None else {}


def _thread_key(post_id: int) -> str:
    return f"blog_post:{int(post_id)}"


# ---------------------------------------------------------------------------
# Reading the blog
# ---------------------------------------------------------------------------

def _liked(conn: Any, identity: str, target_type: str, target_id: int) -> bool:
    row = conn.execute(
        "SELECT 1 FROM blog_likes WHERE target_type = ? AND target_id = ? AND user_identity = ? LIMIT 1",
        (target_type, int(target_id), identity),
    ).fetchone()
    return row is not None


def _recently_browsed(conn: Any, wanderer_id: int) -> set[int]:
    rows = conn.execute(
        "SELECT target_id FROM wanderer_action_log WHERE wanderer_id = ? AND action_kind = 'browse_post' "
        "ORDER BY id DESC LIMIT 60",
        (int(wanderer_id),),
    ).fetchall()
    return {as_int(row["target_id"]) for row in rows}


def _candidate_posts(ctx: ActionContext, conn: Any) -> list[dict[str, Any]]:
    user = build_wanderer_user_dict(ctx.wanderer)
    sort = ctx.rng.choice(("latest", "hot", "latest"))
    visible_ids = [int(item["id"]) for item in list_posts(conn, user, sort=sort, limit=20).get("posts") or []]
    if not visible_ids:
        return []
    placeholders = ",".join("?" for _ in visible_ids)
    rows = conn.execute(f"SELECT {_POST_COLUMNS} FROM blog_posts WHERE id IN ({placeholders})", tuple(visible_ids))
    return [_row_dict(row) for row in rows.fetchall() if str(row["author_identity"] or "") != ctx.identity]


def _pick_posts(ctx: ActionContext, conn: Any, posts: list[dict[str, Any]], count: int) -> list[dict[str, Any]]:
    browsed = _recently_browsed(conn, ctx.wanderer_id)
    interests = ctx.wanderer.get("interests") or []
    pool = list(posts)
    picked: list[dict[str, Any]] = []
    while pool and len(picked) < count:
        weights = [
            (1.0 + interest_score(interests, post.get("title"), post.get("summary"), post.get("tags_json"),
                                  post.get("section_key")))
            * (RECENT_BROWSE_PENALTY if int(post["id"]) in browsed else 1.0)
            for post in pool
        ]
        choice = weighted_choice(ctx.rng, pool, weights)
        picked.append(choice)
        pool = [post for post in pool if post is not choice]
    return picked


def _floor_lines(ctx: ActionContext, conn: Any, post_id: int, *, root_id: Optional[int] = None) -> list[str]:
    where = "post_id = ? AND status = 'active' AND " + mod_states.public_state_sql()
    params: list[Any] = [int(post_id)]
    if root_id:
        where += " AND (id = ? OR root_comment_id = ?)"
        params.extend([int(root_id), int(root_id)])
    rows = [_row_dict(row) for row in conn.execute(
        "SELECT id, author_identity, author_role, author_user_pk, author_display_name, author_display_mode, "
        f"content_md FROM blog_comments WHERE {where} ORDER BY id DESC LIMIT {FLOOR_CONTEXT_LIMIT}",
        tuple(params),
    ).fetchall()]
    student_pks = [row["author_user_pk"] for row in rows if row.get("author_role") == "student"]
    wanderer_ids = set(load_wanderers_by_student_ids(conn, student_pks).keys())
    lines = []
    for row in reversed(rows):
        label = speaker_label(
            own_identity=ctx.identity, identity=str(row.get("author_identity") or ""),
            role=str(row.get("author_role") or ""), user_pk=row.get("author_user_pk"),
            name=str(row.get("author_display_name") or ""),
            real_name=str(row.get("author_display_mode") or "real_name") == "real_name", wanderer_ids=wanderer_ids,
        )
        lines.append(f"{label}：{str(row.get('content_md') or '')[:200]}")
    return lines


def _author_profile(conn: Any, post: dict[str, Any]) -> dict[str, Any]:
    mode = str(post.get("author_display_mode") or "real_name")
    name = "匿名同学" if mode == "anonymous" else str(post.get("author_display_name") or "作者")
    return counterpart_profile(conn, role=str(post.get("author_role") or ""), user_pk=post.get("author_user_pk"),
                               name=name, real_name=mode == "real_name")


def _post_scene(ctx: ActionContext, conn: Any, post: dict[str, Any], detail: dict[str, Any]) -> dict[str, Any]:
    author = _author_profile(conn, post)
    who = f"{author['name']}（散修）" if author.get("is_wanderer") else author["name"]
    return {
        "kind": "博客帖子",
        "title": post.get("title") or "",
        "meta": f"作者：{who} · {as_int(post.get('like_count'))} 赞 · {as_int(post.get('comment_count'))} 条评论",
        "body": detail.get("content_md") or post.get("summary") or "",
        "context_lines": _floor_lines(ctx, conn, int(post["id"])),
        "tags": list(ctx.wanderer.get("interests") or []),
        "counterpart": author,
        "_support_messages": [{"id": int(post["id"]), "body": detail.get("content_md") or post.get("summary") or "",
                               "sender_identity": str(post.get("author_identity") or ""), "is_wanderer": bool(author.get("is_wanderer"))}],
        "_support_user_identity": str(post.get("author_identity") or "") if post.get("author_display_mode", "real_name") == "real_name" else "",
        "task": "你刚刷到这篇帖子。按你的性格决定：是否点赞（like）、是否评论（不想说就 skip，想说就 reply/emoji/multi）。",
    }


# ---------------------------------------------------------------------------
# Writing to the blog
# ---------------------------------------------------------------------------

def _like_post(ctx: ActionContext, post_id: int) -> Optional[dict[str, Any]]:
    user = build_wanderer_user_dict(ctx.wanderer)
    with ctx.connect() as conn:
        if _liked(conn, ctx.identity, "post", post_id):
            return None
        try:
            toggle_like(conn, user, "post", int(post_id), hot_notify_callback=notify_post_hot)
        except (ValueError, PermissionError) as exc:
            conn.rollback()
            record_action(ctx, "like_post", target_type="blog_post", target_id=post_id, outcome="failed",
                          detail={"error": str(exc)[:200]})
            return outcome("like_post", "failed")
        bump_stats(conn, ctx.wanderer_id, {"likes_given": 1})
        conn.commit()
    record_action(ctx, "like_post", target_type="blog_post", target_id=post_id,
                  location=f"博客 · 帖子#{int(post_id)}")
    return outcome("like_post")


async def _post_comments(
    ctx: ActionContext, post_id: int, parts: list[str], *, parent_comment_id: Optional[int], action_kind: str,
    ai_calls: int, mood: str = "", guard: bool = True,
) -> list[dict[str, Any]]:
    """Publish ``parts`` in order (pausing between them); stop at the first failure.

    ``guard=False`` is the safety-fallback path: the text is a fixed crisis
    reply, so neither style repair nor self-repetition may drop it.
    """
    style_rules: list[str] = []
    repetition_dropped = 0
    if guard:
        parts, style_rules, _ = guard_parts(
            parts, channel="comment" if action_kind == "comment" else "reply")
        with ctx.connect() as conn:
            recent = recent_self_texts(conn, ctx.wanderer_id)
        parts, repetition_dropped = filter_repetition_parts(parts, recent)
    if repetition_dropped:
        record_action(ctx, "skip", target_type="blog_post", target_id=post_id,
                      ai_calls=ai_calls if not parts else 0, outcome="skipped",
                      detail={"reason": "repetition", "repetition_dropped": repetition_dropped})
    if not parts:
        return [outcome("skip", "skipped", ai_calls=ai_calls)]
    user = build_wanderer_user_dict(ctx.wanderer)
    results: list[dict[str, Any]] = []
    for index, part in enumerate(parts):
        calls = ai_calls if index == 0 else 0
        if index:
            await ctx.pause()
        try:
            with ctx.connect() as conn:
                created = add_comment(conn, user, int(post_id), content_md=part, parent_comment_id=parent_comment_id,
                                      notify_callback=notify_new_comment, hot_notify_callback=notify_post_hot)
                bump_stats(conn, ctx.wanderer_id, {"comments": 1})
                conn.commit()
        except Exception as exc:  # noqa: BLE001 - rate limit / L1 block / closed post: log and stop
            record_action(ctx, action_kind, target_type="blog_post", target_id=post_id, content_preview=part,
                          ai_calls=calls, mood=mood, outcome="failed",
                          detail={"error": f"{type(exc).__name__}: {exc}"[:240], "part": index + 1})
            results.append(outcome(action_kind, "failed", ai_calls=calls))
            break
        record_action(ctx, action_kind, target_type="blog_comment", target_id=created.get("id"),
                      content_preview=part, ai_calls=calls, mood=mood,
                      location=f"博客 · 帖子#{int(post_id)}",
                      detail={"post_id": int(post_id), "parent_comment_id": parent_comment_id, "part": index + 1,
                              "parts": len(parts), "moderation_state": created.get("moderation_state"),
                              "style": style_rules})
        results.append(outcome(action_kind, ai_calls=calls,
                               remembered_text=part if mod_states.is_public_state(created.get("moderation_state")) else ""))
    return results


def _heard_post(ctx: ActionContext, post: dict[str, Any]) -> Optional[tuple[str, str]]:
    """The post itself enters the thread memory only the first time the wanderer speaks there."""
    with ctx.connect() as conn:
        thread = load_thread(conn, ctx.wanderer_id, _thread_key(int(post["id"])))
    if thread.get("history"):
        return None
    return (str(post.get("author_display_name") or "楼主"), f"《{post.get('title') or ''}》{post.get('summary') or ''}")


async def _apply_post_turn(ctx: ActionContext, post: dict[str, Any], result: dict[str, Any]) -> list[dict[str, Any]]:
    turn = result.get("turn") or {}
    calls = int(result.get("ai_calls") or 0)
    post_id = int(post["id"])
    done: list[dict[str, Any]] = []
    if turn.get("like") and behavior_on(ctx.wanderer, "blog_like"):
        liked = _like_post(ctx, post_id)
        if liked:
            done.append(liked)
    parts = turn_parts(ctx, turn)
    can_comment = behavior_on(ctx.wanderer, "blog_comment") and as_int(post.get("allow_comments")) == 1
    author_identity = str(post.get("author_identity") or "")
    if author_identity and str(post.get("author_display_mode") or "real_name") == "real_name":
        from .wanderer_relationship_service import apply_turn_feeling

        with ctx.connect() as conn:
            apply_turn_feeling(conn, ctx.wanderer, author_identity, turn, scene="blog_post")
            conn.commit()
    if turn.get("action") != "skip" and parts and can_comment:
        heard = _heard_post(ctx, post)
        done.extend(await _post_comments(ctx, post_id, parts, parent_comment_id=None, action_kind="comment",
                                         ai_calls=calls, mood=str(turn.get("mood") or ""),
                                         guard=not result.get("support_fallback")))
        await remember(ctx, _thread_key(post_id), said=[item["remembered_text"] for item in done if item.get("remembered_text")], heard=heard,
                       counterpart_identity=author_identity)
        return done
    record_action(ctx, "skip", target_type="blog_post", target_id=post_id, ai_calls=calls,
                  mood=str(turn.get("mood") or ""), outcome="skipped",
                  detail={"reason": f"turn:{turn.get('action')}", "status": result.get("status")})
    await remember(ctx, _thread_key(post_id))
    return [*done, outcome("skip", "skipped", ai_calls=calls)]


def _browse_without_ai(ctx: ActionContext, post: dict[str, Any]) -> list[dict[str, Any]]:
    """Capped / comment-off path: maybe like an interesting post, nothing else."""
    score = interest_score(ctx.wanderer.get("interests") or [], post.get("title"), post.get("tags_json"))
    if behavior_on(ctx.wanderer, "blog_like") and score > 0 and ctx.rng.random() < 0.5:
        liked = _like_post(ctx, int(post["id"]))
        if liked:
            return [liked]
    record_action(ctx, "skip", target_type="blog_post", target_id=post["id"], outcome="skipped",
                  detail={"reason": "capped" if ctx.capped else "no_ai_behaviors"})
    return [outcome("skip", "skipped")]


async def browse_blog(ctx: ActionContext) -> list[dict[str, Any]]:
    """Browse 1-3 posts (no AI), then one AI turn on the most interesting one."""
    if not behavior_on(ctx.wanderer, "blog_browse"):
        return []
    count = max(1, min(3, 1 + as_int(ctx.wanderer.get("activity_level")) // 2))
    user = build_wanderer_user_dict(ctx.wanderer)
    with ctx.connect() as conn:
        picked = _pick_posts(ctx, conn, _candidate_posts(ctx, conn), count)
        details = {int(post["id"]): get_post_detail(conn, user, int(post["id"])) for post in picked}
        if picked:
            bump_stats(conn, ctx.wanderer_id, {"posts_browsed": len(picked)})
        conn.commit()
    if not picked:
        record_action(ctx, "skip", target_type="blog", outcome="skipped", detail={"reason": "no_visible_posts"})
        return [outcome("skip", "skipped")]
    done = []
    for post in picked:
        record_action(ctx, "browse_post", target_type="blog_post", target_id=post["id"],
                      content_preview=str(post.get("title") or ""))
        done.append(outcome("browse_post"))
    focus = picked[0]
    wants_ai = behavior_on(ctx.wanderer, "blog_comment") or behavior_on(ctx.wanderer, "blog_like")
    from .wanderer_student_support import fallback_for_scene
    with ctx.connect() as conn:
        scene = _post_scene(ctx, conn, focus, details[int(focus["id"])])
    support = fallback_for_scene(ctx.wanderer, scene, _thread_key(int(focus["id"])))
    if support and behavior_on(ctx.wanderer, "blog_comment"):
        ctx.support_threads.add(_thread_key(int(focus["id"])))
        return done + await _apply_post_turn(ctx, focus, support)
    if ctx.capped or not wants_ai:
        return done + _browse_without_ai(ctx, focus)
    result = await run_turn(ctx, scene=scene, thread_key=_thread_key(int(focus["id"])), suffix="blog_post")
    if result.get("status") == "capped":
        return done + _browse_without_ai(ctx, focus)
    return done + await _apply_post_turn(ctx, focus, result)


# ---------------------------------------------------------------------------
# Pending blog replies (DMs use wanderer_inbox_worker)
# ---------------------------------------------------------------------------

def pending_blog_notifications(conn: Any, identity: str, limit: int, *,
                              real_only: bool = False,
                              categories: tuple[str, ...] | None = None) -> list[dict[str, Any]]:
    """``real_only`` drops notifications whose actor is another 散修 (no AI-to-AI wake-ups)."""
    cats = categories or REPLY_NOTIFICATION_CATEGORIES
    placeholders = ",".join("?" for _ in cats)
    real_sql = (
        " AND NOT (COALESCE(actor_role, '') = 'student' AND actor_user_pk IN "
        "(SELECT student_id FROM wanderer_agents))" if real_only else ""
    )
    rows = conn.execute(
        "SELECT id, category, ref_type, ref_id, actor_display_name FROM message_center_notifications "
        f"WHERE recipient_identity = ? AND read_at IS NULL AND category IN ({placeholders}){real_sql} "
        "ORDER BY id LIMIT ?",
        (identity, *cats, int(limit)),
    ).fetchall()
    return [_row_dict(row) for row in rows]


def prepare_autonomous_blog_reply(conn: Any, wanderer: dict[str, Any], *, limit: int = 5) -> Optional[dict[str, Any]]:
    """Filter, render, and validate unread blog notifications for an autonomous blog_reply turn.

    - Non-replyable notifications (``blog_like``, assistant failures, deleted/hidden/unviewable
      comments or posts) are marked read deterministically without invoking an LLM.
    - Real-user ``blog_comment`` notifications are rendered live via ``blog_notifications.render_notifications``
      (preserving anonymous/pen-name masks) and rechecked against ``_can_view_post`` & ``public_state_sql``.
    - Returns ``None`` if an unfinished ``blog_reply`` wake event already exists or no valid comment remains.
    """
    import json
    from .blog_notifications import render_notifications
    from .blog_service import _can_view_post

    wid = int(wanderer["id"])
    identity = f"student:{int(wanderer['student_id'])}"
    existing = conn.execute(
        "SELECT 1 FROM wanderer_wake_events WHERE wanderer_id=? AND source='blog_reply' "
        "AND state IN ('pending','processing','deferred') LIMIT 1",
        (wid,),
    ).fetchone()
    if existing is not None:
        return None

    rows = conn.execute(
        "SELECT * FROM message_center_notifications "
        "WHERE recipient_identity = ? AND read_at IS NULL AND category IN ('blog_comment', 'blog_like') "
        "ORDER BY id ASC LIMIT 24",
        (identity,),
    ).fetchall()
    if not rows:
        return None

    wanderer_student_ids = {
        int(r["student_id"])
        for r in conn.execute("SELECT student_id FROM wanderer_agents").fetchall()
        if r["student_id"] is not None
    }
    stamp = local_iso()
    auto_read_ids: list[int] = []
    likes_received = 0
    comment_items: list[dict[str, Any]] = []

    for raw in rows:
        item = _row_dict(raw)
        nid = int(item["id"])
        category = str(item.get("category") or "")
        if category == "blog_like":
            auto_read_ids.append(nid)
            likes_received += 1
            continue
        actor_role = str(item.get("actor_role") or "")
        actor_pk = as_int(item.get("actor_user_pk"))
        # Skip non-comment or AI/assistant/wanderer-authored notifications cleanly.
        if (category != "blog_comment" or str(item.get("ref_type") or "") != "blog_comment"
                or actor_role == "assistant"
                or (actor_role == "student" and actor_pk in wanderer_student_ids)):
            auto_read_ids.append(nid)
            continue
        meta_raw = item.get("metadata_json")
        try:
            meta = json.loads(meta_raw) if isinstance(meta_raw, str) and meta_raw.strip() else {}
        except (TypeError, ValueError):
            meta = {}
        item["metadata"] = meta if isinstance(meta, dict) else {}
        comment_items.append(item)

    rendered = render_notifications(conn, comment_items) if comment_items else []
    user = build_wanderer_user_dict(wanderer)
    valid_entries: list[dict[str, Any]] = []
    valid_ids: list[int] = []
    requires_private = False

    for item in rendered:
        nid = int(item["id"])
        blog_meta = item.get("blog") if isinstance(item.get("blog"), dict) else None
        if blog_meta is not None and (blog_meta.get("gone") or not blog_meta.get("can_reply")):
            auto_read_ids.append(nid)
            continue
        comment_id = as_int((blog_meta or {}).get("comment_id") or item.get("ref_id"))
        if comment_id <= 0:
            auto_read_ids.append(nid)
            continue
        comment = _load_comment(conn, comment_id)
        if not comment or comment.get("author_identity") == identity or not as_int(comment.get("allow_comments")):
            auto_read_ids.append(nid)
            continue
        post_row = conn.execute("SELECT * FROM blog_posts WHERE id = ? AND status = 'published'", (int(comment["post_id"]),)).fetchone()
        if post_row is None:
            auto_read_ids.append(nid)
            continue
        post_dict = _row_dict(post_row)
        if not _can_view_post(conn, user, post_dict):
            auto_read_ids.append(nid)
            continue
        if str(post_dict.get("visibility") or "public") != "public":
            requires_private = True
        if len(valid_entries) < max(1, int(limit)):
            display_name = str(
                ((blog_meta or {}).get("actor") or {}).get("name")
                or item.get("actor_display_name")
                or "同学"
            )
            valid_ids.append(nid)
            valid_entries.append({
                "notification_id": nid,
                "post_id": int(comment["post_id"]),
                "post_title": str(comment.get("post_title") or "")[:120],
                "comment_id": int(comment["id"]),
                "author_name": display_name[:60],
                "content_md": str(comment.get("content_md") or "")[:600],
            })

    if auto_read_ids:
        marks = ",".join("?" for _ in auto_read_ids)
        conn.execute(
            f"UPDATE message_center_notifications SET read_at=? "
            f"WHERE id IN ({marks}) AND recipient_identity=? AND read_at IS NULL",
            (stamp, *auto_read_ids, identity),
        )
    if likes_received:
        bump_stats(conn, wid, {"likes_received": likes_received})

    if not valid_ids:
        return None
    scope = {"kind": "private"} if requires_private else {"kind": "public"}
    return {
        "event_key": f"blog-notif:{max(valid_ids)}",
        "context": {
            "scope": scope,
            "reason": f"有 {len(valid_entries)} 条新的博客评论回复等你查看",
            "notification_ids": valid_ids,
            "recipient_identity": identity,
            "peer_is_wanderer": False,
            "comments": valid_entries,
        },
    }


def has_pending_work(ctx: ActionContext, *, real_only: bool = False) -> bool:
    with ctx.connect() as conn:
        return bool(pending_blog_notifications(conn, ctx.identity, 1, real_only=real_only))


def _claim_notification(ctx: ActionContext, notification_id: int) -> bool:
    """Atomically take one notification so the regular tick and the immediate reply tick
    never answer the same comment twice. A failed answer still leaves it read (same as the
    old ``finally`` behaviour), so one broken item can never loop forever.
    """
    with ctx.connect() as conn:
        cursor = conn.execute(
            "UPDATE message_center_notifications SET read_at = ? WHERE id = ? AND read_at IS NULL",
            (local_iso(), int(notification_id)),
        )
        conn.commit()
        return bool(getattr(cursor, "rowcount", 0))


def _policy_prob(policy: dict[str, Any], key: str) -> float:
    try:
        return max(0.0, min(1.0, float(policy.get(key) or 0)))
    except (TypeError, ValueError):
        return 0.0


def policy_roll(ctx: ActionContext) -> str:
    """'ignore' | 'emoji' | 'multi' | 'reply' from reply_policy (design §5.2 item 1)."""
    policy = ctx.wanderer.get("reply_policy") or {}
    if ctx.rng.random() < _policy_prob(policy, "ignore_prob"):
        return "ignore"
    if ctx.rng.random() < _policy_prob(policy, "emoji_only_prob"):
        return "emoji"
    return "multi" if ctx.rng.random() < _policy_prob(policy, "multi_part_prob") else "reply"


def _load_comment(conn: Any, comment_id: int) -> dict[str, Any]:
    row = conn.execute(
        "SELECT c.id, c.post_id, c.parent_comment_id, c.root_comment_id, c.author_identity, c.author_role, "
        "c.author_user_pk, c.author_display_name, c.author_display_mode, c.content_md, p.title AS post_title, "
        "p.summary AS post_summary, p.allow_comments FROM blog_comments c JOIN blog_posts p ON p.id = c.post_id "
        f"WHERE c.id = ? AND c.status = 'active' AND {mod_states.public_state_sql('c')} AND p.status = 'published'",
        (int(comment_id),),
    ).fetchone()
    return _row_dict(row)


def _reply_scene(ctx: ActionContext, conn: Any, comment: dict[str, Any], mode: str) -> dict[str, Any]:
    real_name = str(comment.get("author_display_mode") or "real_name") == "real_name"
    counterpart = counterpart_profile(conn, role=str(comment.get("author_role") or ""),
                                      user_pk=comment.get("author_user_pk"),
                                      name=str(comment.get("author_display_name") or ""), real_name=real_name)
    task = "有人在博客里回复或提到了你。按你的性格决定回不回、怎么回。"
    task += "一句能说清就用 reply；确有不同内容再用 multi，不为凑条数拆成连续评论，也可以 skip。"
    root = as_int(comment.get("root_comment_id")) or int(comment["id"])
    return {
        "kind": "博客评论回复", "title": comment.get("post_title") or "",
        "meta": f"{counterpart['name']} 在帖子下对你说话", "body": comment.get("post_summary") or "",
        "context_lines": _floor_lines(ctx, conn, int(comment["post_id"]), root_id=root),
        "tags": list(ctx.wanderer.get("interests") or []), "counterpart": counterpart, "task": task,
        "_support_messages": [{"id": int(comment["id"]), "body": str(comment.get("content_md") or ""),
                               "sender_identity": str(comment.get("author_identity") or ""),
                               "is_wanderer": bool(counterpart.get("is_wanderer"))}],
        "_support_user_identity": str(comment.get("author_identity") or "") if real_name else "",
    }


async def _generate_reply_parts(ctx: ActionContext, *, mode: str, scene_builder, thread_key: str,
                                suffix: str, passive: bool = False) -> tuple[list[str], int, str, str, dict[str, Any]]:
    """(parts, ai_calls, mood, turn_action, turn). Emoji mode and the capped path cost no AI call."""
    with ctx.connect() as conn:
        scene = scene_builder(conn)
    from .wanderer_student_support import fallback_for_scene
    fallback = fallback_for_scene(ctx.wanderer, scene, thread_key)
    if fallback:
        ctx.support_threads.add(thread_key)
        turn = fallback["turn"]
        return list(turn["parts"]), 0, str(turn.get("mood") or ""), str(turn["action"]), turn
    if mode == "emoji" or ctx.capped:
        return [emoji_for(ctx)], 0, "", "emoji", {}
    result = await run_turn(ctx, scene=scene, thread_key=thread_key, suffix=suffix, passive=passive)
    turn = result.get("turn") or {}
    parts = turn_parts(ctx, turn, limit=not passive)
    action = str(turn.get("action") or "skip")
    return ([] if action == "skip" else parts), int(result.get("ai_calls") or 0), str(turn.get("mood") or ""), action, turn


async def _answer_comment(ctx: ActionContext, note: dict[str, Any]) -> list[dict[str, Any]]:
    with ctx.connect() as conn:
        comment = _load_comment(conn, as_int(note.get("ref_id"))) if note.get("ref_type") == "blog_comment" else {}
    if not comment or comment.get("author_identity") == ctx.identity or not as_int(comment.get("allow_comments")):
        return []
    target = {"target_type": "blog_comment", "target_id": comment["id"]}
    from .wanderer_student_support import fallback_for_scene
    with ctx.connect() as conn:
        support = fallback_for_scene(ctx.wanderer, _reply_scene(ctx, conn, comment, "reply"), _thread_key(int(comment["post_id"])))
    mode = ("reply" if support else policy_roll(ctx)) if behavior_on(ctx.wanderer, "reply") else "disabled"
    if mode in {"ignore", "disabled"}:
        record_action(ctx, "skip", **target, outcome="skipped", detail={"reason": f"{mode}_policy"})
        return [outcome("skip", "skipped")]
    post_id = int(comment["post_id"])
    heard = (str(comment.get("author_display_name") or "对方"), str(comment.get("content_md") or ""))
    parts, calls, mood, action, turn = await _generate_reply_parts(
        ctx, mode=mode, scene_builder=lambda conn: _reply_scene(ctx, conn, comment, mode),
        thread_key=_thread_key(post_id), suffix="blog_reply", passive=True,
    )
    counterpart_identity = str(comment.get("author_identity") or "")
    real_name = str(comment.get("author_display_mode") or "real_name") == "real_name"
    if not parts:
        record_action(ctx, "skip", **target, ai_calls=calls, mood=mood, outcome="skipped",
                      detail={"reason": f"turn:{action}"})
        await remember(ctx, _thread_key(post_id), heard=heard, counterpart_identity=counterpart_identity)
        return [outcome("skip", "skipped", ai_calls=calls)]
    done = await _post_comments(ctx, post_id, parts, parent_comment_id=int(comment["id"]), action_kind="reply",
                                ai_calls=calls, mood=mood,
                                guard=_thread_key(post_id) not in ctx.support_threads)
    if counterpart_identity and real_name:
        from .wanderer_relationship_service import apply_turn_feeling

        with ctx.connect() as conn:
            apply_turn_feeling(conn, ctx.wanderer, counterpart_identity, turn, scene="blog_reply")
            conn.commit()
    await remember(ctx, _thread_key(post_id), said=[item["remembered_text"] for item in done if item.get("remembered_text")],
                   heard=heard, counterpart_identity=counterpart_identity)
    return done


async def _handle_notification(ctx: ActionContext, note: dict[str, Any]) -> list[dict[str, Any]]:
    if not _claim_notification(ctx, int(note["id"])):
        return []  # another worker (regular tick / immediate reply tick) took it
    if note.get("category") == "blog_like":
        with ctx.connect() as conn:
            bump_stats(conn, ctx.wanderer_id, {"likes_received": 1})
            conn.commit()
        return []
    return await _answer_comment(ctx, note)


async def handle_pending_replies(ctx: ActionContext) -> list[dict[str, Any]]:
    """Answer blog items. DMs are owned by the independent durable inbox lane."""
    done: list[dict[str, Any]] = []
    with ctx.connect() as conn:
        notes = pending_blog_notifications(conn, ctx.identity, PENDING_ITEMS_PER_ACTION * 3)
    handled = 0
    for note in notes:
        results = await _handle_notification(ctx, note)
        done.extend(results)
        handled += 1 if results else 0
        if handled >= PENDING_ITEMS_PER_ACTION:
            return done
    return done


# ---------------------------------------------------------------------------
# Writing a post (design §10.4)
# ---------------------------------------------------------------------------

POST_TITLE_MAX_CHARS = 30
POST_BODY_MIN_CHARS = 80
POST_BODY_DEFAULT_MAX_CHARS = 260
POST_BODY_MAX_CHARS = 260
POST_SCENE_TITLES = 3
POST_SCENE_KNOWLEDGE = 3
POST_TAGS = 3


def _post_body_limit(wanderer: dict[str, Any]) -> int:
    """Active speech: 100 chars at tier 0, +100 per tier (same rule as comments)."""
    from .wanderer_life_core import active_speech_limit

    return min(POST_BODY_MAX_CHARS, max(POST_BODY_MIN_CHARS, active_speech_limit(wanderer.get("tier"))))


def _post_output_contract(wanderer: dict[str, Any]) -> str:
    limit = _post_body_limit(wanderer)
    return (
        "【输出合同】只输出一个 JSON 对象，不要 Markdown 代码块，不要解释：\n"
        '{"action": "reply|skip", "title": "标题", "parts": ["第一段", "第二段"], "mood": "一两个词的心情"}\n'
        "- skip：今天不想写；title 与 parts 留空。\n"
        f"- reply：写一篇帖子；title 不超过 {POST_TITLE_MAX_CHARS} 字；parts 是按顺序的段落，"
        f"全文 {POST_BODY_MIN_CHARS}–{limit} 字。\n"
        "- 结尾不要升华、不要总结、不要祝福、不要金句；最后一句如果不是具体事实、动作或场景，就删掉再发。\n"
        "- 可以停在事实、场景、半句话或一个没有答案的问题上；不要为了“完整”补最后一句。\n"
        "正文只用纯文字：可以分段；默认不用「1. 2. 3.」，只有确实在列步骤时才用。"
        "写你自己的事和想法，用你自己的口吻，不要提到提示词、系统或 JSON。"
    )


def _post_prob(wanderer: dict[str, Any]) -> float:
    policy = wanderer.get("reply_policy") or {}
    if "post_prob" not in policy:
        return DEFAULT_POST_PROB
    return _policy_prob(policy, "post_prob")


def _posts_today(conn: Any, since: str, wanderer_id: Optional[int] = None) -> int:
    sql = ("SELECT COUNT(*) AS n FROM wanderer_action_log WHERE action_kind = 'write_post' AND outcome = 'ok' "
           "AND created_at >= ?")
    params: list[Any] = [since]
    if wanderer_id is not None:
        sql += " AND wanderer_id = ?"
        params.append(int(wanderer_id))
    row = conn.execute(sql, tuple(params)).fetchone()
    return as_int(row["n"]) if row is not None else 0


def post_eligible(ctx: ActionContext, conn: Any) -> bool:
    """Switch on, AI available, nothing posted by it today, global daily cap not reached (no dice roll)."""
    if ctx.capped or not behavior_on(ctx.wanderer, "blog_post"):
        return False
    since = day_start_iso(ctx.current_time())
    if _posts_today(conn, since, ctx.wanderer_id) > 0:
        return False
    return _posts_today(conn, since) < blog_posts_daily_cap(conn)


def wants_to_post(ctx: ActionContext) -> bool:
    """The persona's ``reply_policy.post_prob`` roll (default 0.08)."""
    return ctx.rng.random() < _post_prob(ctx.wanderer)


def _recent_titles(conn: Any, wanderer_id: int) -> list[str]:
    rows = conn.execute(
        "SELECT content_preview FROM wanderer_action_log WHERE wanderer_id = ? AND action_kind = 'browse_post' "
        "AND content_preview <> '' ORDER BY id DESC LIMIT ?",
        (int(wanderer_id), POST_SCENE_TITLES),
    ).fetchall()
    return [str(row["content_preview"]) for row in rows]


def _own_knowledge(conn: Any, wanderer_id: int) -> list[str]:
    rows = conn.execute(
        "SELECT title, digest FROM wanderer_knowledge_entries WHERE wanderer_id = ? AND status = 'active' "
        "ORDER BY use_count DESC, id DESC LIMIT ?",
        (int(wanderer_id), POST_SCENE_KNOWLEDGE),
    ).fetchall()
    return [f"{row['title'] or '要点'}：{str(row['digest'] or '')[:200]}" for row in rows]


def _write_post_scene(ctx: ActionContext, conn: Any) -> dict[str, Any]:
    interests = list(ctx.wanderer.get("interests") or [])
    lines = [f"你最近刷到的帖子：《{title}》" for title in _recent_titles(conn, ctx.wanderer_id)]
    lines += [f"你记得的知识：{item}" for item in _own_knowledge(conn, ctx.wanderer_id)]
    return {
        "kind": "写博客帖子", "meta": f"你的兴趣：{'、'.join(interests) or '随缘'}",
        "context_lines": lines, "tags": interests,
        "task": "你想在博客发一篇短帖，写你自己的生活、想法或最近学到的东西，按你的性格来；不想写就 skip。",
        "output_contract": _post_output_contract(ctx.wanderer),
    }


def post_draft(raw_text: str, *, max_body: int = POST_BODY_DEFAULT_MAX_CHARS) -> tuple[str, str, str, str]:
    """(action, title, body, mood) from the model output, AI formatting stripped (design §10.5)."""
    payload = extract_json_object(raw_text) or {}
    action = str(payload.get("action") or "skip").strip().lower()
    parts = payload.get("parts")
    if isinstance(parts, str):
        parts = [parts]
    paragraphs = [strip_platform_meta(strip_ai_formatting(item)) for item in parts if isinstance(item, str)] if isinstance(parts, list) else []
    body = "\n\n".join(item for item in paragraphs if item).strip()
    clipped = clip_at_sentence_boundary(body, max_body)
    # A sentence boundary just past the floor keeps the post; stopping there
    # must not turn a publishable draft into "too short".
    if len(clipped) >= POST_BODY_MIN_CHARS or max_body < POST_BODY_MIN_CHARS:
        body = clipped
    else:
        body = body[:max_body].strip()
    title = " ".join(strip_platform_meta(strip_ai_formatting(payload.get("title"))).split())[:POST_TITLE_MAX_CHARS]
    return action, title, body, str(payload.get("mood") or "").strip()[:20]


def _publish_post(ctx: ActionContext, title: str, body: str) -> dict[str, Any]:
    user = build_wanderer_user_dict(ctx.wanderer)
    tags = [str(tag) for tag in (ctx.wanderer.get("interests") or [])[:POST_TAGS]]
    with ctx.connect() as conn:
        created = create_post(conn, user, title=title, content_md=body, section_key=DEFAULT_BLOG_SECTION_KEY,
                              tags=tags, status="published")
        bump_stats(conn, ctx.wanderer_id, {"posts": 1})
        conn.commit()
    return created


async def write_post(ctx: ActionContext) -> list[dict[str, Any]]:
    """One AI turn drafts a short personal post; it is published through ``blog_service.create_post``
    (normal review plan: a new post waits for review like any student's)."""
    with ctx.connect() as conn:
        if not post_eligible(ctx, conn):
            return []
        scene = _write_post_scene(ctx, conn)
    result = await run_turn(ctx, scene=scene, thread_key="blog_draft", suffix="write_post")
    calls = int(result.get("ai_calls") or 0)
    action, title, body, mood = post_draft(str(result.get("raw_text") or ""),
                                          max_body=_post_body_limit(ctx.wanderer))
    if result.get("status") != "ok" or action == "skip" or not title or len(body) < POST_BODY_MIN_CHARS:
        record_action(ctx, "skip", target_type="blog_post", ai_calls=calls, mood=mood, outcome="skipped",
                      detail={"reason": f"write_post:{action}", "status": result.get("status"), "chars": len(body)})
        return [outcome("skip", "skipped", ai_calls=calls)]
    guarded = guard_text(body, channel="post")
    body = guarded.text
    style_rules = sorted({violation.rule for violation in guarded.violations})
    if len(body) < POST_BODY_MIN_CHARS:
        record_action(ctx, "skip", target_type="blog_post", ai_calls=calls, mood=mood, outcome="skipped",
                      detail={"reason": "style_short", "style": style_rules, "chars": len(body)})
        return [outcome("skip", "skipped", ai_calls=calls)]
    with ctx.connect() as conn:
        recent = recent_self_texts(conn, ctx.wanderer_id)
    body_parts, repetition_dropped = filter_repetition_parts([body], recent)
    if repetition_dropped or not body_parts:
        record_action(ctx, "skip", target_type="blog_post", ai_calls=calls, mood=mood, outcome="skipped",
                      detail={"reason": "repetition", "repetition_dropped": repetition_dropped,
                              "style": style_rules, "chars": len(body)})
        return [outcome("skip", "skipped", ai_calls=calls)]
    body = body_parts[0]
    try:
        created = _publish_post(ctx, title, body)
    except Exception as exc:  # noqa: BLE001 - rate limit / L1 block / closed section: log, never raise
        record_action(ctx, "write_post", target_type="blog_post", content_preview=title, ai_calls=calls, mood=mood,
                      outcome="failed", detail={"error": f"{type(exc).__name__}: {exc}"[:240]})
        return [outcome("write_post", "failed", ai_calls=calls)]
    post_id = int(created["id"])
    record_action(ctx, "write_post", target_type="blog_post", target_id=post_id, content_preview=title,
                  location=f"博客 · 我的帖子#{int(post_id)}",
                  ai_calls=calls, mood=mood,
                  detail={"post_id": post_id, "chars": len(body), "moderation_state": created.get("moderation_state"),
                          "style": style_rules})
    await remember(ctx, _thread_key(post_id), said=[f"《{title}》{body}"])
    return [outcome("write_post", ai_calls=calls, post_id=post_id)]
