"""Persist agent turns and work revisions in the same SQLite database as the run."""

import json
from team_project import delivery

SCHEMA = """
CREATE TABLE IF NOT EXISTS team_turns(
 run_id INTEGER, session TEXT, state TEXT NOT NULL, PRIMARY KEY(run_id,session));
CREATE TABLE IF NOT EXISTS team_revisions(
 run_id INTEGER, job TEXT, revision INTEGER NOT NULL, feedback TEXT NOT NULL,
 PRIMARY KEY(run_id,job));
CREATE TABLE IF NOT EXISTS team_history(
 run_id INTEGER, job TEXT, revision INTEGER, snapshot TEXT NOT NULL,
 PRIMARY KEY(run_id,job,revision));
CREATE TABLE IF NOT EXISTS team_coord_returns(run_id INTEGER,seq INTEGER,job TEXT,reason TEXT,PRIMARY KEY(run_id,seq));
CREATE TABLE IF NOT EXISTS team_restart(run_id INTEGER PRIMARY KEY, phase TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS team_v2(run_id INTEGER PRIMARY KEY);
CREATE TABLE IF NOT EXISTS team_dialogue(run_id INTEGER,turn TEXT,step INTEGER,sender INTEGER,recipient INTEGER,question TEXT,answer TEXT,PRIMARY KEY(run_id,turn,step));
CREATE TABLE IF NOT EXISTS team_dispatch(run_id INTEGER,turn TEXT,PRIMARY KEY(run_id,turn));
CREATE TABLE IF NOT EXISTS team_autonomous(run_id INTEGER PRIMARY KEY, resumable TEXT);
CREATE TABLE IF NOT EXISTS team_instructions(run_id INTEGER,seq INTEGER,text TEXT NOT NULL,PRIMARY KEY(run_id,seq));
"""


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def save(db, rid, key, state):
    db.execute(
        "INSERT OR REPLACE INTO team_turns VALUES(?,?,?)", (rid, key, encode(state))
    )


def load(db, rid, key):
    r = db.execute(
        "SELECT state FROM team_turns WHERE run_id=? AND session=?", (rid, key)
    ).fetchone()
    return json.loads(r[0]) if r else None


def rev(db, rid, job):
    row = db.execute(
        "SELECT revision,feedback FROM team_revisions WHERE run_id=? AND job=?",
        (rid, job),
    ).fetchone()
    return (row[0], json.loads(row[1])) if row else (1, [])


def record(db, rid, spec, targets):
    j = spec["id"]
    n, _ = rev(db, rid, j)
    snap = delivery(db, rid, j)
    snap.update(revision=n, return_to=targets)
    db.execute(
        "INSERT OR REPLACE INTO team_history VALUES(?,?,?,?)", (rid, j, n, encode(snap))
    )


def reroute(db, rid, jobs):
    # All writers in the previous wave have joined. Reopen authors and all
    # consumers of their results together, so no approval survives changed inputs.
    db.execute("BEGIN IMMEDIATE")
    rows = {
        r["job"]: r
        for r in db.execute(
            "SELECT job,status,verdict FROM team_jobs WHERE run_id=?", (rid,)
        )
    }
    feedback = {}
    sources = []
    for j in jobs:
        r = rows[j["id"]]
        if r["status"] != "done" or r["verdict"] != "changes_requested":
            continue
        n, _ = rev(db, rid, j["id"])
        raw = db.execute(
            "SELECT snapshot FROM team_history WHERE run_id=? AND job=? AND revision=?",
            (rid, j["id"], n),
        ).fetchone()
        if not raw:
            continue
        snap = json.loads(raw[0])
        targets = snap["return_to"]
        if not targets:
            continue
        sources.append(j["id"])
        for t in targets:
            feedback.setdefault(t, []).append(
                dict(
                    from_job=j["id"],
                    revision=n,
                    reason=snap["report"],
                    evidence=snap.get("check"),
                    target=t,
                )
            )
    if not sources:
        return False
    reopen(db, rid, jobs, rows, feedback)
    return True


def reopen(db, rid, jobs, rows, feedback):
    affected = set(feedback)
    for j in jobs:  # parse_plan guarantees topological order
        if affected.intersection(j["after"]):
            affected.add(j["id"])
    for j in jobs:
        name = j["id"]
        if name not in affected or rows[name]["status"] == "queued":
            continue
        n, _ = rev(db, rid, name)
        info = feedback.get(
            name, [{"updated_inputs": sorted(affected.intersection(j["after"]))}]
        )
        db.execute(
            "INSERT OR REPLACE INTO team_revisions VALUES(?,?,?,?)",
            (rid, name, n + 1, encode(info)),
        )
        db.execute(
            "UPDATE team_jobs SET status='queued',report='',verdict='' WHERE run_id=? AND job=?",
            (rid, name),
        )
        db.execute("DELETE FROM team_checks WHERE run_id=? AND job=?", (rid, name))
    return True


def messages(db, rid):
    return [
        f'{r[0]} v{r[1]} · {s["verdict"] or "entregado"}'
        + (
            (" · devolver a " + ", ".join(s["return_to"]) + ": " + s["report"][:1200])
            if s["return_to"]
            else ""
        )
        for r in db.execute(
            "SELECT job,revision,snapshot FROM team_history WHERE run_id=? ORDER BY rowid",
            (rid,),
        )
        for s in [json.loads(r[2])]
    ]
