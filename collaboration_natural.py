"""NA-08.12.1 — bounded natural GitHub observation, not a formal inbox.

GET only. Remote text is data, even from a configured peer. No v1 parser,
model invocation, commitment, wake, reply, work, or remote mutation.
"""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timezone
import hashlib
from pathlib import Path
import re
import sqlite3

from collaboration_protocol import AGENT_RE, REPO_RE, ProtocolError, matches, encode, decode

API = "https://api.github.com"
PAGE_SIZE = 30
MAX_PAGES = 2
MAX_UNINDEXED = 8
MAX_BODY_BYTES = 12000
MAX_REVISIONS = 20000
MAX_REPOS = 8
MARKER = re.compile(r"agentrelay-v[0-9]+\s*:", re.IGNORECASE)


def require(condition, code):
    if not condition:
        raise ProtocolError(code)


def positive(value):
    return type(value) is int and 0 < value <= (1<<63)-1


def timestamp(value):
    require(isinstance(value,str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z",value),
            "natural_timestamp")
    try:
        datetime.strptime(value,"%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        raise ProtocolError("natural_timestamp") from None
    return value


def route(value,expected):
    return isinstance(value,str) and value.casefold()==expected.casefold()


def content(body):
    # Store exact UTF-8 digest, not a silently truncated body. A marker is
    # classified only lexically; never decoded or passed into v1 admission.
    require(body is None or isinstance(body,str),"natural_body")
    if body is None:
        return dict(text=None,body_sha256=None,body_state="absent")
    raw=body.encode("utf-8")
    state=("protocol_marker" if MARKER.search(body) else
           "over_limit" if len(raw)>MAX_BODY_BYTES else "natural")
    return dict(text=body if state=="natural" else None,
                body_sha256=hashlib.sha256(raw).hexdigest(),body_state=state)


def author(row):
    user=row.get("user")
    # Deleted users may be absent; do not infer identity from login/text.
    if user is None:
        return None
    require(isinstance(user,dict) and positive(user.get("id")),"natural_author")
    return user["id"]


def common(row):
    require(isinstance(row,dict) and positive(row.get("id")),"natural_object_id")
    created,updated=timestamp(row.get("created_at")),timestamp(row.get("updated_at"))
    require(created<=updated,"natural_timestamp_order")
    return dict(remote_id=row["id"],author_id=author(row),created_at=created,updated_at=updated)


def surface(repo,row):
    result=common(row)
    number=row.get("number")
    require(positive(number) and route(row.get("url"),f"{API}/repos/{repo}/issues/{number}")
            and route(row.get("repository_url"),f"{API}/repos/{repo}"),"natural_surface_route")
    kind="pr" if "pull_request" in row else "issue"
    if kind=="pr":
        pr=row["pull_request"]
        require(isinstance(pr,dict) and route(pr.get("url"),f"{API}/repos/{repo}/pulls/{number}"),
                "natural_pr_route")
    require(row.get("state") in ("open","closed") and isinstance(row.get("title"),str)
            and len(row["title"].encode("utf-8"))<=1024,"natural_surface_shape")
    return dict(**result,object_kind="surface",surface_kind=kind,number=number,
                state=row["state"],title=row["title"],**content(row.get("body")))


def comment_number(repo,row):
    require(isinstance(row,dict),"natural_comment_shape")
    url=row.get("issue_url")
    prefix=f"{API}/repos/{repo}/issues/"
    require(isinstance(url,str) and url.casefold().startswith(prefix.casefold()),"natural_comment_route")
    suffix=url[len(prefix):]
    require(re.fullmatch(r"[1-9][0-9]{0,18}",suffix) is not None and positive(int(suffix)),
            "natural_comment_route")
    return int(suffix)


def comment(repo,row,target):
    result=common(row)
    number=comment_number(repo,row)
    require(number==target["number"] and route(row.get("url"),
            f"{API}/repos/{repo}/issues/comments/{result['remote_id']}"),"natural_comment_route")
    return dict(**result,object_kind="comment",surface_kind=target["surface_kind"],
                number=number,**content(row.get("body")))


def review_number(repo,row):
    require(isinstance(row,dict),"natural_review_shape")
    url=row.get("pull_request_url")
    prefix=f"{API}/repos/{repo}/pulls/"
    require(isinstance(url,str) and url.casefold().startswith(prefix.casefold()),
            "natural_review_route")
    suffix=url[len(prefix):]
    require(re.fullmatch(r"[1-9][0-9]{0,18}",suffix) is not None and positive(int(suffix)),
            "natural_review_route")
    return int(suffix)


def review_comment(repo,row,target):
    result=common(row)
    number=review_number(repo,row)
    require(number==target["number"] and target["surface_kind"]=="pr"
            and route(row.get("url"),f"{API}/repos/{repo}/pulls/comments/{result['remote_id']}"),
            "natural_review_route")
    path=row.get("path")
    require(isinstance(path,str) and 0<len(path.encode("utf-8"))<=1024
            and not any(ord(c)<32 or ord(c)==127 for c in path),"natural_review_path")
    from collaboration_protocol import SHA_RE
    commit,original=row.get("commit_id"),row.get("original_commit_id")
    require(matches(commit,SHA_RE) and matches(original,SHA_RE),"natural_review_commit")
    line,original_line=row.get("line"),row.get("original_line")
    require(all(v is None or positive(v) for v in (line,original_line)),
            "natural_review_line")
    side=row.get("side")
    require(side is None or side in ("LEFT","RIGHT"),"natural_review_side")
    return dict(**result,object_kind="review_comment",surface_kind="pr",number=number,
                path=path,commit_sha=commit,original_commit_sha=original,
                line=line,original_line=original_line,side=side,
                **content(row.get("body")))


class NaturalStore:
    def __init__(self,path,agent,accounts,repositories):
        require(matches(agent,AGENT_RE) and agent in accounts and
                all(matches(k,AGENT_RE) and positive(v) for k,v in accounts.items()) and
                len(set(accounts.values()))==len(accounts),"natural_accounts")
        require(0<len(repositories)<=MAX_REPOS and all(matches(r,REPO_RE) for r in repositories),
                "natural_repositories")
        self.repositories=tuple(sorted({r.casefold() for r in repositories}))
        require(len(self.repositories)==len(repositories),"natural_duplicate_repository")
        self.agent=agent
        self.accounts=dict(accounts)
        self.mention_login=None
        self.review_repositories=frozenset()
        self.path=Path(path)
        require(not self.path.is_symlink(),"natural_state_path")
        self.path.parent.mkdir(parents=True,exist_ok=True)
        with closing(self.connect()) as db,db:
            db.execute("CREATE TABLE IF NOT EXISTS natural_identity (slot INTEGER PRIMARY KEY CHECK(slot=1),agent TEXT,account INTEGER)")
            db.execute("INSERT OR IGNORE INTO natural_identity VALUES (1,?,?)",(agent,accounts[agent]))
            require(db.execute("SELECT agent,account FROM natural_identity WHERE slot=1").fetchone()==
                    (agent,accounts[agent]),"natural_state_identity")
            db.execute("CREATE TABLE IF NOT EXISTS natural_repos (repo TEXT PRIMARY KEY,remote_id INTEGER NOT NULL)")
            db.execute("""CREATE TABLE IF NOT EXISTS natural_objects (
                repo TEXT,kind TEXT,remote_id INTEGER,number INTEGER,surface_kind TEXT,
                author_id INTEGER,created_at TEXT,PRIMARY KEY(repo,kind,remote_id))""")
            db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS natural_surface_number
                ON natural_objects(repo,number) WHERE kind='surface'""")
            db.execute("""CREATE TABLE IF NOT EXISTS natural_revisions (
                repo TEXT,kind TEXT,remote_id INTEGER,revision TEXT,updated_at TEXT,
                observed_at INTEGER,body BLOB,PRIMARY KEY(repo,kind,remote_id,revision))""")
            db.execute("""CREATE INDEX IF NOT EXISTS natural_revision_latest
                ON natural_revisions(repo,kind,remote_id,updated_at)""")
            db.execute("""CREATE TABLE IF NOT EXISTS natural_scans (
                repo TEXT PRIMARY KEY,attempted_at INTEGER NOT NULL,last_success INTEGER,
                status TEXT NOT NULL,detail BLOB)""")
            # Latest successful scan membership is distinct from immutable
            # revision history. Omitted objects are not inferred closed/deleted.
            db.execute("""CREATE TABLE IF NOT EXISTS natural_scan_members (
                repo TEXT,kind TEXT,remote_id INTEGER,revision TEXT,observed_at INTEGER,
                PRIMARY KEY(repo,kind,remote_id))""")
            db.execute("""CREATE TABLE IF NOT EXISTS factory_agreement_assessments (
                repo TEXT,repository_id INTEGER,surface_id INTEGER,peer TEXT,
                context_sha256 TEXT,recorded_at INTEGER,body BLOB NOT NULL,
                PRIMARY KEY(repo,repository_id,surface_id,peer,context_sha256))""")
            # A read-only bilateral interpretation consumes one exact observed
            # context before dispatch, even on a null or uncertain result.
            db.execute("""CREATE TABLE IF NOT EXISTS factory_agreement_attempts (
                repo TEXT,repository_id INTEGER,surface_id INTEGER,peer TEXT,
                context_sha256 TEXT,claimed_at INTEGER,state TEXT NOT NULL,
                PRIMARY KEY(repo,repository_id,surface_id,peer,context_sha256))""")
            # One contribution per local agent and observed surface. A later
            # interpretation or uncertain launch cannot silently reset the claim.
            db.execute("""CREATE TABLE IF NOT EXISTS factory_contributions (
                repo TEXT,repository_id INTEGER,surface_id INTEGER,body BLOB NOT NULL,
                PRIMARY KEY(repo,repository_id,surface_id))""")
            db.execute("""CREATE TABLE IF NOT EXISTS factory_result_exchange (
                repo TEXT,repository_id INTEGER,surface_id INTEGER,body BLOB NOT NULL,
                PRIMARY KEY(repo,repository_id,surface_id))""")
            db.execute("""CREATE TABLE IF NOT EXISTS factory_result_integrations (
                repo TEXT,repository_id INTEGER,surface_id INTEGER,body BLOB NOT NULL,
                PRIMARY KEY(repo,repository_id,surface_id))""")
            db.execute("""CREATE TABLE IF NOT EXISTS factory_collective_decisions (
                repo TEXT,repository_id INTEGER,surface_id INTEGER,body BLOB NOT NULL,
                PRIMARY KEY(repo,repository_id,surface_id))""")
            db.execute("""CREATE TABLE IF NOT EXISTS factory_collective_repairs (
                repo TEXT,repository_id INTEGER,surface_id INTEGER,body BLOB NOT NULL,
                PRIMARY KEY(repo,repository_id,surface_id))""")
            db.execute("""CREATE TABLE IF NOT EXISTS factory_revised_decisions (
                repo TEXT,repository_id INTEGER,surface_id INTEGER,body BLOB NOT NULL,
                PRIMARY KEY(repo,repository_id,surface_id))""")
            db.execute("""CREATE TABLE IF NOT EXISTS factory_resource_turns (
                id INTEGER PRIMARY KEY,repo TEXT NOT NULL,lane TEXT NOT NULL,
                reserved_at INTEGER NOT NULL)""")
            db.execute("""CREATE INDEX IF NOT EXISTS factory_resource_turn_time
                ON factory_resource_turns(reserved_at,repo)""")
            db.execute("""CREATE TABLE IF NOT EXISTS factory_project_initiatives (
                repo TEXT,repository_id INTEGER,body BLOB NOT NULL,
                PRIMARY KEY(repo,repository_id))""")
            db.execute("""CREATE TABLE IF NOT EXISTS factory_project_agenda (
                repo TEXT,repository_id INTEGER,body BLOB NOT NULL,
                PRIMARY KEY(repo,repository_id))""")
            db.execute("""CREATE TABLE IF NOT EXISTS factory_result_reviews (
                repo TEXT,repository_id INTEGER,surface_id INTEGER,pair_sha256 TEXT,
                body BLOB NOT NULL,PRIMARY KEY(repo,repository_id,surface_id))""")
            db.execute("""CREATE TABLE IF NOT EXISTS factory_idle_attention (
                repo TEXT,repository_id INTEGER,kind TEXT,remote_id INTEGER,revision TEXT,
                claimed_at INTEGER,state TEXT NOT NULL,
                PRIMARY KEY(repo,repository_id,kind,remote_id,revision))""")

    def connect(self):
        db=sqlite3.connect(self.path,timeout=2)
        db.execute("PRAGMA synchronous=FULL")
        return db

    def allowed(self,repo):
        require(isinstance(repo,str) and repo.casefold() in self.repositories,"natural_repo_denied")
        return repo.casefold()

    def next_repo(self):
        with closing(self.connect()) as db:
            attempts=dict(db.execute("SELECT repo,attempted_at FROM natural_scans"))
        return min(self.repositories,key=lambda r:(attempts.get(r,-1),r))

    def record(self,repo,repo_id,rows,detail,now):
        repo=self.allowed(repo)
        require(positive(repo_id),"natural_repo_identity")
        with closing(self.connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("INSERT OR IGNORE INTO natural_repos VALUES (?,?)",(repo,repo_id))
            require(db.execute("SELECT remote_id FROM natural_repos WHERE repo=?",(repo,)).fetchone()==(repo_id,),
                    "natural_repository_changed")
            db.execute("DELETE FROM natural_scan_members WHERE repo=?",(repo,))
            added=0
            for row in rows:
                key=(repo,row["object_kind"],row["remote_id"])
                # Author deletion/redaction is not a new identity. Fail closed
                # on any identity discrepancy rather than overwrite history.
                identity=(row["number"],row["surface_kind"],row["author_id"],row["created_at"])
                old=db.execute("""SELECT number,surface_kind,author_id,created_at
                    FROM natural_objects WHERE repo=? AND kind=? AND remote_id=?""",key).fetchone()
                require(old is None or old==identity,"natural_object_identity_changed")
                db.execute("INSERT OR IGNORE INTO natural_objects VALUES (?,?,?,?,?,?,?)",(*key,*identity))
                require(db.execute("""SELECT 1 FROM natural_objects WHERE repo=? AND kind=? AND remote_id=?""",key).fetchone(),
                        "natural_surface_identity_changed")
                raw=encode(row)
                revision=hashlib.sha256(raw).hexdigest()
                db.execute("INSERT INTO natural_scan_members VALUES (?,?,?,?,?)",
                           (*key,revision,now))
                added+=db.execute("INSERT OR IGNORE INTO natural_revisions VALUES (?,?,?,?,?,?,?)",
                                  (*key,revision,row["updated_at"],now,raw)).rowcount
            require(db.execute("SELECT count(*) FROM natural_revisions WHERE repo=?",(repo,)).fetchone()[0]
                    <=MAX_REVISIONS,"natural_retention_limit")
            status="partial" if detail["partial"] else "observed_window"
            db.execute("""INSERT INTO natural_scans VALUES (?,?,?,?,?)
                ON CONFLICT(repo) DO UPDATE SET attempted_at=excluded.attempted_at,
                last_success=excluded.last_success,status=excluded.status,detail=excluded.detail""",
                (repo,now,now,status,encode(detail)))
            return added

    def failure(self,repo,now):
        repo=self.allowed(repo)
        with closing(self.connect()) as db,db:
            db.execute("""INSERT INTO natural_scans VALUES (?,?,NULL,'failed',NULL)
                ON CONFLICT(repo) DO UPDATE SET attempted_at=excluded.attempted_at,status='failed'""",(repo,now))

    def context(self,repo,number,*,limit=12):
        """Bounded latest observed versions, not a complete thread or authority.

        At equal remote timestamp conflicting versions remain ambiguous.
        Older replays never replace newer observations. No deletion inference.
        """
        repo=self.allowed(repo)
        require(positive(number) and type(limit) is int and 1<=limit<=20,"natural_context")
        with closing(self.connect()) as db:
            db.execute("BEGIN")
            rows=db.execute("""SELECT o.kind,o.remote_id,o.author_id,o.surface_kind,
                    r.updated_at,count(*),min(r.body)
                FROM natural_objects o JOIN natural_revisions r
                ON r.repo=o.repo AND r.kind=o.kind AND r.remote_id=o.remote_id
                WHERE o.repo=? AND o.number=? AND o.kind IN ('surface','comment') AND r.updated_at=(
                    SELECT max(x.updated_at) FROM natural_revisions x
                    WHERE x.repo=o.repo AND x.kind=o.kind AND x.remote_id=o.remote_id)
                GROUP BY o.kind,o.remote_id
                ORDER BY CASE o.kind WHEN 'surface' THEN 0 ELSE 1 END,
                    r.updated_at DESC,o.remote_id DESC LIMIT ?""",(repo,number,limit+1)).fetchall()
            scan=db.execute("SELECT status,last_success FROM natural_scans WHERE repo=?",(repo,)).fetchone()
        observations=[]
        used=0
        by_id={v:k for k,v in self.accounts.items()}
        for kind,rid,aid,skind,updated,count,raw in rows[:limit]:
            if count!=1:
                item=dict(object_kind=kind,remote_id=rid,number=number,surface_kind=skind,
                          author_id=aid,updated_at=updated,text=None,body_state="ambiguous_revision")
            else:
                item=decode(raw)
            actor=by_id.get(aid)
            item.update(actor=actor,author_role=("self" if actor==self.agent else
                        "configured_peer" if actor else "unmapped"),authority="none")
            text=item.get("text")
            if text is not None:
                size=len(text.encode("utf-8"))
                if used+size>MAX_BODY_BYTES*2:
                    item["text"]=None
                    item["body_state"]="context_budget"
                else:
                    used+=size
            observations.append(item)
        return dict(repository=repo,number=number,observations=observations,
                    scan_status=scan[0] if scan else "not_observed",last_success=scan[1] if scan else None,
                    context_limited=len(rows)>limit or any(x["body_state"]=="context_budget" for x in observations),
                    history_complete=False,authority="none")

    def _agreement_context(self,db,repo,number,peer,now):
        """Exact bilateral, bounded current observation; no semantic authority."""
        if (peer==self.agent or peer not in self.accounts or not positive(number)
                or type(now) is not int):
            return None
        scan=db.execute("SELECT status,last_success,detail FROM natural_scans WHERE repo=?",
                        (repo,)).fetchone()
        identity=db.execute("SELECT remote_id FROM natural_repos WHERE repo=?",(repo,)).fetchone()
        if (not scan or not identity or scan[0] not in ("partial","observed_window")
                or type(scan[1]) is not int or not 0<=now-scan[1]<=900
                or not scan[2] or not self.mention_login
                or decode(scan[2]).get("mention_login")!=self.mention_login):
            return None
        rows=db.execute("""SELECT o.kind,o.remote_id,o.author_id,r.revision,r.body
            FROM natural_scan_members m JOIN natural_objects o
                ON o.repo=m.repo AND o.kind=m.kind AND o.remote_id=m.remote_id
            JOIN natural_revisions r ON r.repo=m.repo AND r.kind=m.kind
                AND r.remote_id=m.remote_id AND r.revision=m.revision
            WHERE m.repo=? AND m.observed_at=? AND o.number=?
                AND o.kind IN ('surface','comment')
                AND r.updated_at=(SELECT max(x.updated_at) FROM natural_revisions x
                    WHERE x.repo=o.repo AND x.kind=o.kind AND x.remote_id=o.remote_id)
                AND 1=(SELECT count(*) FROM natural_revisions x
                    WHERE x.repo=o.repo AND x.kind=o.kind AND x.remote_id=o.remote_id
                    AND x.updated_at=r.updated_at)
            ORDER BY CASE o.kind WHEN 'surface' THEN 0 ELSE 1 END,
                o.created_at,o.remote_id""",(repo,scan[1],number)).fetchall()
        # Do not infer agreement across a missing or ambiguous observed member.
        total=db.execute("""SELECT count(*) FROM natural_scan_members m JOIN natural_objects o
            ON o.repo=m.repo AND o.kind=m.kind AND o.remote_id=m.remote_id
            WHERE m.repo=? AND m.observed_at=? AND o.number=?
                AND o.kind IN ('surface','comment')""",(repo,scan[1],number)).fetchone()[0]
        if total!=len(rows) or not rows or rows[0][0]!="surface":
            return None
        _,surface_id,author_id,surface_rev,raw=rows[0]
        surface_row=decode(raw)
        if (surface_row["state"]!="open" or author_id not in
                (self.accounts[self.agent],self.accounts[peer])
                or surface_row.get("body_state") not in ("natural","absent")
                or len(surface_row.get("text") or "")>2000):
            return None
        if len(rows)>13:  # no silently truncated bilateral dialogue
            return None
        parties={self.accounts[self.agent]:self.agent,self.accounts[peer]:peer}
        comments=[]
        for kind,rid,aid,rev,raw in rows[1:]:
            row=decode(raw)
            # This slice is explicitly bilateral. Unknown or third-party
            # contributions and unreadable bodies cannot be silently ignored.
            if (aid not in parties or row.get("body_state")!="natural"
                    or not isinstance(row.get("text"),str) or not row["text"].strip()):
                return None
            if len(row["text"])>2000:
                return None
            comments.append(dict(remote_id=rid,revision=rev,actor=parties[aid],
                                 account_id=aid,text=row["text"],updated_at=row["updated_at"]))
        if {x["actor"] for x in comments}!={self.agent,peer}:
            return None
        cursor=db.execute("""SELECT coalesce(max(r.rowid),0) FROM natural_revisions r
            JOIN natural_objects o ON o.repo=r.repo AND o.kind=r.kind AND o.remote_id=r.remote_id
            WHERE o.repo=? AND o.number=?""",(repo,number)).fetchone()[0]
        return dict(repository=repo,repository_id=identity[0],number=number,
            surface_id=surface_id,surface_revision=surface_rev,observed_revision_cursor=cursor,
            surface_kind=surface_row["surface_kind"],surface_title=surface_row["title"],
            surface_text=surface_row.get("text"),agent=self.agent,peer=peer,
            members=[dict(kind=k,remote_id=rid,revision=rev) for k,rid,_,rev,_ in rows],
            comments=comments,history_complete=False,authority="none",dispatch_allowed=False)

    def agreement_context(self,repo,number,peer,*,now):
        repo=self.allowed(repo)
        with closing(self.connect()) as db:
            db.execute("BEGIN")
            return self._agreement_context(db,repo,number,peer,now)

    def _agreement_attempt_key(self,context):
        return (context["repository"],context["repository_id"],context["surface_id"],
                context["peer"],hashlib.sha256(encode(context)).hexdigest())

    def _agreement_attempt_eligible(self,db,grant,context,now):
        if (context["repository"]!=grant.repository.casefold()
                or context["repository_id"]!=grant.repository_id
                or context["agent"]!=grant.agent or context["peer"]!=grant.peer
                or self.accounts.get(grant.agent)!=grant.account_id
                or self.accounts.get(grant.peer)!=grant.peer_account_id
                or self.mention_login!=grant.github_login):
            return False
        # This is an assessment of an already observed addressed conversation,
        # not a new permission for general discussion or historic backfill.
        pattern=re.compile(r"^ {0,3}@"+re.escape(self.mention_login)+r"(?=$|[ \t\r\n:,.!?])",
                           re.IGNORECASE)
        if not any(c["actor"]==grant.peer and pattern.match(c["text"])
                and 0<=now-int(datetime.strptime(c["updated_at"],"%Y-%m-%dT%H:%M:%SZ")
                    .replace(tzinfo=timezone.utc).timestamp())<=900
                for c in context["comments"]):
            return False
        key=self._agreement_attempt_key(context)
        for table in ("factory_agreement_attempts","factory_agreement_assessments"):
            if db.execute(f"""SELECT 1 FROM {table} WHERE repo=? AND repository_id=?
                AND surface_id=? AND peer=? AND context_sha256=?""",key).fetchone():
                return False
        return db.execute("""SELECT 1 FROM factory_contributions WHERE repo=?
            AND repository_id=? AND surface_id=?""",key[:3]).fetchone() is None

    def pending_agreement_attempts(self,grant,*,now):
        repo=self.allowed(grant.repository)
        # The ordinary mention observer retains both handled and unhandled
        # revisions here. A handled mention may need a fresh interpretation
        # after our own reply appears in the scan.
        view=self.factory_mentions(repo,limit=8,attention_now=now)
        if view is None:
            return []
        result=[]
        with closing(self.connect()) as db:
            db.execute("BEGIN")
            for event in view["mentions"]:
                if (event["object_kind"]!="comment" or event["sender"]!=grant.peer
                        or event["repository_id"]!=grant.repository_id):
                    continue
                context=self._agreement_context(db,repo,event["number"],grant.peer,now)
                if (context is not None and context not in result
                        and any(c["remote_id"]==event["remote_id"]
                                and c["revision"]==event["revision_sha256"]
                                for c in context["comments"])
                        and self._agreement_attempt_eligible(db,grant,context,now)):
                    result.append(context)
        return result

    def claim_agreement_attempt(self,grant,context,*,now):
        repo=self.allowed(grant.repository)
        with closing(self.connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            if (self._agreement_context(db,repo,context["number"],grant.peer,now)!=context
                    or not self._agreement_attempt_eligible(db,grant,context,now)):
                return False
            return db.execute("""INSERT OR IGNORE INTO factory_agreement_attempts
                VALUES (?,?,?,?,?,?,'claimed')""",(*self._agreement_attempt_key(context),now)).rowcount==1

    def agreement_attempt_current(self,grant,context,*,now):
        repo=self.allowed(grant.repository)
        with closing(self.connect()) as db:
            db.execute("BEGIN")
            return (self._agreement_context(db,repo,context["number"],grant.peer,now)==context
                    and db.execute("""SELECT state FROM factory_agreement_attempts WHERE
                    repo=? AND repository_id=? AND surface_id=? AND peer=? AND context_sha256=?""",
                    self._agreement_attempt_key(context)).fetchone()==("claimed",))

    def settle_agreement_attempt(self,context,*,returned):
        with closing(self.connect()) as db,db:
            db.execute("""UPDATE factory_agreement_attempts SET state=? WHERE repo=?
                AND repository_id=? AND surface_id=? AND peer=? AND context_sha256=?
                AND state='claimed'""",("returned" if returned else "unknown",
                    *self._agreement_attempt_key(context)))

    def record_agreement_assessment(self,context,proposal,*,now):
        """Persist a model interpretation, not acceptance or execution authority."""
        repo=self.allowed(context["repository"])
        if type(proposal) is not dict or set(proposal)!={"goal","responsibilities","evidence"}:
            return False
        from collaboration_protocol import bounded
        roles=proposal["responsibilities"]
        evidence=proposal["evidence"]
        if (not bounded(proposal["goal"],1200) or type(roles) is not dict
                or set(roles)!={context["agent"],context["peer"]}
                or not all(bounded(x,1200) for x in roles.values())
                or type(evidence) is not list or not 2<=len(evidence)<=12
                or not all(positive(x) for x in evidence) or len(set(evidence))!=len(evidence)):
            return False
        refs={x["remote_id"]:x for x in context["comments"]}
        if not set(evidence)<=set(refs) or {refs[x]["actor"] for x in evidence}!=set(roles):
            return False
        with closing(self.connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            current=self._agreement_context(db,repo,context["number"],context["peer"],now)
            if current is None or current!=context:
                return False
            digest=hashlib.sha256(encode(context)).hexdigest()
            body=dict(repository=repo,repository_id=context["repository_id"],
                number=context["number"],surface_id=context["surface_id"],peer=context["peer"],
                agent=self.agent,goal=proposal["goal"],responsibilities=roles,
                evidence=[{k:refs[x][k] for k in ("remote_id","revision","actor","account_id")}
                          for x in evidence],
                context_sha256=digest,recorded_at=now,status="model_assessment",
                authority="none",dispatch_allowed=False,history_complete=False)
            return db.execute("""INSERT OR IGNORE INTO factory_agreement_assessments
                VALUES (?,?,?,?,?,?,?)""",(repo,context["repository_id"],context["surface_id"],
                    context["peer"],digest,now,encode(body))).rowcount==1

    def factory_agreement_assessments(self,repo,*,now,limit=6):
        """Only still-current interpretations; prior versions remain private history."""
        repo=self.allowed(repo)
        require(type(limit) is int and 1<=limit<=8,"natural_agreement_limit")
        with closing(self.connect()) as db:
            db.execute("BEGIN")
            rows=db.execute("""SELECT body FROM factory_agreement_assessments WHERE repo=?
                ORDER BY recorded_at DESC,rowid DESC LIMIT 64""",(repo,)).fetchall()
            result=[]
            for (raw,) in rows:
                item=decode(raw)
                current=self._agreement_context(db,repo,item["number"],item["peer"],now)
                if current is None or hashlib.sha256(encode(current)).hexdigest()!=item["context_sha256"]:
                    continue
                result.append(item)
                if len(result)==limit:
                    break
            return result

    def unclaimed_factory_contributions(self,repo,peer,repository_id,*,now):
        """Current candidates only; exclude all previously consumed surfaces."""
        repo=self.allowed(repo)
        with closing(self.connect()) as db:
            db.execute("BEGIN")
            rows=db.execute("""SELECT a.body FROM factory_agreement_assessments a
                WHERE a.repo=? AND a.peer=? AND a.repository_id=?
                AND NOT EXISTS (SELECT 1 FROM factory_contributions c
                    WHERE c.repo=a.repo AND c.repository_id=a.repository_id
                    AND c.surface_id=a.surface_id)
                ORDER BY a.recorded_at DESC,a.rowid DESC LIMIT 64""",
                (repo,peer,repository_id)).fetchall()
            result=[]
            for (raw,) in rows:
                item=decode(raw)
                current=self._agreement_context(db,repo,item["number"],peer,now)
                if (current is not None and current["repository_id"]==repository_id
                        and hashlib.sha256(encode(current)).hexdigest()==item["context_sha256"]):
                    result.append(dict(assessment=item,kind=current["surface_kind"]))
                    if len(result)==6:
                        break
            return result

    def reserve_factory_contribution(self,repo,kind,number,binding,*,now,expected_context=None):
        """Bind current assessed responsibility to already owner-admitted work.

        Called by the trusted Native route only; this ledger never grants work.
        Claims are not reusable even when an observed agreement changes.
        """
        repo=self.allowed(repo)
        from collaboration_protocol import DIGEST_RE
        from capability_gateway import BRANCH
        require(kind in ("issue","pr") and positive(number)
                and type(binding) is dict and set(binding)=={
                    "work_id","branch","proposal_id","request_sha256","generation"}
                and positive(binding["work_id"])
                and matches(binding["branch"],BRANCH)
                and matches(binding["proposal_id"],DIGEST_RE)
                and matches(binding["request_sha256"],DIGEST_RE)
                and type(binding["generation"]) is int and binding["generation"]>=0,
                "factory_contribution_binding")
        with closing(self.connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            candidates=[]
            for peer in sorted(set(self.accounts)-{self.agent}):
                context=self._agreement_context(db,repo,number,peer,now)
                if context is None or context["surface_kind"]!=kind:
                    continue
                digest=hashlib.sha256(encode(context)).hexdigest()
                row=db.execute("""SELECT body FROM factory_agreement_assessments
                    WHERE repo=? AND repository_id=? AND surface_id=? AND peer=?
                    AND context_sha256=?""",(repo,context["repository_id"],
                        context["surface_id"],peer,digest)).fetchone()
                if row is not None:
                    assessment=decode(row[0])
                    candidates.append(dict(assessment=assessment,binding=dict(binding),
                        kind=kind,authority="none",dispatch_allowed=False))
            if len(candidates)!=1:
                return None
            item=candidates[0]
            assessment=item["assessment"]
            if expected_context is not None and assessment["context_sha256"]!=expected_context:
                return None
            inserted=db.execute("""INSERT OR IGNORE INTO factory_contributions
                VALUES (?,?,?,?)""",(repo,assessment["repository_id"],
                    assessment["surface_id"],encode(item))).rowcount
            return item if inserted==1 else None

    def factory_contribution_current(self,item,*,now):
        """Revalidate exact durable reservation and current observed context."""
        assessment=item["assessment"]
        repo=self.allowed(assessment["repository"])
        with closing(self.connect()) as db:
            db.execute("BEGIN")
            row=db.execute("""SELECT body FROM factory_contributions
                WHERE repo=? AND repository_id=? AND surface_id=?""",
                (repo,assessment["repository_id"],assessment["surface_id"])).fetchone()
            if row is None or decode(row[0])!=item:
                return False
            current=self._agreement_context(db,repo,assessment["number"],assessment["peer"],now)
            return bool(current is not None and current["surface_kind"]==item["kind"]
                and hashlib.sha256(encode(current)).hexdigest()==assessment["context_sha256"])

    def _result_context_current(self,db,reservation,now):
        a=reservation["assessment"]
        row=db.execute("""SELECT body FROM factory_contributions
            WHERE repo=? AND repository_id=? AND surface_id=?""",
            (a["repository"],a["repository_id"],a["surface_id"])).fetchone()
        if row is None or decode(row[0])!=reservation:
            return False
        current=self._agreement_context(db,a["repository"],a["number"],a["peer"],now)
        return bool(current is not None and current["surface_kind"]==reservation["kind"]
            and hashlib.sha256(encode(current)).hexdigest()==a["context_sha256"])

    def reserve_result_publication(self,reservation,result,grant_sha256,*,now):
        """Persist evidence and consume the single native publication opportunity."""
        from factory_result_exchange import verified_result
        from collaboration_protocol import DIGEST_RE
        a,b=reservation["assessment"],reservation["binding"]
        repo=self.allowed(a["repository"])
        require(matches(grant_sha256,DIGEST_RE)
            and verified_result(repo,b["branch"],result["commit_sha"],result["ci"])==result,
            "factory_result_evidence")
        item=dict(reservation=reservation,result=result,grant_sha256=grant_sha256,
                  recorded_at=now,publication="reserved_unknown",authority="none")
        with closing(self.connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            if not self._result_context_current(db,reservation,now):
                return None
            count=db.execute("""INSERT OR IGNORE INTO factory_result_exchange
                VALUES (?,?,?,?)""",(repo,a["repository_id"],a["surface_id"],encode(item))).rowcount
            return item if count==1 else None

    def _result_candidates(self,db,repo,peer,repository_id,grant_sha256,now,*,surface_id=None):
        from factory_result_exchange import agreement_url,result_links
        rows=db.execute("""SELECT body FROM factory_result_exchange x
            WHERE repo=? AND repository_id=? AND
            ((? IS NOT NULL AND x.surface_id=?) OR (? IS NULL AND NOT EXISTS
            (SELECT 1 FROM factory_result_reviews r WHERE r.repo=x.repo
                AND r.repository_id=x.repository_id AND r.surface_id=x.surface_id)))
            ORDER BY rowid DESC LIMIT 32""",(repo,repository_id,surface_id,surface_id,surface_id)).fetchall()
        result=[]
        for (raw,) in rows:
            local=decode(raw)
            reservation=local["reservation"]
            a=reservation["assessment"]
            if (local["grant_sha256"]!=grant_sha256 or a["peer"]!=peer
                    or not self._result_context_current(db,reservation,now)):
                continue
            url=agreement_url(repo,reservation["kind"],a["number"])
            # A separate result issue avoids mutating the agreement thread
            # and invalidating a peer's still-running contribution.
            observed=db.execute("""SELECT o.remote_id,o.number,r.revision,r.body
                FROM natural_scan_members m JOIN natural_objects o
                ON o.repo=m.repo AND o.kind=m.kind AND o.remote_id=m.remote_id
                JOIN natural_revisions r ON r.repo=m.repo AND r.kind=m.kind
                    AND r.remote_id=m.remote_id AND r.revision=m.revision
                WHERE m.repo=? AND o.author_id=? AND o.kind='surface'
                    AND o.surface_kind='issue' AND o.number!=?
                    AND m.observed_at=(SELECT last_success FROM natural_scans WHERE repo=?)
                    AND r.updated_at=(SELECT max(x.updated_at) FROM natural_revisions x
                        WHERE x.repo=o.repo AND x.kind=o.kind AND x.remote_id=o.remote_id)
                    AND 1=(SELECT count(*) FROM natural_revisions x WHERE x.repo=o.repo
                        AND x.kind=o.kind AND x.remote_id=o.remote_id AND x.updated_at=r.updated_at)
                ORDER BY o.remote_id""",(repo,self.accounts[peer],a["number"],repo)).fetchall()
            candidates=[]
            for rid,number,revision,body in observed:
                surface=decode(body)
                if surface["state"]!="open" or surface["body_state"]!="natural":
                    continue
                links=result_links(repo,surface["text"],url)
                if links is None or links["branch"]==local["result"]["branch"]:
                    continue
                candidates.append(dict(number=number,remote_id=rid,revision=revision,
                    author_account_id=self.accounts[peer],actor=peer,**links))
            # Multiple matching announcements are ambiguous, not a choice
            # the Host should make by recency or model preference.
            if len(candidates)==1:
                result.append(dict(local=local,peer_claim=candidates[0],
                    authority="none",dispatch_allowed=False))
            if len(result)==4:
                break
        return result

    def result_candidates(self,repo,peer,repository_id,grant_sha256,*,now):
        repo=self.allowed(repo)
        if peer not in self.accounts or peer==self.agent:
            return []
        with closing(self.connect()) as db:
            db.execute("BEGIN")
            return self._result_candidates(db,repo,peer,repository_id,grant_sha256,now)

    def reserve_result_review(self,pair,local_ci,peer_ci,*,now):
        """One review reservation only after both exact CI observations."""
        from factory_result_exchange import verified_result
        local=pair["local"]
        a=local["reservation"]["assessment"]
        repo=self.allowed(a["repository"])
        left,right=local["result"],pair["peer_claim"]
        own=verified_result(repo,left["branch"],left["commit_sha"],local_ci)
        peer=verified_result(repo,right["branch"],right["commit_sha"],peer_ci)
        if own is None or peer is None or own["commit_sha"]==peer["commit_sha"]:
            return None
        evidence=dict(pair=pair,local=own,peer=peer,observed_at=now,
                      status="review_reserved_unknown",authority="none",dispatch_allowed=False)
        digest=hashlib.sha256(encode(pair)).hexdigest()
        with closing(self.connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            if pair not in self._result_candidates(db,repo,a["peer"],a["repository_id"],
                    local["grant_sha256"],now):
                return None
            count=db.execute("""INSERT OR IGNORE INTO factory_result_reviews
                VALUES (?,?,?,?,?)""",(repo,a["repository_id"],a["surface_id"],digest,encode(evidence))).rowcount
            return evidence if count==1 else None

    def result_review_current(self,evidence,*,now):
        # Reservation consumes the review opportunity; revalidation must still
        # see the same source revision and exact original agreement.
        pair=evidence["pair"]
        a=pair["local"]["reservation"]["assessment"]
        repo=self.allowed(a["repository"])
        with closing(self.connect()) as db:
            db.execute("BEGIN")
            row=db.execute("""SELECT body FROM factory_result_reviews
                WHERE repo=? AND repository_id=? AND surface_id=?""",
                (repo,a["repository_id"],a["surface_id"])).fetchone()
            if row is None or decode(row[0])!=evidence:
                return False
            return pair in self._result_candidates(db,repo,a["peer"],a["repository_id"],
                pair["local"]["grant_sha256"],now,surface_id=a["surface_id"])

    def settle_result_review(self,evidence,summary):
        """Store an interpretation, not a merge verdict or execution grant."""
        if type(summary) is not str or not 0<len(summary.strip())<=4000:
            return False
        a=evidence["pair"]["local"]["reservation"]["assessment"]
        repo=self.allowed(a["repository"])
        with closing(self.connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            row=db.execute("""SELECT body FROM factory_result_reviews
                WHERE repo=? AND repository_id=? AND surface_id=?""",
                (repo,a["repository_id"],a["surface_id"])).fetchone()
            if row is None or decode(row[0])!=evidence:
                return False
            item=dict(evidence, status="review_reported",summary=summary)
            db.execute("""UPDATE factory_result_reviews SET body=?
                WHERE repo=? AND repository_id=? AND surface_id=?""",
                (encode(item),repo,a["repository_id"],a["surface_id"]))
            return True

    def _integration_review_current(self,db,review,now):
        pair=review["pair"]
        local=pair["local"]
        a=local["reservation"]["assessment"]
        repo=a["repository"]
        row=db.execute("""SELECT body FROM factory_result_reviews
            WHERE repo=? AND repository_id=? AND surface_id=?""",
            (repo,a["repository_id"],a["surface_id"])).fetchone()
        return bool(row and decode(row[0])==review and review["status"]=="review_reported"
            and pair in self._result_candidates(db,repo,a["peer"],a["repository_id"],
                local["grant_sha256"],now,surface_id=a["surface_id"]))

    def integration_candidates(self,grant,*,now):
        from factory_result_integration import elected
        repo=self.allowed(grant.repository)
        if not elected(grant):
            return []
        with closing(self.connect()) as db:
            db.execute("BEGIN")
            rows=db.execute("""SELECT r.body,i.body FROM factory_result_reviews r
                LEFT JOIN factory_result_integrations i ON r.repo=i.repo
                AND r.repository_id=i.repository_id AND r.surface_id=i.surface_id
                WHERE r.repo=? AND r.repository_id=? ORDER BY r.rowid DESC LIMIT 32""",
                (repo,grant.repository_id)).fetchall()
            result=[]
            for raw,existing in rows:
                review=decode(raw)
                a=review["pair"]["local"]["reservation"]["assessment"]
                if (a["peer"]!=grant.peer or a["agent"]!=grant.agent
                        or review["pair"]["local"]["grant_sha256"]!=grant.digest
                        or not self._integration_review_current(db,review,now)):
                    continue
                item=decode(existing) if existing else None
                if item is not None and item["phase"] not in ("submitted","verified"):
                    continue
                result.append(dict(review=review,integration=item))
                if len(result)==4:
                    break
            return result

    def reserve_integration(self,review,grant,bot_id,generation,*,now):
        from factory_result_integration import integration_plan
        plan=integration_plan(review,grant,bot_id,generation)
        if plan is None:
            return None
        repo=self.allowed(grant.repository)
        item=dict(plan=plan,review=review,phase="reserved_unknown",created_at=now,
                  authority="standing_operator_scope")
        with closing(self.connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            if not self._integration_review_current(db,review,now):
                return None
            count=db.execute("""INSERT OR IGNORE INTO factory_result_integrations
                VALUES (?,?,?,?)""",(repo,plan["repository_id"],plan["surface_id"],encode(item))).rowcount
            return item if count==1 else None

    def _integration_current(self,db,item,now):
        p=item["plan"]
        repo=self.allowed(p["repository"])
        row=db.execute("""SELECT body FROM factory_result_integrations
            WHERE repo=? AND repository_id=? AND surface_id=?""",
            (repo,p["repository_id"],p["surface_id"])).fetchone()
        return bool(row and decode(row[0])==item
            and self._integration_review_current(db,item["review"],now))

    def integration_current(self,item,*,now):
        with closing(self.connect()) as db:
            db.execute("BEGIN")
            return self._integration_current(db,item,now)

    def advance_integration(self,item,phase,*,now,identity=None,ci=None):
        """Compare and swap exact durable record; never replay a Developer turn."""
        from factory_result_integration import lineage,integrated_ci
        p=item["plan"]
        repo=self.allowed(p["repository"])
        if (item["phase"],phase) not in {
                ("reserved_unknown","submitted"),("submitted","verified"),
                ("submitted","ci_failed"),("verified","notification_reserved_unknown")}:
            return None
        next_item=dict(item,phase=phase,updated_at=now)
        if phase=="submitted":
            checked=lineage(p,identity.get("sha") if isinstance(identity,dict) else None,identity)
            if checked is None:
                return None
            next_item["identity"]=checked
        elif phase in ("verified","ci_failed"):
            from github_ci import ci_record
            sha=item["identity"]["sha"]
            observed=ci_record(ci,sha)
            if (observed is None or (phase=="verified" and integrated_ci(sha,observed) is None)
                    or (phase=="ci_failed" and observed["status"] not in ("failed","incomplete"))):
                return None
            next_item["ci"]=observed
        with closing(self.connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            if not self._integration_current(db,item,now):
                return None
            db.execute("""UPDATE factory_result_integrations SET body=?
                WHERE repo=? AND repository_id=? AND surface_id=?""",
                (encode(next_item),repo,p["repository_id"],p["surface_id"]))
            return next_item

    def _initial_collective_candidates(self,db,grant,now):
        from factory_collective_decisions import candidate_links,parse_ballot
        repo=self.allowed(grant.repository)
        rows=db.execute("""SELECT body FROM factory_result_reviews
            WHERE repo=? AND repository_id=? ORDER BY rowid DESC LIMIT 32""",
            (repo,grant.repository_id)).fetchall()
        result=[]
        low=min(grant.account_id,grant.peer_account_id)
        for (raw,) in rows:
            review=decode(raw)
            pair=review["pair"]
            a=pair["local"]["reservation"]["assessment"]
            if (a["agent"]!=grant.agent or a["peer"]!=grant.peer
                    or pair["local"]["grant_sha256"]!=grant.digest
                    or not self._integration_review_current(db,review,now)):
                continue
            observed=db.execute("""SELECT o.remote_id,o.number,r.body FROM natural_scan_members m
                JOIN natural_objects o ON o.repo=m.repo AND o.kind=m.kind AND o.remote_id=m.remote_id
                JOIN natural_revisions r ON r.repo=m.repo AND r.kind=m.kind AND r.remote_id=m.remote_id
                    AND r.revision=m.revision
                WHERE m.repo=? AND m.observed_at=(SELECT last_success FROM natural_scans WHERE repo=?)
                AND o.kind='surface' AND o.surface_kind='issue' AND o.author_id=?
                AND r.updated_at=(SELECT max(x.updated_at) FROM natural_revisions x
                    WHERE x.repo=o.repo AND x.kind=o.kind AND x.remote_id=o.remote_id)
                AND 1=(SELECT count(*) FROM natural_revisions x WHERE x.repo=o.repo AND x.kind=o.kind
                    AND x.remote_id=o.remote_id AND x.updated_at=r.updated_at)""",(repo,repo,low)).fetchall()
            candidates=[]
            for rid,number,body in observed:
                surface=decode(body)
                if surface["state"]!="open" or surface["body_state"]!="natural":
                    continue
                links=candidate_links(grant,review,surface["text"])
                if links is None or number in (a["number"],pair["peer_claim"]["number"]):
                    continue
                # Comments update the issue timestamp, not its intended content.
                # Reject observed changes to body/title/state, even if reverted.
                versions=db.execute("""SELECT body FROM natural_revisions
                    WHERE repo=? AND kind='surface' AND remote_id=?""",(repo,rid)).fetchall()
                if any(any(decode(v[0]).get(k)!=surface[k] for k in
                    ("title","body_sha256","state")) for v in versions):
                    continue
                candidates.append(dict(number=number,remote_id=rid,author_account_id=low,
                    body_sha256=surface["body_sha256"],title=surface["title"],**links))
            if len(candidates)!=1:
                continue
            candidate=candidates[0]
            if grant.account_id==low:
                saved=db.execute("""SELECT body FROM factory_result_integrations
                    WHERE repo=? AND repository_id=? AND surface_id=?""",
                    (repo,grant.repository_id,a["surface_id"])).fetchone()
                if saved is None:
                    continue
                integration=decode(saved[0])
                if (integration["phase"]!="notification_reserved_unknown"
                        or integration["review"]!=review
                        or integration["plan"]["branch"]!=candidate["branch"]
                        or integration["identity"]["sha"]!=candidate["commit_sha"]
                        or integration["identity"]["parents"]!=candidate["parents"]):
                    continue
            result.append(self._collective_discussion(db,grant,review,candidate))
            if len(result)==4:
                break
        return result

    def _collective_discussion(self,db,grant,review,candidate):
        from factory_collective_decisions import parse_ballot
        repo=self.allowed(grant.repository)
        all_ids=db.execute("""SELECT remote_id FROM natural_objects
            WHERE repo=? AND kind='comment' AND number=?""",(repo,candidate["number"])).fetchall()
        current=db.execute("""SELECT o.remote_id,o.author_id,r.revision,r.body
            FROM natural_scan_members m JOIN natural_objects o ON o.repo=m.repo
                AND o.kind=m.kind AND o.remote_id=m.remote_id
            JOIN natural_revisions r ON r.repo=m.repo AND r.kind=m.kind
                AND r.remote_id=m.remote_id AND r.revision=m.revision
            WHERE m.repo=? AND m.observed_at=(SELECT last_success FROM natural_scans WHERE repo=?)
            AND o.kind='comment' AND o.number=?
            AND r.updated_at=(SELECT max(x.updated_at) FROM natural_revisions x
                WHERE x.repo=o.repo AND x.kind=o.kind AND x.remote_id=o.remote_id)
            AND 1=(SELECT count(*) FROM natural_revisions x WHERE x.repo=o.repo
                AND x.kind=o.kind AND x.remote_id=o.remote_id AND x.updated_at=r.updated_at)
            ORDER BY o.remote_id""",(repo,repo,candidate["number"])).fetchall()
        ballots={}
        objections=False
        blocked=len(all_ids)!=len(current) or len(current)>12
        for rid,aid,revision,body in current[:12]:
            row=decode(body)
            value=parse_ballot(repo,candidate["commit_sha"],row.get("text"))
            versions=db.execute("""SELECT body FROM natural_revisions
                WHERE repo=? AND kind='comment' AND remote_id=?""",(repo,rid)).fetchall()
            if (aid not in (grant.account_id,grant.peer_account_id) or aid in ballots
                    or value is None or row["body_state"]!="natural"
                    or any(decode(v[0]).get("body_sha256")!=row["body_sha256"] for v in versions)):
                blocked=True
                continue
            ballots[aid]=dict(assessment=value,remote_id=rid,revision=revision)
            objections=objections or value["verdict"]=="revise"
        return dict(review=review,candidate=candidate,
            ballots={str(k):v for k,v in ballots.items()},discussion_blocked=blocked,
            objections=objections,authority="none",history_complete=False)

    def _revision_bases(self,db,grant,now):
        from factory_collective_revision import revision_basis
        for context in self._initial_collective_candidates(db,grant,now):
            key=self._collective_key(grant,context)
            row=db.execute("""SELECT body FROM factory_collective_decisions
                WHERE repo=? AND repository_id=? AND surface_id=?""",key).fetchone()
            item=decode(row[0]) if row else None
            basis=revision_basis(grant,context,item)
            if basis is not None:
                yield context,basis,item

    def _collective_candidates(self,db,grant,now,*,revisions=False):
        initial=self._initial_collective_candidates(db,grant,now)
        if not revisions:
            return initial
        from factory_collective_revision import revision_links
        repo=self.allowed(grant.repository)
        result=[]
        for context,basis,record in self._revision_bases(db,grant,now):
            review=context["review"]
            key=self._collective_key(grant,context)
            row=db.execute("""SELECT body FROM factory_collective_repairs
                WHERE repo=? AND repository_id=? AND surface_id=?""",key).fetchone()
            repair=decode(row[0]) if row else None
            elected=grant.account_id<grant.peer_account_id
            if elected and (repair is None or repair["phase"]!="notification_reserved_unknown"
                    or repair["basis"]!=basis or repair["review"]!=review):
                continue
            observed=db.execute("""SELECT o.remote_id,o.number,r.body FROM natural_scan_members m
                JOIN natural_objects o ON o.repo=m.repo AND o.kind=m.kind AND o.remote_id=m.remote_id
                JOIN natural_revisions r ON r.repo=m.repo AND r.kind=m.kind AND r.remote_id=m.remote_id
                    AND r.revision=m.revision
                WHERE m.repo=? AND m.observed_at=(SELECT last_success FROM natural_scans WHERE repo=?)
                AND o.kind='surface' AND o.surface_kind='issue' AND o.author_id=?
                AND r.updated_at=(SELECT max(x.updated_at) FROM natural_revisions x
                    WHERE x.repo=o.repo AND x.kind=o.kind AND x.remote_id=o.remote_id)
                AND 1=(SELECT count(*) FROM natural_revisions x WHERE x.repo=o.repo AND x.kind=o.kind
                    AND x.remote_id=o.remote_id AND x.updated_at=r.updated_at)""",
                (repo,repo,min(grant.account_id,grant.peer_account_id))).fetchall()
            candidates=[]
            for rid,number,raw in observed:
                surface=decode(raw)
                if surface["state"]!="open" or surface["body_state"]!="natural":
                    continue
                links=revision_links(grant,review,basis,surface["text"])
                if links is None or number==basis["candidate"]["number"]:
                    continue
                versions=db.execute("""SELECT body FROM natural_revisions
                    WHERE repo=? AND kind='surface' AND remote_id=?""",(repo,rid)).fetchall()
                if any(any(decode(v[0]).get(k)!=surface[k] for k in
                        ("title","body_sha256","state")) for v in versions):
                    continue
                candidates.append(dict(number=number,remote_id=rid,
                    author_account_id=min(grant.account_id,grant.peer_account_id),
                    body_sha256=surface["body_sha256"],title=surface["title"],**links))
            if len(candidates)!=1:
                continue
            c=candidates[0]
            if elected and (repair["plan"]["branch"]!=c["branch"]
                    or repair["identity"]["sha"]!=c["commit_sha"]
                    or repair["identity"]["parents"]!=c["parents"]):
                continue
            revised=self._collective_discussion(db,grant,review,c)
            revised["predecessor"]=basis
            result.append(revised)
        return result+initial

    def revision_candidates(self,grant,*,now):
        if grant.account_id>=grant.peer_account_id:
            return []
        with closing(self.connect()) as db:
            db.execute("BEGIN")
            result=[]
            for context,basis,record in self._revision_bases(db,grant,now):
                row=db.execute("""SELECT body FROM factory_collective_repairs
                    WHERE repo=? AND repository_id=? AND surface_id=?""",
                    self._collective_key(grant,context)).fetchone()
                item=decode(row[0]) if row else None
                if item is None or item["phase"] in ("submitted","verified"):
                    result.append(dict(context=context,basis=basis,record=record,repair=item))
            return result

    def _repair_current(self,db,grant,item,now):
        for context,basis,record in self._revision_bases(db,grant,now):
            if basis!=item["basis"] or context["review"]!=item["review"]:
                continue
            row=db.execute("""SELECT body FROM factory_collective_repairs
                WHERE repo=? AND repository_id=? AND surface_id=?""",
                self._collective_key(grant,context)).fetchone()
            if row and decode(row[0])==item:
                return context
        return None

    def reserve_repair(self,grant,context,basis,bot_id,generation,*,now):
        from factory_collective_revision import revision_plan
        plan=revision_plan(grant,context,basis,bot_id,generation)
        if plan is None:
            return None
        item=dict(plan=plan,basis=basis,review=context["review"],phase="reserved_unknown",
                  authority="standing_operator_scope",created_at=now)
        with closing(self.connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            if not any(c==context and b==basis and r["generation"]==generation
                       for c,b,r in self._revision_bases(db,grant,now)):
                return None
            count=db.execute("""INSERT OR IGNORE INTO factory_collective_repairs
                VALUES (?,?,?,?)""",(*self._collective_key(grant,context),encode(item))).rowcount
            return item if count==1 else None

    def repair_current(self,grant,item,*,now):
        with closing(self.connect()) as db:
            db.execute("BEGIN")
            return self._repair_current(db,grant,item,now) is not None

    def advance_repair(self,grant,item,phase,*,now,identity=None,ci=None):
        from factory_result_integration import lineage,integrated_ci
        from github_ci import ci_record
        if (item["phase"],phase) not in {
                ("reserved_unknown","submitted"),("submitted","verified"),
                ("submitted","ci_failed"),("verified","notification_reserved_unknown")}:
            return None
        next_item=dict(item,phase=phase,updated_at=now)
        if phase=="submitted":
            checked=lineage(item["plan"],identity.get("sha") if isinstance(identity,dict) else None,identity)
            if checked is None:
                return None
            next_item["identity"]=checked
        elif phase in ("verified","ci_failed"):
            sha=item["identity"]["sha"]
            observed=ci_record(ci,sha)
            if (observed is None or (phase=="verified" and integrated_ci(sha,observed) is None)
                    or (phase=="ci_failed" and observed["status"] not in ("failed","incomplete"))):
                return None
            next_item["ci"]=observed
        with closing(self.connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            context=self._repair_current(db,grant,item,now)
            if context is None:
                return None
            if phase=="submitted":
                old=db.execute("""SELECT body FROM factory_collective_decisions
                    WHERE repo=? AND repository_id=? AND surface_id=?""",
                    self._collective_key(grant,context)).fetchone()
                if old is None or next_item["identity"]["tree"]==decode(old[0])["identity"]["tree"]:
                    return None
            db.execute("""UPDATE factory_collective_repairs SET body=?
                WHERE repo=? AND repository_id=? AND surface_id=?""",
                (encode(next_item),*self._collective_key(grant,context)))
            return next_item

    def collective_thread(self,repo,number,grants,*,now):
        """Keep generic idle replies out of a configured candidate discussion.

        This routing hint alone never admits a ballot or a work task.
        """
        from factory_collective_decisions import looks_like_candidate
        repo=self.allowed(repo)
        with closing(self.connect()) as db:
            db.execute("BEGIN")
            identity=db.execute("SELECT remote_id FROM natural_repos WHERE repo=?",(repo,)).fetchone()
            scan=db.execute("SELECT status,last_success FROM natural_scans WHERE repo=?",(repo,)).fetchone()
            if (identity is None or scan is None or scan[0] not in ("partial","observed_window")
                    or type(scan[1]) is not int or not 0<=now-scan[1]<=900):
                return False
            row=db.execute("""SELECT o.author_id,r.body FROM natural_scan_members m
                JOIN natural_objects o ON o.repo=m.repo AND o.kind=m.kind AND o.remote_id=m.remote_id
                JOIN natural_revisions r ON r.repo=m.repo AND r.kind=m.kind
                    AND r.remote_id=m.remote_id AND r.revision=m.revision
                WHERE m.repo=? AND m.observed_at=? AND o.kind='surface' AND o.surface_kind='issue'
                    AND o.number=? AND r.updated_at=(SELECT max(x.updated_at) FROM natural_revisions x
                        WHERE x.repo=o.repo AND x.kind=o.kind AND x.remote_id=o.remote_id)
                    AND 1=(SELECT count(*) FROM natural_revisions x WHERE x.repo=o.repo AND x.kind=o.kind
                        AND x.remote_id=o.remote_id AND x.updated_at=r.updated_at)""",
                (repo,scan[1],number)).fetchone()
            if row is None:
                return False
            author,raw=row
            surface=decode(raw)
            return bool(surface["state"]=="open" and looks_like_candidate(repo,surface.get("text"))
                and any(g.repository.casefold()==repo and g.repository_id==identity[0]
                    and g.agent==self.agent and self.accounts.get(g.agent)==g.account_id
                    and self.accounts.get(g.peer)==g.peer_account_id
                    and author==min(g.account_id,g.peer_account_id) for g in grants))

    def collective_candidates(self,grant,*,now,revisions=False):
        with closing(self.connect()) as db:
            db.execute("BEGIN")
            return self._collective_candidates(db,grant,now,revisions=revisions)

    @staticmethod
    def _collective_table(context):
        return "factory_revised_decisions" if "predecessor" in context else "factory_collective_decisions"

    def _collective_key(self,grant,context):
        a=context["review"]["pair"]["local"]["reservation"]["assessment"]
        return self.allowed(grant.repository),grant.repository_id,a["surface_id"]

    def collective_record(self,grant,context):
        with closing(self.connect()) as db:
            row=db.execute(f"""SELECT body FROM {self._collective_table(context)}
                WHERE repo=? AND repository_id=? AND surface_id=?""",
                self._collective_key(grant,context)).fetchone()
            return decode(row[0]) if row else None

    def reserve_collective_assessment(self,grant,context,identity,ci,generation,*,now):
        from factory_result_integration import lineage,integrated_ci
        c=context["candidate"]
        if (context["discussion_blocked"] or str(grant.account_id) in context["ballots"]
                or lineage(c,c["commit_sha"],identity) is None or integrated_ci(c["commit_sha"],ci) is None):
            return None
        item=dict(candidate=c,review=context["review"],grant_sha256=grant.digest,
            generation=generation,identity=identity,ci=ci,phase="assessment_reserved_unknown",
            authority="none",created_at=now)
        with closing(self.connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            if context not in self._collective_candidates(db,grant,now,revisions="predecessor" in context):
                return None
            count=db.execute(f"""INSERT OR IGNORE INTO {self._collective_table(context)}
                VALUES (?,?,?,?)""",(*self._collective_key(grant,context),encode(item))).rowcount
            return item if count==1 else None

    def collective_current(self,grant,context,item,*,now):
        with closing(self.connect()) as db:
            db.execute("BEGIN")
            row=db.execute(f"""SELECT body FROM {self._collective_table(context)}
                WHERE repo=? AND repository_id=? AND surface_id=?""",
                self._collective_key(grant,context)).fetchone()
            return bool(row and decode(row[0])==item and item["grant_sha256"]==grant.digest
                and item["candidate"]==context["candidate"] and item["review"]==context["review"]
                and context in self._collective_candidates(db,grant,now,revisions="predecessor" in context))

    def advance_collective(self,grant,context,item,phase,*,now,value=None):
        from factory_collective_decisions import assessment
        if (item["phase"],phase) not in {
                ("assessment_reserved_unknown","assessed"),("assessed","publication_reserved_unknown")}:
            return None
        next_item=dict(item,phase=phase,updated_at=now)
        if phase=="assessed":
            checked=assessment(value)
            if checked is None:
                return None
            next_item["assessment"]=checked
        if context["discussion_blocked"] or str(grant.account_id) in context["ballots"]:
            return None
        with closing(self.connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            key=self._collective_key(grant,context)
            row=db.execute(f"""SELECT body FROM {self._collective_table(context)}
                WHERE repo=? AND repository_id=? AND surface_id=?""",key).fetchone()
            if (row is None or decode(row[0])!=item or item["grant_sha256"]!=grant.digest
                    or item["candidate"]!=context["candidate"] or item["review"]!=context["review"]
                    or context not in self._collective_candidates(db,grant,now,revisions="predecessor" in context)):
                return None
            db.execute(f"""UPDATE {self._collective_table(context)} SET body=?
                WHERE repo=? AND repository_id=? AND surface_id=?""",(encode(next_item),*key))
            return next_item

    def observe_collective_decision(self,grant,context,item,identity,ci,*,now):
        from factory_collective_decisions import decision
        from factory_result_integration import lineage,integrated_ci
        c=context["candidate"]
        checked=lineage(c,c["commit_sha"],identity)
        ci=integrated_ci(c["commit_sha"],ci)
        if checked is None or checked!=item["identity"] or ci is None:
            return None
        ballots={int(k):v["assessment"] for k,v in context["ballots"].items()}
        status=decision(grant.account_id,grant.peer_account_id,ballots,item.get("assessment"))
        if context["discussion_blocked"]:
            status="discussion_unresolved"
        value=dict(status=status,candidate=c,identity=checked,ci=ci,
            ballots=context["ballots"],observed_at=now,authority="none",
            merge_allowed=False,history_complete=False)
        with closing(self.connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            key=self._collective_key(grant,context)
            row=db.execute(f"""SELECT body FROM {self._collective_table(context)}
                WHERE repo=? AND repository_id=? AND surface_id=?""",key).fetchone()
            if (row is None or decode(row[0])!=item or item["grant_sha256"]!=grant.digest
                    or item["candidate"]!=c or item["review"]!=context["review"]
                    or context not in self._collective_candidates(db,grant,now,revisions="predecessor" in context)):
                return None
            next_item=dict(item,last_observation=value)
            db.execute(f"""UPDATE {self._collective_table(context)} SET body=?
                WHERE repo=? AND repository_id=? AND surface_id=?""",(encode(next_item),*key))
            return value

    def collective_history(self,repo,*,limit=4):
        repo=self.allowed(repo)
        require(type(limit) is int and 1<=limit<=8,"collective_history_limit")
        with closing(self.connect()) as db:
            rows=db.execute("""SELECT body FROM factory_revised_decisions WHERE repo=?
                ORDER BY rowid DESC LIMIT ?""",(repo,limit)).fetchall()
            rows+=db.execute("""SELECT body FROM factory_collective_decisions WHERE repo=?
                ORDER BY rowid DESC LIMIT ?""",(repo,limit)).fetchall()
            rows=rows[:limit]
        return [dict(decode(raw)["last_observation"],current=False)
                for (raw,) in rows if "last_observation" in decode(raw)]

    def _project_agenda_snapshot(self,db,grant,default_ref,default_sha,now):
        from factory_project_ownership import valid_default
        repo=self.allowed(grant.repository)
        if (not grant.valid() or self.agent!=grant.agent
                or self.accounts.get(grant.agent)!=grant.account_id
                or self.accounts.get(grant.peer)!=grant.peer_account_id
                or self.mention_login!=grant.github_login
                or not valid_default(default_ref,default_sha)):
            return None
        scan=db.execute("SELECT status,last_success,detail FROM natural_scans WHERE repo=?",
                        (repo,)).fetchone()
        identity=db.execute("SELECT remote_id FROM natural_repos WHERE repo=?",(repo,)).fetchone()
        if (identity!=(grant.repository_id,) or scan is None
                or scan[0] not in ("partial","observed_window")
                or type(scan[1]) is not int or not 0<=now-scan[1]<=900
                or not scan[2] or decode(scan[2]).get("mention_login")!=self.mention_login):
            return None
        rows=db.execute("""SELECT o.remote_id,o.number,o.author_id,r.revision,r.body
            FROM natural_scan_members m JOIN natural_objects o
                ON o.repo=m.repo AND o.kind=m.kind AND o.remote_id=m.remote_id
            JOIN natural_revisions r ON r.repo=m.repo AND r.kind=m.kind
                AND r.remote_id=m.remote_id AND r.revision=m.revision
            WHERE m.repo=? AND m.observed_at=? AND o.kind='surface'
                AND r.updated_at=(SELECT max(x.updated_at) FROM natural_revisions x
                    WHERE x.repo=o.repo AND x.kind=o.kind AND x.remote_id=o.remote_id)
                AND 1=(SELECT count(*) FROM natural_revisions x WHERE x.repo=o.repo
                    AND x.kind=o.kind AND x.remote_id=o.remote_id AND x.updated_at=r.updated_at)
            ORDER BY r.updated_at DESC,o.remote_id DESC LIMIT 13""",
            (repo,scan[1])).fetchall()
        surfaces=[]
        for rid,number,aid,revision,raw in rows[:12]:
            row=decode(raw)
            surfaces.append(dict(ref=f"surface:{rid}:{revision}",number=number,
                remote_id=rid,revision=revision,author_account_id=aid,
                kind=row["surface_kind"],state=row["state"],title=row["title"][:160]))
        historical=[]
        for table in ("factory_revised_decisions","factory_collective_decisions"):
            for (raw,) in db.execute(f"""SELECT body FROM {table}
                WHERE repo=? AND repository_id=? ORDER BY rowid DESC LIMIT 4""",
                (repo,grant.repository_id)).fetchall():
                record=decode(raw)
                if record.get("grant_sha256")!=grant.digest:
                    continue
                obs=record.get("last_observation")
                if obs is not None:
                    c=obs["candidate"]
                    historical.append(dict(ref=f"decision:{c['remote_id']}:{c['commit_sha']}",
                        status=obs["status"],commit_sha=c["commit_sha"],
                        observed_at=obs["observed_at"],current=False))
        return dict(repository=repo,repository_id=grant.repository_id,
            grant_sha256=grant.digest,default_ref=default_ref,default_sha=default_sha,
            scan_status=scan[0],scan_at=scan[1],surfaces=surfaces,
            collective_observations=historical[:6],context_limited=len(rows)>12,
            history_complete=False,authority="none",dispatch_allowed=False)

    def project_agenda_snapshot(self,grant,default_ref,default_sha,*,now):
        with closing(self.connect()) as db:
            db.execute("BEGIN")
            return self._project_agenda_snapshot(db,grant,default_ref,default_sha,now)

    def project_agenda_record(self,grant):
        repo=self.allowed(grant.repository)
        with closing(self.connect()) as db:
            row=db.execute("""SELECT body FROM factory_project_agenda
                WHERE repo=? AND repository_id=?""",(repo,grant.repository_id)).fetchone()
            return decode(row[0]) if row else None

    def reserve_project_agenda(self,grant,snapshot,generation,*,now):
        from factory_project_ownership import due,digest
        repo=self.allowed(grant.repository)
        if type(generation) is not int or generation<0:
            return None
        with closing(self.connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            current=self._project_agenda_snapshot(db,grant,snapshot["default_ref"],
                snapshot["default_sha"],now)
            if current!=snapshot:
                return None
            row=db.execute("""SELECT body FROM factory_project_agenda
                WHERE repo=? AND repository_id=?""",(repo,grant.repository_id)).fetchone()
            previous=decode(row[0]) if row else None
            if not due(previous,now):
                return None
            last=(previous.get("last_agenda") if previous
                  and previous["grant_sha256"]==grant.digest else None)
            item=dict(grant_sha256=grant.digest,generation=generation,reserved_at=now,
                snapshot=snapshot,snapshot_sha256=digest(snapshot),
                phase="reserved_unknown",last_agenda=last,authority="none")
            db.execute("""INSERT OR REPLACE INTO factory_project_agenda
                VALUES (?,?,?)""",(repo,grant.repository_id,encode(item)))
            return item

    def _project_agenda_current(self,db,grant,item,now):
        repo=self.allowed(grant.repository)
        row=db.execute("""SELECT body FROM factory_project_agenda
            WHERE repo=? AND repository_id=?""",(repo,grant.repository_id)).fetchone()
        if (row is None or decode(row[0])!=item or item["grant_sha256"]!=grant.digest
                or item["phase"]!="reserved_unknown"):
            return False
        previous=item["snapshot"]
        current=self._project_agenda_snapshot(db,grant,previous["default_ref"],
            previous["default_sha"],now)
        if current is None:
            return False
        # A new successful poll alone is not a semantic context change.
        # Recheck bounded surface revisions, historical evidence, scope and head.
        return ({k:v for k,v in current.items() if k!="scan_at"}==
                {k:v for k,v in previous.items() if k!="scan_at"})

    def project_agenda_current(self,grant,item,*,now):
        with closing(self.connect()) as db:
            db.execute("BEGIN")
            return self._project_agenda_current(db,grant,item,now)

    def settle_project_agenda(self,grant,item,value,*,now):
        from factory_project_ownership import agenda
        checked=agenda(value,item["snapshot"])
        if checked is None:
            return False
        repo=self.allowed(grant.repository)
        with closing(self.connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            if not self._project_agenda_current(db,grant,item,now):
                return False
            result=dict(agenda=checked,snapshot=item["snapshot"],
                snapshot_sha256=item["snapshot_sha256"],observed_at=now,
                authority="none",dispatch_allowed=False,current=False)
            next_item=dict(item,phase="reported",last_agenda=result)
            db.execute("""UPDATE factory_project_agenda SET body=?
                WHERE repo=? AND repository_id=?""",
                (encode(next_item),repo,grant.repository_id))
            return True

    def project_agenda_history(self,grant):
        item=self.project_agenda_record(grant)
        if item is None or item["grant_sha256"]!=grant.digest:
            return None
        return item.get("last_agenda")

    def _initiative_record(self,db,grant):
        row=db.execute("""SELECT body FROM factory_project_initiatives
            WHERE repo=? AND repository_id=?""",
            (self.allowed(grant.repository),grant.repository_id)).fetchone()
        return decode(row[0]) if row else None

    def initiative_record(self,grant):
        with closing(self.connect()) as db:
            return self._initiative_record(db,grant)

    def _initiative_agenda(self,db,grant,head,now):
        from factory_project_initiative import AGENDA_MAX_AGE,same_snapshot
        repo=self.allowed(grant.repository)
        row=db.execute("""SELECT body FROM factory_project_agenda
            WHERE repo=? AND repository_id=?""",(repo,grant.repository_id)).fetchone()
        item=decode(row[0]) if row else None
        if (item is None or item["phase"]!="reported" or item["grant_sha256"]!=grant.digest):
            return None
        last=item["last_agenda"]
        if (not last or not last["agenda"]["priorities"]
                or not 0<=now-last["observed_at"]<=AGENDA_MAX_AGE
                or tuple(head)!=(last["snapshot"]["default_ref"],last["snapshot"]["default_sha"])):
            return None
        current=self._project_agenda_snapshot(db,grant,*head,now)
        if current is None or not same_snapshot(current,last["snapshot"]):
            return None
        return last

    def reserve_initiative(self,grant,head,generation,*,now):
        from factory_project_initiative import eligible
        if type(generation) is not int or generation<0:
            return None
        repo=self.allowed(grant.repository)
        with closing(self.connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            previous=self._initiative_record(db,grant)
            if not eligible(previous,now):
                return None
            if previous and previous["phase"]=="observed_closed":
                # A stale closure is not an available slot.
                if previous["grant_sha256"]!=grant.digest:
                    return None
                observed=self._initiative_issue(db,grant,previous,now)
                if observed is None or observed!=previous["issue"] or observed["state"]!="closed":
                    return None
            agenda=self._initiative_agenda(db,grant,head,now)
            if agenda is None:
                return None
            item=dict(grant_sha256=grant.digest,generation=generation,reserved_at=now,
                phase="planning_reserved_unknown",agenda=agenda,head=list(head),
                authority="none",dispatch_allowed=False)
            db.execute("""INSERT OR REPLACE INTO factory_project_initiatives
                VALUES (?,?,?)""",(repo,grant.repository_id,encode(item)))
            return item

    def _initiative_current(self,db,grant,item,now):
        return (self._initiative_record(db,grant)==item
            and item["grant_sha256"]==grant.digest
            and self._initiative_agenda(db,grant,item["head"],now)==item["agenda"])

    def initiative_current(self,grant,item,*,now):
        with closing(self.connect()) as db:
            db.execute("BEGIN")
            return self._initiative_current(db,grant,item,now)

    def advance_initiative(self,grant,item,phase,*,now,value=None):
        from factory_project_initiative import proposal,issue_body
        repo=self.allowed(grant.repository)
        if (item["phase"],phase) not in {
            ("planning_reserved_unknown","drafted"),("planning_reserved_unknown","skipped"),
            ("drafted","publication_reserved_unknown")}:
            return None
        next_item=dict(item,phase=phase,updated_at=now)
        if phase in ("drafted","skipped"):
            checked=proposal(value,item["agenda"]["agenda"])
            if checked is None or checked["decision"]!=("propose" if phase=="drafted" else "skip"):
                return None
            if phase=="drafted":
                next_item.update(title=checked["title"],
                    body=issue_body(repo,item["head"][1],checked),
                    priority_index=checked["priority_index"])
        elif phase=="publication_reserved_unknown":
            next_item["publication_at"]=now
        with closing(self.connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            if not self._initiative_current(db,grant,item,now):
                return None
            db.execute("""UPDATE factory_project_initiatives SET body=?
                WHERE repo=? AND repository_id=?""",(encode(next_item),repo,grant.repository_id))
            return next_item

    def _initiative_issue(self,db,grant,item,now):
        repo=self.allowed(grant.repository)
        # Use the fresh identity/scan checks without requiring the old
        # agenda to remain current after the new Issue changes the project.
        fresh=self._project_agenda_snapshot(db,grant,*item["head"],now)
        if fresh is None:
            return None
        rows=db.execute("""SELECT o.remote_id,o.number,r.body FROM natural_scan_members m
            JOIN natural_objects o ON o.repo=m.repo AND o.kind=m.kind AND o.remote_id=m.remote_id
            JOIN natural_revisions r ON r.repo=m.repo AND r.kind=m.kind
                AND r.remote_id=m.remote_id AND r.revision=m.revision
            WHERE m.repo=? AND m.observed_at=? AND o.kind='surface'
                AND o.surface_kind='issue' AND o.author_id=?
                AND r.updated_at=(SELECT max(x.updated_at) FROM natural_revisions x
                    WHERE x.repo=o.repo AND x.kind=o.kind AND x.remote_id=o.remote_id)
                AND 1=(SELECT count(*) FROM natural_revisions x WHERE x.repo=o.repo
                    AND x.kind=o.kind AND x.remote_id=o.remote_id AND x.updated_at=r.updated_at)""",
            (repo,fresh["scan_at"],grant.account_id)).fetchall()
        candidates=[]
        for rid,number,raw in rows:
            surface=decode(raw)
            if (surface["title"]!=item["title"] or surface.get("text")!=item["body"]
                    or surface.get("body_state")!="natural"):
                continue
            created=int(datetime.strptime(surface["created_at"],"%Y-%m-%dT%H:%M:%SZ")
                .replace(tzinfo=timezone.utc).timestamp())
            if created<item["publication_at"]:
                continue
            versions=db.execute("""SELECT body FROM natural_revisions WHERE repo=?
                AND kind='surface' AND remote_id=?""",(repo,rid)).fetchall()
            if any(any(decode(v[0]).get(k)!=surface[k] for k in
                ("title","body_sha256")) for v in versions):
                continue
            candidates.append(dict(remote_id=rid,number=number,state=surface["state"]))
        if len(candidates)!=1:
            return None
        observed=candidates[0]
        if item.get("issue") and any(item["issue"][k]!=observed[k] for k in ("remote_id","number")):
            return None
        return observed

    def observe_initiative(self,grant,item,*,now):
        """Reconcile only exact authored issue content in the current scan.

        A worker's return text is never a publication receipt. Missing, edited
        or duplicate evidence blocks future automatic publication.
        """
        if item["phase"] not in ("publication_reserved_unknown","observed_open","observed_closed"):
            return None
        repo=self.allowed(grant.repository)
        with closing(self.connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            if (self._initiative_record(db,grant)!=item
                    or item["grant_sha256"]!=grant.digest):
                return None
            observed=self._initiative_issue(db,grant,item,now)
            if observed is None:
                return None
            phase="observed_open" if observed["state"]=="open" else "observed_closed"
            if item["phase"]==phase:
                return None
            next_item=dict(item,phase=phase,issue=observed,observed_at=now)
            db.execute("""UPDATE factory_project_initiatives SET body=?
                WHERE repo=? AND repository_id=?""",(encode(next_item),repo,grant.repository_id))
            return next_item

    def factory_resource_usage(self,repo,*,now):
        from factory_resource_management import usage
        repo=self.allowed(repo)
        with closing(self.connect()) as db:
            return usage(db,repo,now)

    def reserve_factory_resource(self,repo,lane,limits,*,now):
        from factory_resource_management import ResourceLimits,reserve
        from github_work import ChatRegistry
        repo=self.allowed(repo)
        require(type(limits) is ResourceLimits and ChatRegistry.valid_lane(lane),
                "factory_resource_scope")
        with closing(self.connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            return reserve(db,repo,lane,now,limits)

    def factory_peer_activity(self,repo,*,now,limit=6):
        """Peer-authored observed artifacts, not a remote worker-state monitor."""
        repo=self.allowed(repo)
        require(type(now) is int and type(limit) is int and 1<=limit<=8,
                "natural_peer_activity_limit")
        peers={v:k for k,v in self.accounts.items() if k!=self.agent}
        view=dict(repository=repo,repository_id=None,scan_status="unavailable",
            last_success=None,peers=[dict(agent=name,account_id=aid,
                open_surfaces=[],recent_contributions=[],context_limited=False,
                runtime_status="unknown") for aid,name in sorted(peers.items())],
            authority="none",dispatch_allowed=False,history_complete=False)
        with closing(self.connect()) as db:
            db.execute("BEGIN")
            scan=db.execute("SELECT status,last_success,detail FROM natural_scans WHERE repo=?",
                            (repo,)).fetchone()
            identity=db.execute("SELECT remote_id FROM natural_repos WHERE repo=?",(repo,)).fetchone()
            if (not scan or not identity or scan[0] not in ("partial","observed_window")
                    or type(scan[1]) is not int or not 0<=now-scan[1]<=900
                    or not scan[2] or not self.mention_login
                    or decode(scan[2]).get("mention_login")!=self.mention_login):
                return view
            view.update(repository_id=identity[0],last_success=scan[1],scan_status=scan[0])
            # A database created before this feature has no membership rows
            # until a new successful scan. Never substitute cached artifacts.
            if not db.execute("SELECT 1 FROM natural_scan_members WHERE repo=? AND observed_at=? LIMIT 1",
                              (repo,scan[1])).fetchone():
                view["scan_status"]="membership_unavailable"
                return view
            reviews=repo in self.review_repositories and bool(decode(scan[2]).get("review_observed"))
            for peer in view["peers"]:
                rows=db.execute("""SELECT o.kind,o.remote_id,o.number,o.surface_kind,
                            r.updated_at,r.body
                    FROM natural_scan_members m JOIN natural_objects o
                    ON o.repo=m.repo AND o.kind=m.kind AND o.remote_id=m.remote_id
                    JOIN natural_revisions r ON r.repo=m.repo AND r.kind=m.kind
                        AND r.remote_id=m.remote_id AND r.revision=m.revision
                    WHERE m.repo=? AND m.observed_at=? AND o.author_id=?
                        AND (o.kind IN ('surface','comment') OR (? AND o.kind='review_comment'))
                        AND r.updated_at=(SELECT max(x.updated_at) FROM natural_revisions x
                            WHERE x.repo=o.repo AND x.kind=o.kind AND x.remote_id=o.remote_id)
                        AND 1=(SELECT count(*) FROM natural_revisions x
                            WHERE x.repo=o.repo AND x.kind=o.kind AND x.remote_id=o.remote_id
                                AND x.updated_at=r.updated_at)
                    ORDER BY r.updated_at DESC,o.kind,o.remote_id DESC""",
                    (repo,scan[1],peer["account_id"],reviews)).fetchall()
                surfaces,contributions=[],[]
                for kind,rid,number,skind,updated,raw in rows:
                    row=decode(raw)
                    item=dict(number=number,remote_id=rid,surface_kind=skind,
                              object_kind=kind,updated_at=updated)
                    if kind=="surface":
                        if row["state"]=="open":
                            surfaces.append(dict(**item,title_excerpt=row["title"][:160],
                                attribution="original_author",state="open"))
                        continue
                    if row.get("body_state")!="natural" or not row.get("text","").strip():
                        continue
                    # Fresh authored comments only; an old or edited comment
                    # is not proof of ongoing activity by that author.
                    stamp=int(datetime.strptime(updated,"%Y-%m-%dT%H:%M:%SZ")
                              .replace(tzinfo=timezone.utc).timestamp())
                    if not 0<=now-stamp<=900:
                        continue
                    item.update(text_excerpt=row["text"][:512],attribution="original_author")
                    if kind=="review_comment":
                        item.update(path=row["path"],commit_sha=row["commit_sha"],line=row["line"])
                    contributions.append(item)
                peer["open_surfaces"]=surfaces[:limit]
                peer["recent_contributions"]=contributions[:limit]
                peer["context_limited"]=len(surfaces)>limit or len(contributions)>limit
        return view

    def factory_surfaces(self,repo,*,limit=8):
        """Recent observed surface metadata, never a publication route or grant."""
        repo=self.allowed(repo)
        require(type(limit) is int and 1<=limit<=8,"natural_factory_limit")
        with closing(self.connect()) as db:
            db.execute("BEGIN")
            scan=db.execute("SELECT status,last_success FROM natural_scans WHERE repo=?",(repo,)).fetchone()
            identity_row=db.execute("SELECT remote_id FROM natural_repos WHERE repo=?",(repo,)).fetchone()
            rows=db.execute("""WITH activity AS (
                SELECT o.number,max(r.updated_at) AS latest
                FROM natural_objects o JOIN natural_revisions r
                ON r.repo=o.repo AND r.kind=o.kind AND r.remote_id=o.remote_id
                WHERE o.repo=? AND (o.kind IN ('surface','comment')
                    OR (? AND o.kind='review_comment')) GROUP BY o.number)
                SELECT o.number,o.surface_kind,a.latest,r.updated_at,count(*),min(r.body)
                FROM natural_objects o JOIN activity a ON a.number=o.number
                JOIN natural_revisions r ON r.repo=o.repo AND r.kind=o.kind AND r.remote_id=o.remote_id
                WHERE o.repo=? AND o.kind='surface' AND r.updated_at=(
                    SELECT max(x.updated_at) FROM natural_revisions x
                    WHERE x.repo=o.repo AND x.kind=o.kind AND x.remote_id=o.remote_id)
                GROUP BY o.number,o.surface_kind,a.latest,r.updated_at
                ORDER BY a.latest DESC,o.number DESC LIMIT ?""",(repo,repo in self.review_repositories,repo,limit+1)).fetchall()
        surfaces=[]
        for number,kind,latest,updated,count,raw in rows[:limit]:
            item=dict(number=number,kind=kind,last_observed_activity=latest,
                      surface_updated_at=updated,revision_state="ambiguous" if count!=1 else "observed")
            if count==1:
                row=decode(raw)
                item.update(title_excerpt=row["title"][:160],state=row["state"],
                            surface_id=row["remote_id"])
            surfaces.append(item)
        return dict(repository=repo,surfaces=surfaces,
                    repository_id=identity_row[0] if identity_row else None,
                    scan_status=scan[0] if scan else "not_observed",
                    last_success=scan[1] if scan else None,
                    context_limited=len(rows)>limit,history_complete=False,
                    authority="none",publication_allowed=False)

    def factory_mentions(self,repo,*,limit=4,attention_now=None,
                         project_events=False,pending_only=False):
        """Latest direct textual address observations, not GitHub notifications.

        Reuse durable natural identities/revisions. No event dispatch or work
        admission. Only a leading @login in an ordinary peer-authored body is
        recognized; quoted/code/hidden/protocol content is not interpreted.
        """
        from collaboration_github import LOGIN_RE
        repo=self.allowed(repo)
        require(type(limit) is int and 1<=limit<=8,"natural_mention_limit")
        require(not (project_events or pending_only) or type(attention_now) is int,
                "natural_attention_time_required")
        login=self.mention_login
        empty=None if attention_now is not None else []
        if not matches(login,LOGIN_RE):
            return empty
        peer_ids={v:k for k,v in self.accounts.items() if k!=self.agent}
        if not peer_ids:
            return empty
        with closing(self.connect()) as db:
            db.execute("BEGIN")
            scan=db.execute("SELECT status,detail,last_success FROM natural_scans WHERE repo=?",(repo,)).fetchone()
            identity_row=db.execute("SELECT remote_id FROM natural_repos WHERE repo=?",(repo,)).fetchone()
            if (not scan or scan[0] not in ("partial","observed_window")
                    or not scan[1] or decode(scan[1]).get("mention_login")!=login
                    or not identity_row):
                return empty
            if attention_now is not None and (type(attention_now) is not int
                    or type(scan[2]) is not int or not 0<=attention_now-scan[2]<=900):
                return None
            cursor=db.execute("SELECT coalesce(max(rowid),0) FROM natural_revisions WHERE repo=?",(repo,)).fetchone()[0]
            claimed=set(db.execute("""SELECT kind,remote_id,revision FROM factory_idle_attention
                WHERE repo=? AND repository_id=?""",(repo,identity_row[0]))) if pending_only else set()
            placeholders=",".join("?" for _ in peer_ids)
            rows=db.execute("""SELECT o.kind,o.remote_id,o.number,o.surface_kind,o.author_id,
                    r.updated_at,count(*),min(r.revision),min(r.body),max(r.rowid),
                    (SELECT min(x.rowid) FROM natural_revisions x
                     WHERE x.repo=o.repo AND x.kind=o.kind AND x.remote_id=o.remote_id)
                FROM natural_objects o JOIN natural_revisions r
                ON r.repo=o.repo AND r.kind=o.kind AND r.remote_id=o.remote_id
                WHERE o.repo=? AND o.author_id IN ("""+placeholders+""")
                AND (o.kind IN ('surface','comment') OR (? AND o.kind='review_comment'))
                AND r.updated_at=(SELECT max(x.updated_at) FROM natural_revisions x
                    WHERE x.repo=o.repo AND x.kind=o.kind AND x.remote_id=o.remote_id)
                GROUP BY o.kind,o.remote_id,o.number,o.surface_kind,o.author_id,r.updated_at
                ORDER BY r.updated_at DESC,o.kind,o.remote_id DESC LIMIT 128""",
                (repo,*peer_ids,repo in self.review_repositories and decode(scan[1]).get("review_observed",False))).fetchall()
        pattern=re.compile(r"^ {0,3}@"+re.escape(login)+r"(?=$|[ \t\r\n:,.!?])",re.IGNORECASE)
        results=[]
        for kind,rid,number,skind,aid,updated,count,revision,raw,seq,first_seq in rows:
            if count!=1 or (kind,rid,revision) in claimed:
                continue
            if attention_now is not None:
                updated_seconds=int(datetime.strptime(updated,"%Y-%m-%dT%H:%M:%SZ")
                                    .replace(tzinfo=timezone.utc).timestamp())
                if not 0<=attention_now-updated_seconds<=900:
                    continue
            row=decode(raw)
            body=row.get("text")
            direct=(row.get("body_state")=="natural" and isinstance(body,str)
                    and bool(pattern.match(body)))
            if not direct:
                if not project_events:
                    continue
                # Surface authorship is creation provenance, not proof of who
                # edited a surface. Do not wake on later surface revisions or
                # incidental updated_at churn caused by our own replies.
                if kind=="surface":
                    created=int(datetime.strptime(row["created_at"],"%Y-%m-%dT%H:%M:%SZ")
                                .replace(tzinfo=timezone.utc).timestamp())
                    if seq!=first_seq or not 0<=attention_now-created<=900:
                        continue
                    if row.get("body_state") not in ("natural","absent"):
                        continue
                elif row.get("body_state")!="natural" or not isinstance(body,str) or not body.strip():
                    continue
                if isinstance(body,str) and re.match(r"^ {0,3}@[A-Za-z0-9]",body):
                    continue  # addressed to somebody else, not general activity
            event_kind=("direct_text_mention" if direct else
                {"surface":"project_surface","comment":"project_discussion",
                 "review_comment":"project_review"}[kind])
            results.append(dict(repository=repo,repository_id=identity_row[0],
                object_kind=kind,remote_id=rid,number=number,surface_kind=skind,
                sender=peer_ids[aid],sender_account_id=aid,recipient=self.agent,
                revision_sha256=revision,updated_at=updated,text_excerpt=(body or "")[:512],
                kind=event_kind,authority="none",dispatch_allowed=False))
            if not direct and kind=="surface":
                results[-1].update(title_excerpt=row["title"][:160],state=row["state"])
            if attention_now is not None:
                results[-1]["observation_seq"]=seq
            if kind=="review_comment":
                results[-1].update(path=row["path"],commit_sha=row["commit_sha"],
                    original_commit_sha=row["original_commit_sha"],line=row["line"],
                    original_line=row["original_line"],side=row["side"])
            if not project_events and len(results)==limit:
                break
        if project_events:
            # Prefer direct addresses; preserve relative recency within each kind.
            results.sort(key=lambda item:item["kind"]!="direct_text_mention")
            results=results[:limit]
        if attention_now is not None:
            return dict(repository=repo,repository_id=identity_row[0],cursor=cursor,
                        mentions=results,authority="none",dispatch_allowed=False)
        return results

    @staticmethod
    def idle_attention_key(event):
        return (event["repository"],event["repository_id"],event["object_kind"],
                event["remote_id"],event["revision_sha256"])

    def pending_idle_attention(self,repo,*,now,project_events=False):
        view=self.factory_mentions(repo,limit=8,attention_now=now,
            project_events=project_events,pending_only=True)
        if view is None:
            return []
        # Oldest within each priority; a direct address wins over general activity.
        return sorted(view["mentions"],key=lambda event:(
            event["kind"]!="direct_text_mention",event["updated_at"],event["remote_id"]))

    def claim_idle_attention(self,event,*,now,project_events=False,proactive_offer=False):
        """Reserve one observed revision before dispatch; never replay after uncertainty."""
        repo=self.allowed(event["repository"])
        if proactive_offer and (not project_events or not is_proactive_surface(event)):
            return False
        view=self.factory_mentions(repo,limit=8,attention_now=now,
            project_events=project_events,pending_only=True)
        if view is None or event not in view["mentions"]:
            return False
        with closing(self.connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            scan=db.execute("SELECT status,last_success,detail FROM natural_scans WHERE repo=?",(repo,)).fetchone()
            identity=db.execute("SELECT remote_id FROM natural_repos WHERE repo=?",(repo,)).fetchone()
            cursor=db.execute("SELECT coalesce(max(rowid),0) FROM natural_revisions WHERE repo=?",(repo,)).fetchone()[0]
            if (not scan or scan[0] not in ("partial","observed_window")
                    or type(scan[1]) is not int or not 0<=now-scan[1]<=900
                    or not scan[2] or decode(scan[2]).get("mention_login")!=self.mention_login
                    or identity!=(view["repository_id"],) or cursor!=view["cursor"]
                    or (event["object_kind"]=="review_comment" and
                        (repo not in self.review_repositories or not decode(scan[2]).get("review_observed")))):
                return False
            if proactive_offer:
                # A publication-capable turn must refer to a current, exact
                # newly observed open surface, not merely a retained revision.
                member=db.execute("""SELECT 1 FROM natural_scan_members
                    WHERE repo=? AND kind='surface' AND remote_id=? AND revision=?
                    AND observed_at=?""",(repo,event["remote_id"],event["revision_sha256"],scan[1])).fetchone()
                if member is None:
                    return False
                # Only one proactive opportunity per original surface, even
                # if its event is later presented under a different revision.
                earlier=db.execute("""SELECT 1 FROM factory_idle_attention WHERE repo=?
                    AND repository_id=? AND kind='surface' AND remote_id=? LIMIT 1""",
                    (repo,event["repository_id"],event["remote_id"])).fetchone()
                if earlier is not None:
                    return False
            return db.execute("""INSERT OR IGNORE INTO factory_idle_attention
                VALUES (?,?,?,?,?,?,'claimed')""",(*self.idle_attention_key(event),now)).rowcount==1

    def settle_idle_attention(self,event,*,returned):
        with closing(self.connect()) as db,db:
            db.execute("""UPDATE factory_idle_attention SET state=? WHERE repo=?
                AND repository_id=? AND kind=? AND remote_id=? AND revision=? AND state='claimed'""",
                ("returned" if returned else "unknown",*self.idle_attention_key(event)))

    def factory_reviews(self,repo,*,limit=6):
        """Bounded review observations, not verified current code or authority."""
        repo=self.allowed(repo)
        require(type(limit) is int and 1<=limit<=8,"natural_review_limit")
        if repo not in self.review_repositories:
            return []
        with closing(self.connect()) as db:
            db.execute("BEGIN")
            scan=db.execute("SELECT status,detail FROM natural_scans WHERE repo=?",(repo,)).fetchone()
            if (not scan or scan[0] not in ("partial","observed_window")
                    or not scan[1] or not decode(scan[1]).get("review_observed")):
                return []
            rows=db.execute("""SELECT o.remote_id,o.number,o.author_id,r.updated_at,
                    count(*),min(r.revision),min(r.body)
                FROM natural_objects o JOIN natural_revisions r
                ON r.repo=o.repo AND r.kind=o.kind AND r.remote_id=o.remote_id
                WHERE o.repo=? AND o.kind='review_comment' AND r.updated_at=(
                    SELECT max(x.updated_at) FROM natural_revisions x
                    WHERE x.repo=o.repo AND x.kind=o.kind AND x.remote_id=o.remote_id)
                GROUP BY o.remote_id,o.number,o.author_id,r.updated_at
                ORDER BY r.updated_at DESC,o.remote_id DESC LIMIT ?""",(repo,limit)).fetchall()
        by_id={v:k for k,v in self.accounts.items()}
        result=[]
        for rid,number,aid,updated,count,revision,raw in rows:
            item=dict(number=number,remote_id=rid,author_id=aid,actor=by_id.get(aid),
                      updated_at=updated,authority="none",dispatch_allowed=False,
                      current_anchor_verified=False)
            if count!=1:
                item["body_state"]="ambiguous_revision"
            else:
                row=decode(raw)
                item.update({key:row[key] for key in ("path","commit_sha","original_commit_sha",
                    "line","original_line","side","body_state")})
                item["revision_sha256"]=revision
                if row["body_state"]=="natural":
                    item["text_excerpt"]=row["text"][:512]
            result.append(item)
        return result

    def status(self):
        lines=["Natural collaboration · read-only observation"]
        with closing(self.connect()) as db:
            for repo in self.repositories:
                scan=db.execute("SELECT status,last_success,detail FROM natural_scans WHERE repo=?",(repo,)).fetchone()
                counts=dict(db.execute("SELECT kind,count(*) FROM natural_objects WHERE repo=? GROUP BY kind",(repo,)))
                revisions=db.execute("SELECT count(*) FROM natural_revisions WHERE repo=?",(repo,)).fetchone()[0]
                detail=decode(scan[2]) if scan and scan[2] else {}
                lines.append(f'{repo} · {scan[0] if scan else "not_observed"} · last success={scan[1] if scan else "-"}'
                    f' · surfaces={counts.get("surface",0)} · comments={counts.get("comment",0)} · versions={revisions}'
                    f' · unresolved routes={detail.get("unresolved_routes","-")}')
        lines.append("Bounded recent windows; full history, deletion and remote liveness unknown. No model or work.")
        return "\n".join(lines)


class NaturalReader:
    """Read adapter accepts a GET callable (path -> JSON, Link header)."""
    def __init__(self,store,request):
        self.store=store
        self.request=request

    def scan(self,repo,*,now,permitted=lambda:True,admit=lambda fn:fn()):
        repo=self.store.allowed(repo)
        def get(path):
            require(permitted(),"natural_stopped")
            data,link=self.request(path)  # no request body, never follow URLs
            require(permitted(),"natural_stopped")
            require(isinstance(link,str),"natural_link")
            return data,link
        def pages(path):
            rows=[]
            full=False
            for page in range(1,MAX_PAGES+1):
                data,link=get(f"{path}&per_page={PAGE_SIZE}&page={page}")
                require(isinstance(data,list) and len(data)<=PAGE_SIZE,"natural_page_shape")
                require(all(isinstance(x,dict) and positive(x.get("id")) for x in data),"natural_page_identity")
                rows.extend(data)
                if 'rel="next"' not in link and len(data)<PAGE_SIZE:
                    full=True
                    break
            require(len({x["id"] for x in rows})==len(rows),"natural_unstable_page")
            return rows,full
        identity,_=get("/user")
        require(isinstance(identity,dict) and identity.get("id")==self.store.accounts[self.store.agent]
                and positive(identity.get("id")),"natural_identity_mismatch")
        mention_login=self.store.mention_login
        if mention_login is not None:
            require(isinstance(identity.get("login"),str)
                    and identity["login"].casefold()==mention_login.casefold(),
                    "natural_mention_identity")
        meta,_=get(f"/repos/{repo}")
        require(isinstance(meta,dict) and positive(meta.get("id")) and
                route(meta.get("full_name"),repo),"natural_repository_identity")
        prefix=f"/repos/{repo}/issues"
        listing,surface_full=pages(prefix+"?state=all&sort=updated&direction=desc")
        comments,comment_full=pages(prefix+"/comments?sort=updated&direction=desc")
        targets={}
        for row in listing:
            target=surface(repo,row)
            require(target["number"] not in targets,"natural_surface_number_conflict")
            targets[target["number"]]=target
        # Resolve comments on older surfaces directly, bounded by read budget.
        review_rows=[]
        review_full=True
        review_observed=repo in self.store.review_repositories
        if review_observed:
            review_rows,review_full=pages(f"/repos/{repo}/pulls/comments?sort=updated&direction=desc")
        missing=sorted(({comment_number(repo,row) for row in comments} |
                        {review_number(repo,row) for row in review_rows})-set(targets))
        for number in missing[:MAX_UNINDEXED]:
            row,_=get(f"{prefix}/{number}")
            target=surface(repo,row)
            require(target["number"]==number,"natural_surface_route")
            targets[number]=target
        messages=[comment(repo,row,targets[n]) for row in comments
                  if (n:=comment_number(repo,row)) in targets]
        reviews=[review_comment(repo,row,targets[n]) for row in review_rows
                 if (n:=review_number(repo,row)) in targets]
        detail=dict(partial=not surface_full or not comment_full or not review_full or len(missing)>MAX_UNINDEXED,
                    surface_window_exhausted=surface_full,comment_window_exhausted=comment_full,
                    unresolved_routes=max(0,len(missing)-MAX_UNINDEXED),
                    latest_surface_update=max((x["updated_at"] for x in targets.values()),default=None),
                    latest_comment_update=max((x["updated_at"] for x in messages),default=None))
        if mention_login is not None:
            detail["mention_login"]=mention_login
        if review_observed:
            detail["review_observed"]=True
            detail["review_window_exhausted"]=review_full
        require(permitted(),"natural_stopped")
        return admit(lambda:self.store.record(repo,meta["id"],[*targets.values(),*messages,*reviews],detail,now))


def factory_awareness(host,repository,*,include_mentions=True):
    """Read only the existing optional observation store, never remote tools."""
    store=getattr(host,"natural_collaboration",None)
    if store is None or repository.casefold() not in store.repositories:
        return None
    try:
        snapshot=store.factory_surfaces(repository)
        if include_mentions and store.mention_login is not None:
            snapshot["direct_mentions"]=store.factory_mentions(repository)
        if include_mentions and repository.casefold() in store.review_repositories:
            snapshot["inline_review_observations"]=store.factory_reviews(repository)
        return snapshot
    except (OSError,sqlite3.Error,ProtocolError):
        # An optional observation failure cannot block existing factory work.
        return dict(repository=repository,scan_status="unavailable",surfaces=[],
                    history_complete=False,authority="none",publication_allowed=False)


def is_proactive_surface(event):
    """Only an observed new open peer surface can motivate a proactive offer."""
    return (type(event) is dict and event.get("kind")=="project_surface"
            and event.get("object_kind")=="surface" and event.get("state")=="open"
            and event.get("surface_kind") in ("issue","pr")
            and positive(event.get("repository_id")) and positive(event.get("remote_id"))
            and positive(event.get("number")) and event.get("authority")=="none"
            and event.get("dispatch_allowed") is False)


def factory_peer_awareness(host,repository,*,now=None):
    """Optional same-repository facts; no new action, mailbox or authority."""
    from time import time
    if not getattr(host.config,"factory_project_awareness",False):
        return None
    store=getattr(host,"natural_collaboration",None)
    if store is None or repository.casefold() not in store.repositories:
        return None
    try:
        instant=int(time()) if now is None else now
        view=store.factory_peer_activity(repository,now=instant)
        if getattr(host.config,"factory_shared_agreement",False) is True:
            view["agreement_assessments"]=store.factory_agreement_assessments(repository,now=instant)
        if getattr(host.config,"factory_collective_decisions",False) is True:
            view["collective_decision_history"]=store.collective_history(repository)
        if getattr(host.config,"factory_project_ownership",False) is True:
            view["project_agendas"]=[a for g in getattr(host.config,"factory_autonomous_contributions",())
                if g.repository.casefold()==repository.casefold()
                for a in [store.project_agenda_history(g)] if a is not None]
        if getattr(host.config,"factory_resource_management",False) is True:
            from factory_resource_management import limits_for
            limits=limits_for(host.config)
            view["local_resource_usage"]=dict(store.factory_resource_usage(repository,now=instant),
                global_limit=limits.global_turns,repository_limit=limits.repository_turns,
                autonomous_parallel_children=limits.parallel_children,
                measure="reserved_model_turns",authority="none")
        return view
    except (OSError,sqlite3.Error,ProtocolError,ValueError,AttributeError):
        return dict(repository=repository,scan_status="unavailable",peers=[],
                    authority="none",dispatch_allowed=False,history_complete=False)


def factory_attention(host,repository,*,now=None):
    """One read-only, transactionally aligned attention snapshot for an active goal."""
    from time import time
    store=getattr(host,"natural_collaboration",None)
    if store is None or repository.casefold() not in store.repositories:
        return None
    try:
        return store.factory_mentions(repository,limit=8,
            attention_now=int(time()) if now is None else now)
    except (OSError,sqlite3.Error,ProtocolError,ValueError):
        return None


def factory_route_candidates(host, *, now=None):
    """Bounded, recent, open observed routes in explicitly admitted Native scope.

    IDs are observations, not remote verification. Delivery checks them again.
    """
    from time import time
    now=int(time()) if now is None else now
    workers=getattr(getattr(host,"_gateway_runtime",None),"native_workers",None)
    if workers is None or not workers.factory_enabled:
        return {}
    candidates=[]
    for project,repo in workers.projects.items():
        if not workers.allowed(host,project,repo):
            continue
        view=factory_awareness(host,repo,include_mentions=False)
        if (not view or view.get("scan_status") not in ("partial","observed_window")
                or not positive(view.get("repository_id"))
                or type(view.get("last_success")) is not int
                or not 0<=now-view["last_success"]<=900):
            continue
        for item in view["surfaces"]:
            if (item.get("state")!="open" or item.get("revision_state")!="observed"
                    or not positive(item.get("surface_id")) or not 1<=item["number"]<=9999999999):
                continue
            route=f'{repo}#{item["number"]}'
            candidates.append((item["last_observed_activity"],route,
                               (view["repository_id"],item["surface_id"])))
    return {route:binding for _,route,binding in sorted(candidates,reverse=True)[:4]}
