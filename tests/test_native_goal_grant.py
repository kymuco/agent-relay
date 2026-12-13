"""Offline explicit goal delegation; resource limits are not achievement."""
import json
import sqlite3
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

from cognitive_response_contract import ContractError, canonical, sha
import test_native_judgment_wake as fixture


class NativeGoalGrantTests(unittest.TestCase):
    def setUp(self):
        self.f=fixture.NativeWakeTests()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.history=self.f.history
        self.binding=self.f.binding
        self.gen=self.f.gen
        self.catalog=self.f.catalog
        self.allowed=self.f.f.allowed
        self.trusted=None
        scope=self.history()._access(self.binding,self.gen,self.allowed,
                                     lambda db,chain:chain.scope)
        self.grant=dict(schema='agentrelay.native-goal-grant.v1',
            grant_id='a'*32,scope_sha256=sha(canonical(scope)),
            owner_id=scope['owner_id'],chat_id=scope['chat_id'],
            generation=self.gen,source_update_id=scope['context']['update_id']+1,
            source_message_id=scope['context']['message_id']+1,
            authorization_sha256='b'*64,capability='advisory_model_turn',
            created_at=1000,expires_at=2000,max_model_calls=2)
        self.trusted=canonical(self.grant)

    def allowed_grant(self,scope,grant):
        return (scope['binding']==self.binding and canonical(grant)==self.trusted)

    def install(self,grant=None):
        return self.history().install_goal_grant(self.binding,self.gen,
            self.grant if grant is None else grant,now=1000,
            allowed=self.allowed,allowed_grant=self.allowed_grant)

    def args(self,now=1001):
        return dict(grant_sha256=sha(canonical(self.grant)),now=now,
                    allowed_grant=self.allowed_grant)

    def reserve(self,wake,catalog=None,now=1001,**overrides):
        return self.history().reserve_wake(self.binding,self.gen,
            self.catalog if catalog is None else catalog,wake,allowed=self.allowed,
            allowed_wake=self.f.allowed_wake,**(self.args(now)|overrides))

    def ack(self,prepared,ack,parent='initial-parent',now=1001):
        return self.history().acknowledge_wake(self.binding,self.gen,
            prepared.intent,ack,expected_parent=parent,allowed=self.allowed,
            allowed_wake=self.f.allowed_wake,**self.args(now))

    def finish(self,prepared,receipt,now=1001):
        return self.history().settle_wake(self.binding,self.gen,
            prepared.intent,receipt,allowed=self.allowed,
            allowed_wake=self.f.allowed_wake,**self.args(now))

    def status(self,now=1001):
        return self.history().goal_grant_status(self.binding,self.gen,now=now,
                   allowed=self.allowed,allowed_grant=self.allowed_grant)

    def test_entry_point(self):
        self.assertTrue(callable(getattr(self.history(),'install_goal_grant',None)))

    def test_new_explicit_grant_and_legacy_bypass_denied(self):
        self.assertIsNone(self.status())
        saved=self.trusted
        self.trusted=None
        self.assertFalse(self.install())
        self.trusted=saved
        self.assertTrue(self.install())
        self.assertFalse(self.install())
        self.assertIsNone(self.f.f.prepare())
        event=self.f.wake()
        self.assertIsNone(self.f.reserve(event))
        prepared=self.reserve(event)
        self.assertEqual(json.loads(prepared.snapshot)['grant_sha256'],self.args()['grant_sha256'])
        ack,receipt,_=self.f.f.make_receipt(prepared)
        self.assertFalse(self.f.ack(prepared,ack))
        self.assertTrue(self.ack(prepared,ack))
        self.assertFalse(self.f.finish(prepared,receipt))
        self.assertTrue(self.finish(prepared,receipt))

    def test_budget_is_a_resource_hold_not_completion(self):
        self.assertTrue(self.install())
        prepared=self.reserve(self.f.wake())
        self.assertEqual(self.status()['used_model_calls'],1)
        self.assertIsNone(self.reserve(self.f.wake(2)))
        ack,receipt,_=self.f.f.make_receipt(prepared)
        self.assertTrue(self.ack(prepared,ack))
        self.assertTrue(self.finish(prepared,receipt))
        catalog=dict(self.catalog,new='New independent observation')
        event=self.f.wake(2,kind='evidence_changed',previous=receipt.receipt_sha256,catalog=catalog)
        prepared=self.reserve(event,catalog)
        ack,receipt,_=self.f.f.make_receipt(prepared,parent='assistant-1',
                                             user='user-2',assistant='assistant-2')
        self.assertEqual(self.status()['used_model_calls'],2)
        self.assertTrue(self.ack(prepared,ack,parent='assistant-1'))
        self.assertTrue(self.finish(prepared,receipt))
        view=self.status()
        self.assertEqual(view['resource_state'],'exhausted')
        self.assertEqual(view['goal_state'],'uncertain')
        self.assertFalse(view['semantic_certification'])
        self.assertFalse(view['execution_authorized'])
        catalog=dict(catalog,more='Further observation')
        self.assertIsNone(self.reserve(self.f.wake(3,kind='evidence_changed',
            previous=receipt.receipt_sha256,catalog=catalog),catalog))

    def test_expiry_and_revocation_do_not_refund_or_reopen(self):
        self.assertTrue(self.install())
        self.assertIsNone(self.reserve(self.f.wake(),now=2000))
        prepared=self.reserve(self.f.wake())
        ack,receipt,_=self.f.f.make_receipt(prepared)
        self.assertFalse(self.ack(prepared,ack,now=2000))
        self.assertTrue(self.ack(prepared,ack))
        self.assertFalse(self.finish(prepared,receipt,now=2000))
        self.assertEqual(self.status(now=2000)['resource_state'],'expired')
        self.assertEqual(self.status(now=2000)['used_model_calls'],1)
        self.assertTrue(self.f.f.control.stop())
        self.assertTrue(self.f.f.control.resume())
        self.assertFalse(self.finish(prepared,receipt))
        self.assertIsNone(self.status())

    def test_grant_fields_cannot_expand_scope_or_be_model_minted(self):
        for changes in (dict(owner_id=11),dict(chat_id=-1),dict(generation=True),
                        dict(capability='commit_files'),dict(scope_sha256='0'*64),
                        dict(source_update_id=7),dict(source_message_id=17),
                        dict(max_model_calls=True),dict(max_model_calls=0),
                        dict(expires_at=1000),dict(repository='other/repo')):
            bad=dict(self.grant,**changes)
            self.trusted=canonical(bad)
            with self.subTest(changes=changes),self.assertRaises(ContractError):
                self.install(bad)
        self.trusted=canonical(self.grant)
        self.assertTrue(self.install())

    def test_grant_cannot_replace_existing_history_or_pending(self):
        self.assertIsNotNone(self.f.reserve(self.f.wake()))
        self.assertFalse(self.install())

    def test_current_grant_and_authorization_checked_at_each_boundary(self):
        self.assertTrue(self.install())
        event=self.f.wake()
        self.assertIsNone(self.reserve(event,grant_sha256='0'*64))
        prepared=self.reserve(event)
        ack,receipt,_=self.f.f.make_receipt(prepared)
        saved=self.trusted
        self.trusted=None
        self.assertFalse(self.ack(prepared,ack))
        self.trusted=saved
        self.assertTrue(self.ack(prepared,ack))
        self.trusted=None
        self.assertFalse(self.finish(prepared,receipt))
        self.trusted=saved
        self.assertTrue(self.finish(prepared,receipt))

    def test_concurrent_grant_installation_and_reservation(self):
        # Existing EventJournal/ControlState serializes the shared local state.
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(lambda _:self.install(),range(2)))
        self.assertEqual(sum(results),1)
        event=self.f.wake()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(lambda _:self.reserve(event),range(2)))
        self.assertEqual(sum(r is not None for r in results),1)
        self.assertEqual(self.status()['used_model_calls'],1)

    def test_corrupt_or_removed_grant_cannot_reopen_granted_history(self):
        self.assertTrue(self.install())
        prepared=self.reserve(self.f.wake())
        with closing(sqlite3.connect(self.f.f.f.path)) as db,db:
            db.execute('DELETE FROM native_judgment_grants')
        with self.assertRaises(ContractError):
            self.f.pending()


if __name__=='__main__':
    unittest.main()
