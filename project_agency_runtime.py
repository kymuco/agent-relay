"""NA-09.6e: one bounded automatic admission per Host tick.

No model calls, remote operations, or in-memory authority. Existing
planning/native lanes consume the atomically admitted child.
"""
from project_agency_planning import admit as admit_plan
from relay_logging import LOG


class ActivityRuntime:
    def __init__(self,discovery,admission):
        self.discovery,self.admission=discovery,admission

    def tick(self,policy,*,plan_idle,mission_idle):
        if not policy.project_agency_enabled or not policy.agency_runtime_enabled:
            return None
        if not plan_idle and not mission_idle:
            return None
        for v in self.discovery.discover(policy,automatic=True):
            c=v["candidate"]
            kind=c["kind"]
            if (kind=="plan" and not plan_idle) or (kind=="mission" and not mission_idle):
                continue
            args=(v["grant_id"],c["opportunity"],c["context_sha256"])
            kw=dict(owner=v["owner"],policy=policy,automatic=True)
            # A mismatch rolls back the debit; don't guess or retry against
            # another context in this tick. The next snapshot is independent.
            if kind=="plan":
                oid=admit_plan(self.discovery,*args,**kw)
                if v["reason"]=="planning_failure_recovery":
                    LOG.info("Planning recovery · new budgeted proposal admitted · %s",oid)
            else:
                oid=self.admission.admit(*args,**kw)["mission_id"]
                if v["reason"]=="ready_task_continuation":
                    LOG.info("Adaptive planning · approved plan continued after settled result · %s",oid)
            return dict(kind=kind,operation_id=oid,grant_id=v["grant_id"],
                opportunity=c["opportunity"],execution_observed=False)
        return None
