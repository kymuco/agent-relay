"""Factory-10.1c: verified source context for protected agency planning.

This is a read-only observation, not a new grant, worker or remote lock.
Only existing owner-scoped regular UTF-8 files at the pinned root are read.
"""
from types import SimpleNamespace

from capability_gateway import MAX_FILE_BYTES
from github_gateway_read import (
    BLOB, TREE, DIRECTORY, REGULAR, MAX_TREE_READS, checked_entries, oid,
)
from project_kernel import canonical, require
from project_gateway_scope import registered_for_objective, normalize
from project_intent_cognition import digest

MAX_FILES = 8
MAX_SOURCE_BYTES = 48000


def scope_context(db, project, owner, policy, agent_id, *, objective_id):
    from project_mission_fence import exists
    if not any((alias, repo) == (project["alias"], project["repository"])
               for alias, repo, _ in policy.agency_gateway_projects):
        return None
    if not exists(db, "project_gateway_scopes") or not db.execute(
            "SELECT 1 FROM project_gateway_scopes WHERE project_id=?",
            (project["id"],)).fetchone():
        return None
    body, sha = registered_for_objective(db, project["id"], objective_id, owner, policy.chat_id, agent_id)
    scope = body["scope"]
    require((project["alias"], project["repository"], scope["repository_id"])
            in policy.agency_gateway_projects, "planning_gateway_route_changed")
    return dict(repository=body["repository"], scope_sha256=sha, **scope)


def required(claim):
    return "gateway_scope" in claim["context"] and "agency_origin" in claim


def validate_snapshot(contract, snapshot):
    require(type(snapshot) is dict and set(snapshot) == {
        "schema", "contract", "files", "execution_authorized"
    } and snapshot["schema"] == "project.gateway-planning-source.v1"
        and snapshot["contract"] == contract
        and snapshot["execution_authorized"] is False,
        "planning_source_contract")
    scope = normalize({key: contract[key] for key in
                       ("repository_id", "base", "base_tree", "paths")})
    files = snapshot["files"]
    require(type(files) is list and 1 <= len(files) <= MAX_FILES
            and all(type(f) is dict and set(f) == {"path", "blob_sha", "text"}
                    and type(f["path"]) is str and type(f["text"]) is str for f in files)
            and [f["path"] for f in files] == scope["paths"], "planning_source_paths")
    for f in files:
        raw = f["text"].encode("utf-8")
        require(len(raw) <= MAX_FILE_BYTES and oid("blob", raw) == f["blob_sha"],
                "planning_source_blob")
    require(len(canonical(snapshot).encode("utf-8")) <= MAX_SOURCE_BYTES,
            "planning_source_budget")
    return digest(snapshot)


def observe(adapter, contract, *, permitted):
    """Run outside journal/control locks; no model-supplied queries or paths."""
    scope = normalize({key: contract[key] for key in
                       ("repository_id", "base", "base_tree", "paths")})
    require(len(scope["paths"]) <= MAX_FILES, "planning_source_file_budget")
    repo = SimpleNamespace(repository=contract["repository"],
                           repository_id=scope["repository_id"])
    root = adapter.project_root(repo.repository, repo.repository_id,
                                scope["base"], scope["base_tree"], permitted=permitted)
    require(root is not None, "planning_source_root_unavailable")
    rid = root["repository_node_id"]
    cache = {}

    def query(query_text, sha):
        require(permitted() is True, "planning_source_authority_changed")
        data = adapter._query(query_text, dict(repo=rid, oid=sha))
        require(permitted() is True, "planning_source_authority_changed")
        return adapter._repository(data.get("node"), repo, rid).get("object")

    def tree(sha):
        if sha not in cache:
            require(len(cache) < MAX_TREE_READS, "planning_source_tree_budget")
            cache[sha] = checked_entries(query(TREE, sha), sha)
        return cache[sha]

    files = []
    for path in scope["paths"]:
        current = scope["base_tree"]
        parts = path.split("/")
        for i, part in enumerate(parts):
            candidates = [r for r in tree(current)
                          if r[0].casefold().rstrip(". ") == part.casefold()]
            require(len(candidates) == 1 and candidates[0][0] == part,
                    "planning_source_path")
            _, mode, current = candidates[0]
            require(mode == (REGULAR if i == len(parts)-1 else DIRECTORY),
                    "planning_source_mode")
        obj = query(BLOB, current)
        require(type(obj) is dict and obj.get("__typename") == "Blob"
                and obj.get("oid") == current and obj.get("isBinary") is False
                and obj.get("isTruncated") is False and type(obj.get("text")) is str,
                "planning_source_text")
        raw = obj["text"].encode("utf-8")
        require(type(obj.get("byteSize")) is int and obj["byteSize"] == len(raw)
                and len(raw) <= MAX_FILE_BYTES and oid("blob", raw) == current,
                "planning_source_blob")
        files.append(dict(path=path, blob_sha=current, text=obj["text"]))
        require(sum(len(f["text"].encode("utf-8")) for f in files) <= MAX_SOURCE_BYTES,
                "planning_source_budget")
    # Check the pinned ref again after observing the immutable file bodies.
    last = adapter.project_root(repo.repository, repo.repository_id,
                                scope["base"], scope["base_tree"], permitted=permitted)
    require(last == root and permitted() is True, "planning_source_root_changed")
    snapshot = dict(schema="project.gateway-planning-source.v1", contract=contract,
                    files=files, execution_authorized=False)
    validate_snapshot(contract, snapshot)
    return snapshot


def validate_ops(context, ops):
    """Independent fixed-root tasks cannot reuse another task's write paths.

    This guards model-generated patches only; it does not change historical
    graph metadata, grant scope, or ordinary owner task edits.
    """
    allowed = set(context["gateway_scope"]["paths"])
    existing = {task["key"]: task for task in context["tasks"]}
    paths = {key: set(task.get("gateway_paths", []))
             for key, task in existing.items()}
    for op in ops:
        key = op["key"]
        selected = set(op.get("gateway_paths", []))
        require(bool(selected) and selected <= allowed and not op["depends_on"],
                "planning_gateway_task_scope")
        if op["op"] == "revise":
            require(key in existing and existing[key]["state"] == "open"
                    and selected == paths[key], "planning_gateway_revision_scope")
        require(not any(selected & other for k, other in paths.items() if k != key),
                "planning_gateway_overlap")
        paths[key] = selected
