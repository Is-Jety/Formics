"""Controller-owned recovery. No provider, task dispatch or external effects."""
import contextlib
import json
import shutil
from pathlib import Path
from .workspace import binding, check, digest, encode, manifest, require, copy_verified
from .store import connect, decode, latest, packet, path_for, restore, save, uid


def brief(s, limit=9000):
    """Bound optional details, retain references and preserve mandatory instructions."""
    p = packet(s)
    summary = {k: p[k] for k in (
        "id", "generation", "cursor", "checkpoint_digest", "revision", "manifest", "changed",
        "goal", "constraints", "last", "remaining", "mode", "next")}
    summary["schema"] = s["schema"]
    summary["cutoff"] = s["cutoff"]
    summary["counts"] = {k: len(p[k]) for k in ("pending", "questions", "tasks", "uncertain")}
    details = {
        "uncertain": p["uncertain"],
        "pending": list(p["pending"]),
        "questions": [q["id"] for q in p["questions"]],
        "running": [k for k, t in s["tasks"].items() if t["status"] in ("running", "validating")],
        "verified": [(k, t.get("evidence")) for k, t in s["tasks"].items() if t["status"] == "verified"],
        "decisions": p["decisions"],
    }
    summary["pages"] = {k: {"count": len(v), "hash": digest(v)} for k, v in details.items()}
    require(len(encode(summary)) <= limit, "Mandatory context exceeds capacity. Narrow the assignment")
    for key, values in details.items():
        if len(encode({**summary, key: values})) <= limit:
            summary[key] = values
    return summary


def restate(summary):
    """Deterministic replacement session contract, also usable by a scripted candidate."""
    return {k: summary[k] for k in ("id", "checkpoint_digest", "goal", "constraints", "last",
                                    "remaining", "pages", "next", "cursor", "mode")}


def verify_candidate(store, snapshot, candidate, limit):
    summary = brief(snapshot, limit)
    require(not summary["changed"], "Review changed workspace first")
    expected = encode(restate(summary))
    response = candidate(json.loads(encode(summary)))
    require(encode(response) == expected, "Candidate contradicted checkpoint")
    verify_objects(store,snapshot)
    return summary


def verify_objects(store,snapshot):
    refs=set()
    refs.update(r['stage'] for r in snapshot.get('reviews',{}).values())
    if snapshot.get('last_playable'):
        refs.add(snapshot['last_playable']['exe'])
    for group in ('approved','silent'):
        refs.update(snapshot.get('player',{}).get(group,{}).values())
    for item in [snapshot["last"], *snapshot["queue"]]:
        if isinstance(item,dict) and "object" in item:
            refs.add(item["object"])
    for t in snapshot["tasks"].values():
        for field in ("stage", "original", "evidence"):
            if t.get(field):
                refs.add(t[field])
        if t.get("integration_test"):
            require(t["integration_test"]["source"] == t["stage"], "Invalid test evidence")
    for x in snapshot["knowledge"]:
        refs.add(x["source"])
        refs.update(h for _,h in x["sections"])
    for ref in refs:
        store.get(ref)
    return refs


def verify_history(store):
    """Read a consistent snapshot without granting any owner a lease."""
    objects=set()
    with contextlib.closing(connect(store.path)) as db:
        db.execute("begin")
        require(db.execute("pragma integrity_check").fetchone()==("ok",),"SQLite integrity failure")
        require(not db.execute("pragma foreign_key_check").fetchall(),"Broken event links")
        s=latest(db,store.name)
        count=0
        cache={}
        for seq,payload,h,revision,body in db.execute(
                "select seq,payload,hash,revision,body from checkpoints join events using(seq) order by seq").fetchall():
            count+=1
            cp=decode(payload,db,cache)
            require(seq==count==cp["cursor"] and cp["id"]==s["id"] and cp["schema"]==1
                    and digest(cp)==h and cp["snapshot"]==json.loads(revision),"Invalid checkpoint history")
            event=json.loads(body)
            if isinstance(event,dict) and "object" in event:
                store.get(event["object"])
                objects.add(event["object"])
            if "event_digest" in cp:
                require(cp["event_digest"]==digest(event),"Event payload mismatch")
            objects.update(verify_objects(store,cp))
        require(count==s["cursor"],"Missing events")
    graph=store.folder/"graph.sqlite"
    if graph.exists():
        with contextlib.closing(connect(graph)) as db:
            require(db.execute("pragma integrity_check").fetchone()==("ok",),"Invalid graph database")
    return dict(project=s["id"],checkpoints=count,objects=len(objects),graph=graph.exists(),
                changed=manifest(s["binding"]["repo"],rust_outputs=bool(s.get('rust_gate')))!=s["snapshot"],mode=s["mode"])


def recover(src, dest, name, project_id):
    """Build a separate, paused registry. Never modify the prior checkout or its state."""
    dest = Path(dest).resolve()
    src = Path(src).resolve(strict=True)
    require(not dest.exists() and not dest.is_relative_to(src), "Use a separate new recovery directory")
    restored = restore(src, dest / "verified")
    with contextlib.closing(connect(restored / "ledger.sqlite")) as db:
        row = db.execute("select name,id from registry").fetchone()
        require(row == (name, project_id), "Backup project identity mismatch")
        s = latest(db, name, check_binding=False)
    repo = dest / "repo"
    copy_verified(restored / "repo", repo)
    new = binding(repo)
    previous = s["binding"]
    require(previous["branch"] == new["branch"], "Recovered branch mismatch")
    new["base"] = previous["base"]
    check(new)
    current = manifest(repo)
    require(current == s["snapshot"] or any(a["state"] in ("started", "uncertain")
            for a in s["actions"].values()), "Snapshot drift. Inspect verified copy before recovery")
    folder = path_for(name, dest / "state")
    folder.mkdir(parents=True, mode=0o700)
    copy_verified(restored / "objects", folder / "objects")
    for filename in ("ledger.sqlite", "graph.sqlite", "assets.sqlite"):
        if (restored / filename).exists():
            shutil.copy2(restored / filename, folder / filename)
    with contextlib.closing(connect(folder / "ledger.sqlite", True)) as db, db:
        db.execute("begin immediate")
        s = latest(db, name, check_binding=False)
        original = digest(s)
        # Never act on the source project's linked checkouts after restoring.
        if s.get('worktrees'):
            s['prior_worktrees']=s.pop('worktrees')
            for task in s['tasks'].values():
                if task.pop('slot',None) and task['status'] not in ('failed','cancelled','verified'):
                    task.update(status='blocked',reason='Revalidate restored worktree')
                    if task.get('operation'):
                        s['approvals'][task['operation']]['decision']='revoked'
        s.update(binding=new, mode="paused", owner="", lease=0, cutoff=s["cursor"],
                 generation=s["generation"] + 1, context_used=0, cursor=s["cursor"] + 1,
                 recovery_review=original)
        for a in s["actions"].values():
            if a["state"] == "started":
                a["state"] = "uncertain"
        for approval in s["approvals"].values():
            if not approval["consumed"] and approval["decision"] == "approved":
                approval["decision"] = "pending"
        for t in s["tasks"].values():
            if t["status"] in ("running", "validating"):
                if t["owner"] in s["usage"]:
                    s["usage"][t["owner"]]["state"] = "interrupted"
                t.update(owner="", status="blocked", reason="interrupted")
        save(db, s, uid(), "operator", {"restored_from": original, "prior_repo": previous["repo"]})
        latest(db, name)
    return {"project": name, "id": project_id, "home": str(folder.parent), "repo": str(repo),
            "review": original, "mode": "paused"}
