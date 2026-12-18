"""Explicit operator review for changes outside the controller."""
from .workspace import digest, manifest, require, scoped, file_hash


def changes(s):
    root=s["binding"]["repo"]
    current=manifest(root)
    old=s["snapshot"]
    changed={name for name in set(old["dirty"]) | set(current["dirty"])
             if old["dirty"].get(name)!=current["dirty"].get(name)}
    baseline=current["head"]!=old["head"] or current["index"]!=old["index"]
    stale=set()
    for key,t in s["tasks"].items():
        if t["status"]!="verified" or not t["path"]:
            continue
        p=scoped(root,t["path"])
        if not p.is_file() or file_hash(p)!=t["stage"]:
            stale.add(key)
    while True:
        more={k for k,t in s["tasks"].items() if stale.intersection(t["deps"])}
        more.update(s["tasks"][k]["parent"] for k in stale if s["tasks"][k]["parent"])
        if more<=stale:
            break
        stale.update(more)
    return dict(current=current,previous=digest(old),revision=digest(current),
                baseline_changed=baseline,changed=sorted(changed),invalidated=sorted(stale))


def accept_changes(store, revision):
    with store.edit({"accept_revision":revision},"operator") as s:
        require(s["mode"]=="paused" and not s.get("recovery_review"),"Pause and review recovery first")
        require(all(a["state"]=="done" for a in s["actions"].values()),"Reconcile actions first")
        require(all(t["status"] in ("verified","failed","cancelled") for t in s["tasks"].values()),
                "Resolve or cancel pending work before accepting a different revision")
        audit=changes(s)
        require(revision==audit["revision"] and revision!=audit["previous"],"Review current changes first")
        if not s["binding"]["base"] and audit["current"]["head"]:
            s["binding"]["base"]=audit["current"]["head"]
        for key in audit["invalidated"]:
            s["tasks"][key].update(status="failed",reason="evidence superseded by workspace change")
        for x in s["knowledge"]:
            if x["kind"]!="requirement" or audit["baseline_changed"]:
                x["verified"]=False
        s["snapshot"]=audit["current"]
        s.pop("suite_run",None)
        s["decisions"].append(dict(operator=s["operator"],review=revision,invalidated=audit["invalidated"]))
