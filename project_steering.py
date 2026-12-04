"""NA-09.4a: apply owner-classified intents to one objective.

Scope and graph versions are checked atomically. Holds preserve historical
acceptance while fencing future task readiness. No mission effect yet.
"""
from project_kernel import canonical,clean,ident,require
from project_task_graph import key,number,validate_graph

KINDS=frozenset(("requirement","direction","prohibition","preference","assignment"))
MAX_REQUIREMENTS=32


def version(v):
    require(type(v) is int and 0<=v<1<<62,"steering_version")
    return v


class Steering:
    def __init__(self,graph,inbox):
        self.graph,self.inbox=graph,inbox
        self.kernel=graph.kernel

    def _current(self,db,oid,owner,policy,graph_rev,steer_rev):
        o=self.graph._objective(db,oid,owner,policy,writable=True)
        rev,tasks=self.graph._load(db,oid)
        state=self.graph.steering_state(db,oid)
        require(rev==graph_rev and state["revision"]==steer_rev,"steering_stale")
        validate_graph(tasks)
        return o,tasks,state

    def _record(self,db,oid,graph_rev,steer_rev,kind,body,intent_id,owner,chat,msg,now):
        sr=steer_rev+1
        gr=graph_rev+1
        db.execute("INSERT INTO project_steering_events VALUES (?,?,?,?,?)",
            (oid,sr,intent_id,kind,canonical(body)))
        db.execute("""INSERT INTO project_task_heads VALUES (?,?)
            ON CONFLICT(objective_id) DO UPDATE SET revision=excluded.revision""",(oid,gr))
        patch=dict(base_revision=graph_rev,ops=[],steering_event=kind,steering_revision=sr)
        db.execute("INSERT INTO project_task_revisions VALUES (?,?,?,?,?,?,?)",
            (oid,gr,canonical(patch),owner,chat,msg,now))
        from project_mission_fence import invalidate
        invalidate(db,now)
        return str(sr)

    def apply(self,oid,iid,graph_rev,steer_rev,targets,*,owner,policy,message_id):
        oid,iid=ident(oid),ident(iid)
        graph_rev,steer_rev=version(graph_rev),version(steer_rev)
        if targets!="*":
            require(isinstance(targets,list) and 1<=len(targets)<=64,"steering_targets")
            targets=[key(k) for k in targets]
            require(len(set(targets))==len(targets),"steering_duplicate_target")
            targets=sorted(targets)
        request=dict(objective_id=oid,intent_id=iid,graph_revision=graph_rev,
            steering_revision=steer_rev,targets=targets)
        def apply(db,now):
            o,tasks,state=self._current(db,oid,owner,policy,graph_rev,steer_rev)
            v=self.inbox._view(db,iid,owner,policy)
            c=v["interpretation"]
            require(v["project_id"]==o["project_id"] and v["scope_current"],"steering_intent_scope")
            require(c is not None and c["source"]=="owner" and c["kind"] in KINDS,"steering_owner_classification")
            require(len(state["requirements"])<MAX_REQUIREMENTS,"steering_capacity")
            require(not db.execute("SELECT 1 FROM project_steering_events WHERE objective_id=? AND intent_id=?",
                (oid,iid)).fetchone(),"steering_already_applied")
            selected=set(k for k,t in tasks.items() if t["state"]!="cancelled") if targets=="*" else set(targets)
            require(all(k in tasks and tasks[k]["state"]!="cancelled" for k in selected),"steering_unknown_target")
            affected=set(selected)
            # Descendants of affected tasks must be re-evaluated too.
            # Traverse through cancelled nodes but do not place holds on them.
            while True:
                more={k for k,t in tasks.items() if set(t["depends_on"]) & affected}
                if more<=affected:
                    break
                affected|=more
            held=sorted(k for k in affected if tasks[k]["state"]!="cancelled")
            body=dict(intent_id=iid,kind=c["kind"],summary=c["summary"],
                owner_classification_source=c["source_seq"],targets=targets,affected=held,
                revision=steer_rev+1)
            for k in held:
                db.execute("""INSERT INTO project_steering_holds VALUES (?,?,?)
                    ON CONFLICT(objective_id,task_key) DO UPDATE SET revision=excluded.revision""",
                    (oid,k,steer_rev+1))
            return self._record(db,oid,graph_rev,steer_rev,"apply",body,iid,owner,policy.chat_id,message_id,now)
        return int(self.kernel.change(owner,policy,message_id,"steering_applied",request,apply))

    def review(self,oid,k,graph_rev,steer_rev,reason,*,owner,policy,message_id):
        oid,k=ident(oid),key(k)
        graph_rev,steer_rev=version(graph_rev),version(steer_rev)
        reason=clean(reason,600)
        request=dict(objective_id=oid,key=k,graph_revision=graph_rev,steering_revision=steer_rev,reason=reason)
        def apply(db,now):
            _,tasks,state=self._current(db,oid,owner,policy,graph_rev,steer_rev)
            require(k in tasks and k in state["holds"],"steering_not_held")
            db.execute("DELETE FROM project_steering_holds WHERE objective_id=? AND task_key=?",(oid,k))
            body=dict(key=k,reason=reason,reviewed_hold_revision=state["holds"][k])
            return self._record(db,oid,graph_rev,steer_rev,"review",body,None,owner,policy.chat_id,message_id,now)
        return int(self.kernel.change(owner,policy,message_id,"steering_reviewed",request,apply))

    def status(self,oid,*,owner,policy):
        self.kernel.scope(owner,policy)
        with self.kernel.transaction() as db:
            o=self.graph._objective(db,oid,owner,policy)
            graph_rev,_=self.graph._load(db,oid)
            return dict(objective=o,graph_revision=graph_rev,**self.graph.steering_state(db,oid),
                execution_authorized=False)


def command(steering,verb,arg,*,owner,policy,message_id):
    args=dict(owner=owner,policy=policy)
    if verb=="steering":
        v=steering.status(arg.strip(),**args)
        lines=[f'Graph revision {v["graph_revision"]} · steering revision {v["revision"]}',
            "Review holds: "+(", ".join(sorted(v["holds"])) or "-"),
            f'Applied requirements: {len(v["requirements"])} (latest 5)']
        lines.extend(f'{x["revision"]} · {x["kind"]} · {x["summary"][:300]}' for x in v["requirements"][-5:])
        return "\n".join(lines)+"\nApplied holds may invalidate exactly bound missions when enabled."
    head,sep,tail=arg.partition("|")
    words=head.split()
    require(sep and len(words)==4,"steering_syntax")
    oid,ref,gr,sr=words
    write=dict(**args,message_id=message_id)
    if verb=="steer":
        targets="*" if tail.strip()=="*" else [x.strip() for x in tail.split(",")]
        revision=steering.apply(oid,ref,number(gr),number(sr),targets,**write)
    else:
        require(verb=="review-task","steering_syntax")
        revision=steering.review(oid,ref,number(gr),number(sr),tail,**write)
    return f"Steering revision {revision} recorded · task metadata recorded; inspect mission status separately"
