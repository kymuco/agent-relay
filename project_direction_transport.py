"""NA-09.7b2a: bounded GitHub reconciliation and one-shot vote publication."""
from collaboration_natural import surface,comment
from project_kernel import require


def scan_one(direction,adapter,policy,*,permitted,admit):
    target=direction.next_scan(policy)
    if target is None or not permitted():
        return None
    pid,owner,m=target
    state="unavailable"
    try:
        repo=adapter.identity(m,permitted)
        path=f"/repos/{repo}/issues/{m['number']}"
        issue=surface(repo,adapter.get(path,permitted)[0])
        require(issue["number"]==m["number"],"direction_route")
        rows=[]
        complete=False
        for page in (1,2):
            data,link=adapter.get(f"{path}/comments?per_page=50&page={page}",permitted)
            require(isinstance(data,list) and len(data)<=50 and isinstance(link,str),"direction_scan_page")
            for raw in data:
                r=comment(repo,raw,issue)
                rows.append(dict(remote_id=r["remote_id"],author_id=r["author_id"],body=raw.get("body")))
            if 'rel="next"' not in link:
                complete=True
                break
        if not complete or issue["state"]!="open":
            state="incomplete"
        else:
            state="conflict"
            if not permitted():
                return None
            reservation=admit(lambda:direction.observe_scan(pid,owner,rows,policy,
                reserve=direction.publish_enabled))
            if reservation and permitted():
                from project_direction_outbox import live
                # No remote request under the control lock. A claimed send
                # is uncertain until a subsequent complete GET scan.
                if admit(lambda:live(direction,reservation,policy)) and permitted():
                    try:
                        adapter.request(path+"/comments",{"body":reservation["body"]})
                    except Exception:
                        return "publication_uncertain"
                    return "publication_unconfirmed"
            return "observed" if permitted() else None
    except (ValueError,TypeError,KeyError,RuntimeError,OSError) as exc:
        # No retry or write to GitHub. The journal transaction rolls back.
        pass
    if permitted():
        admit(lambda:direction.scan_failure(pid,owner,policy,state))
    return state
