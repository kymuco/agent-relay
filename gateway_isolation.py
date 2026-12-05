"""SEC-02e2a: fail closed at opaque CWA and local execution boundaries.

A protected profile cannot selectively trust CWA for another repository:
connector privileges are not visible to the Host. Disable all opaque
clients before constructing any lane. Keep identity relationships (shared
clients stay shared), but retain no reference to the original clients.
This is an interim containment mode, not a functional cognition migration.
"""
class DisabledCWA:
    __slots__=()

    def send(self,*args,**kwargs):
        raise ValueError("gateway_opaque_cwa_denied")


def isolate_clients(*clients):
    isolated={}
    result=[]
    for client in clients:
        if client is None:
            result.append(None)
        else:
            key=id(client)
            if key not in isolated:
                isolated[key]=DisabledCWA()
            result.append(isolated[key])
    return tuple(result)


def isolated(host):
    return vars(host).get("_gateway_cwa_blocked") is True


def validate_profile(config):
    # A local test process has the OS authority of Host today. Even a
    # read-only test plan can run arbitrary repository code.
    if (config.work_executor!="github" or config.work_local_verify
            or config.work_workspace_root or config.work_local_tests
            or config.work_codex_diagnostics or config.work_feedback_projects):
        raise ValueError("gateway_profile_requires_no_local_execution_or_feedback")
