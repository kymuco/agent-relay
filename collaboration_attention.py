"""NA-08.15.1 — durable fair selection of independent dynamic objectives.

One serial collaboration lane. Selection is a scheduling observation, not
authority to execute, publish, or spend a model turn. No priority inference.
"""
from contextlib import closing
from collaboration_protocol import decode,encode
from collaboration_commitments import require,overlap

MAX_ACTIVE=4


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS dynamic_attention(
        objective_id TEXT PRIMARY KEY,last_slot INTEGER NOT NULL,
        selected_at INTEGER NOT NULL,visits INTEGER NOT NULL)""")


def check_registration(db,m,routes,*,generation,now,multiple):
    others=[]
    for raw,route_raw in db.execute("""SELECT o.body,n.routes FROM dynamic_objectives o
        JOIN dynamic_negotiation n ON n.objective_id=o.id WHERE o.closed=0 AND o.generation=? AND o.deadline>?""",
        (generation,now)):
        other=decode(raw)
        if other["id"]==m["id"]:
            continue
        others.append(other)
        require(multiple,"dynamic_pilot_busy")
        if other["repository_id"]==m["repository_id"]:
            require(not set(routes).intersection(decode(route_raw)),"attention_route_overlap")
            require(not any(overlap(a,b) for a in m["paths"] for b in other["paths"]),
                    "attention_path_overlap")
            # Each objective's selected CI workflow is protected from
            # another locally authorized objective's write scope.
            for left,right in ((m,other),(other,m)):
                if "chain" in left:
                    require(not any(overlap(left["chain"]["ci"]["path"],p) for p in right["paths"]),
                            "attention_ci_overlap")
    require(len(others)<MAX_ACTIVE,"attention_objective_limit")


def select(adapter,generation,owners):
    with closing(adapter.store.connect()) as db,db:
        db.execute("BEGIN IMMEDIATE")
        eligible=[]
        for (oid,) in db.execute("SELECT objective_id FROM dynamic_negotiation ORDER BY objective_id"):
            s=adapter.neg._scope(db,oid,generation,owners)
            if not s or s["manifest"]["repository"] not in adapter.store.repositories:
                continue
            row=db.execute("SELECT last_slot FROM dynamic_attention WHERE objective_id=?",(oid,)).fetchone()
            eligible.append((row[0] if row else 0,oid))
        if not eligible:
            return None
        _,oid=min(eligible)
        slot=db.execute("SELECT coalesce(max(last_slot),0)+1 FROM dynamic_attention").fetchone()[0]
        db.execute("""INSERT INTO dynamic_attention VALUES (?,?,?,1)
            ON CONFLICT(objective_id) DO UPDATE SET last_slot=excluded.last_slot,
            selected_at=excluded.selected_at,visits=dynamic_attention.visits+1""",
            (oid,slot,int(adapter.clock())))
        return oid
