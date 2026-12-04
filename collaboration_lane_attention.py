"""Local durable arbitration of the shared collaboration client.

Slots are observations, not permission, model budget or execution leases.
The Host still owns all admission and effects. Native mission progression,
Telegram control and independent read-only observation are not gated here.
"""
from contextlib import closing

LANES=("shared","dynamic","project","natural")


def select(store, enabled):
    """Reserve one least-recently selected configured lane, before external I/O.

    Record even an idle or failed visit; a restart cannot pin the first lane.
    A disabled lane is never selected. The table has at most four rows.
    """
    enabled=frozenset(enabled)
    if not enabled<=set(LANES):
        raise ValueError("unknown collaboration attention lane")
    if not enabled:
        return None
    with closing(store.connect()) as db,db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS collaboration_lane_attention(
            lane TEXT PRIMARY KEY,last_slot INTEGER NOT NULL,visits INTEGER NOT NULL)""")
        last=dict(db.execute("SELECT lane,last_slot FROM collaboration_lane_attention"))
        lane=min(enabled,key=lambda x:(last.get(x,0),LANES.index(x)))
        slot=max(last.values(),default=0)+1
        db.execute("""INSERT INTO collaboration_lane_attention VALUES (?,?,1)
            ON CONFLICT(lane) DO UPDATE SET last_slot=excluded.last_slot,
            visits=collaboration_lane_attention.visits+1""",(lane,slot))
        return lane
