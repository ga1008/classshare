"""Synthetic actors, resources and classroom. Caller owns the DB and file store."""

import hashlib
from uuid import uuid4

BASE = "/api/classecho/v1/"
FLAGS = {
    "CLASSECHO_ENABLED": "1",
    "CLASSECHO_LAN": "1",
    "CLASSECHO_COMPACT": "1",
    "CLASSECHO_LAN_CIDRS": "127.0.0.0/24",
    "CLASSECHO_COMPANION_READ": "1",
    "CLASSECHO_RESOURCES": "1",
    "CLASSECHO_RESOURCE_ORIGIN": "1",
}
ORIGIN = "https://guardianangel.net.cn"
TOOL, PRIVATE = "a" * 32, "b" * 32


def seed(c, data, n=5):
    from classroom_app.services import file_service
    from tools.classecho_lab.companion.fixture import web
    from tools.classecho_lab.phase_b_fixture import device
    from tools.software_library_probe import seed as seed_org

    seed_org(c)
    c.execute(
        "INSERT INTO courses (id,name,created_by_teacher_id) VALUES (301,'Lab',101)"
    )
    c.execute(
        "INSERT INTO class_offerings (id,class_id,course_id,teacher_id) VALUES (410,1,301,101)"
    )
    for i in range(2, 6):
        c.execute(
            "INSERT INTO class_offering_class_links(offering_id,class_id,teacher_id) VALUES (410,?,101)",
            (i,),
        )
    c.execute("""INSERT INTO class_offering_sessions(id,class_offering_id,order_index,title,session_date,weekday)
                 VALUES (510,410,1,'Lab','2026-12-15',1)""")
    for i in range(6, n + 1):
        c.execute(
            """INSERT INTO students(id,student_id_number,name,class_id)
                     VALUES (?,?,?,1)""",
            (i, "S" + str(i), "Test"),
        )
    c.execute("UPDATE students SET hashed_password='lab', password_reset_required=0")
    sha = hashlib.sha256(data).hexdigest()
    path = file_service.global_file_write_path(sha)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    for item, actor, scope in [(TOOL, 101, "public"), (PRIVATE, 102, "private")]:
        c.execute(
            """INSERT INTO software_tools VALUES(?,?,?,?,'lesson.zip','测试工具','v1',
                     'Windows','Lab','Lab',?,'local','合成学校','甲学院','计算机系',1,1,1)""",
            (item, actor, sha, len(data), scope),
        )
    c.execute("INSERT INTO software_tool_classes VALUES(?,1)", (TOOL,))
    people = [(101, "teacher")] + [(i, "student") for i in range(1, n + 1)]
    return [(device(c, r, i)["token"], web(c, i, r)) for i, r in people]


def headers(token):
    return {"Authorization": "Bearer " + token}


def command(**more):
    from classroom_app.services import classecho_identity

    return dict(command_id=uuid4().hex, deadline=classecho_identity.now() + 110, **more)


def classroom(client, devices):
    def call(i, path, data, method="POST"):
        r = client.request(
            method, BASE + path, json=data, headers=headers(devices[i][0])
        )
        assert r.status_code == 200, (path, r.status_code, r.text[:160])
        return r.json()

    rid = call(0, "classroom-runs", command(offering=410, lesson=510))["run_id"]
    root = "runs/" + rid + "/"
    for i in range(1, len(devices)):
        call(i, root + "join", command(epoch=1, version=1))
    call(
        0,
        root + "policy",
        command(
            epoch=1,
            version=1,
            seconds=1800,
            capabilities=["watch", "group_transfer", "submit", "resource"],
        ),
        "PATCH",
    )
    return rid


def intent(client, cookie, purpose="save", item=TOOL, **more):
    return client.post(
        BASE + "resource-intents",
        headers={
            "Origin": ORIGIN,
            "X-ClassEcho-Intent": "resource-v1",
            "Cookie": "access_token=" + cookie,
        },
        json={
            "kind": "software_tool",
            "resource_id": item,
            "revision": 1,
            "purpose": purpose,
        }
        | more,
    )
