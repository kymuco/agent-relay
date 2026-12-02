"""NA-08.6 deterministic checks with no GitHub or CWA network."""
import unittest
from unittest.mock import Mock
from collaboration_integration import inspect_result,merged_leaves,review_body,find_review,parse_decision,review_identity
from collaboration_protocol import ProtocolError

B="a"*40
H="b"*40
T="c"*40
U="d"*40
MID="e"*32
BR="agentrelay/bot-12/mission-"+MID
ENTRY=["blob","100644","1"*40]


class IntegrationTests(unittest.TestCase):
    def item(self):
        git=Mock()
        git.ref.return_value=H
        git.commit.side_effect=lambda sha:(T,[]) if sha==B else (U,[B])
        git.tree.side_effect=lambda sha:{} if sha==T else {"a.py":ENTRY}
        m={"base":{"ref":"refs/heads/main","sha":B}}
        task={"agent":"ragna","goal":"A","criteria":["Correct"],"paths":["a.py"]}
        result=dict(status="completed",head_sha=H,branch=BR,mission_id=MID,completion_sha256="2"*64)
        return git,m,task,result

    def test_exact_base_lineage_and_scope(self):
        git,m,task,result=self.item()
        item=inspect_result(git,m,task,result)
        self.assertEqual(item["delta"],{"a.py":ENTRY})
        task["paths"]=["b.py"]
        with self.assertRaises(ProtocolError):
            inspect_result(git,m,task,result)
        task["paths"]=["a.py"]
        git.ref.return_value="3"*40
        with self.assertRaises(ProtocolError):
            inspect_result(git,m,task,result)

    def test_two_disjoint_deltas(self):
        left=dict(base_tree=T,original={},delta={"a.py":ENTRY})
        right=dict(base_tree=T,original={},delta={"b.py":ENTRY})
        combined,expected=merged_leaves(left,right)
        self.assertEqual(combined,expected)
        self.assertEqual(set(expected),{"a.py","b.py"})
        right["delta"]={"a.py":ENTRY}
        with self.assertRaises(ProtocolError):
            merged_leaves(left,right)

    def test_exact_pr_review_identity(self):
        git=Mock()
        git.client.accounts={"yuki":42}
        identity={"head_sha":H,"pr":1}
        decision={"verdict":"approve","summary":"Looks correct by inspection"}
        body=review_body(identity,decision)
        git.reviews.return_value=[dict(user={"id":42},commit_id=H,state="COMMENTED",body=body)]
        self.assertEqual(find_review(git,1,identity,"yuki"),decision)
        git.reviews.return_value[0]["commit_id"]=B
        self.assertIsNone(find_review(git,1,identity,"yuki"))
        with self.assertRaises(ProtocolError):
            parse_decision('{"verdict":"merge","summary":"go"}')
