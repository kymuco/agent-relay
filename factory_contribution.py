"""Explicit operator-owned standing authority for observed Factory contributions.

No peer or model can mint these grants. They are Native prompt/routing
boundaries, not connector ACLs or independently proven semantic consent.
"""
from dataclasses import asdict, dataclass
from hashlib import sha256
import json
import re

from collaboration_protocol import AGENT_RE, REPO_RE, encode, matches


def _positive(value):
    return type(value) is int and 0 < value <= (1 << 63) - 1


@dataclass(frozen=True)
class ContributionGrant:
    project: str
    repository: str
    repository_id: int
    agent: str
    account_id: int
    peer: str
    peer_account_id: int
    github_login: str
    goal: str

    def valid(self):
        return (type(self.project) is str
            and re.fullmatch(r"[a-zA-Z0-9_.-]{1,80}", self.project) is not None
            and matches(self.repository, REPO_RE) and _positive(self.repository_id)
            and matches(self.agent, AGENT_RE) and matches(self.peer, AGENT_RE)
            and self.agent != self.peer and _positive(self.account_id)
            and _positive(self.peer_account_id) and self.account_id != self.peer_account_id
            and type(self.github_login) is str
            and re.fullmatch(r"[a-zA-Z0-9-]{1,39}", self.github_login) is not None
            and type(self.goal) is str and 0 < len(self.goal.strip()) <= 1200
            and len(self.goal) <= 1200 and not self.goal.lstrip().startswith("/")
            and not any(ord(c) < 32 and c not in "\n\t" for c in self.goal))

    @property
    def digest(self):
        if not self.valid():
            raise ValueError("invalid_contribution_grant")
        return sha256(encode(asdict(self))).hexdigest()


def parse_grants(raw):
    """Only explicit, bounded, unambiguous operator configuration."""
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate_contribution_grant_key")
            result[key] = value
        return result
    if type(raw) is not str or len(raw) > 24000:
        raise ValueError("invalid_contribution_grants")
    rows = json.loads(raw, object_pairs_hook=unique)
    if type(rows) is not list or len(rows) > 8:
        raise ValueError("invalid_contribution_grants")
    try:
        grants = tuple(ContributionGrant(**row) for row in rows if type(row) is dict)
    except TypeError as exc:
        raise ValueError("invalid_contribution_grant") from exc
    if (len(grants) != len(rows) or not all(g.valid() for g in grants)
            or len({(g.repository.casefold(), g.peer) for g in grants}) != len(grants)):
        raise ValueError("invalid_contribution_grants")
    return grants


@dataclass(frozen=True)
class AutonomousContribution:
    grant: ContributionGrant
    reservation: dict
    source: dict
    factory: bool = True

    @property
    def proposal_id(self):
        return self.reservation["binding"]["proposal_id"]
