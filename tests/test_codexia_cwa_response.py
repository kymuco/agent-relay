import json
import unittest
from dataclasses import replace
from types import SimpleNamespace as Msg
from cwa_response import (parse_json, sha, verify_readback, verify_supervisor_ack,
                          decode_verified, ResponseError, LineageError)
from codexia_json_reference import strict

class DecoderTests(unittest.TestCase):
    def test_all_original_formats(self):
        raw=json.dumps({'action':'reply','text':'Привет <escape>literal</escape> ```'},ensure_ascii=False)
        for text in (raw,'<escape>'+raw+'</escape>', '<CodeBlock language="json" editable={false}>'+raw+'</CodeBlock>', '```json\n'+raw+'\n```'):
            with self.subTest(text=text):
                self.assertEqual(parse_json(text), strict(text))
                self.assertEqual(parse_json(text)['text'],'Привет <escape>literal</escape> ```')
    def test_invalid(self):
        for raw in ('before {"x":1}', '{"x":1,"x":2}', '{"x":{"a":1,"a":2}}', '{"x":NaN}', '{"x":Infinity}', '{"x":-Infinity}', '{"x":1e999}', '<escape>{"x":1}</escape> extra', '[]', 'true','{} {}','<escape>{}</wrong>', '<CodeBlock language="json" editable={false}><escape>{}</escape></CodeBlock>', '<escape><escape>{}</escape></escape>', '<CodeBlock language="python" editable={false}>{}</CodeBlock>', '{"x":"\\ud800"}', '{"x":"\ud800"}', '', None, 4):
            with self.subTest(raw=repr(raw)):
                with self.assertRaises(ResponseError): parse_json(raw)
    def test_utf8_size(self):
        s='{"x":"я"}';self.assertEqual(parse_json(s,max_bytes=len(s.encode())),{'x':'я'})
        with self.assertRaisesRegex(ResponseError,'RESPONSE_SIZE'):parse_json(s,max_bytes=len(s.encode())-1)
        with self.assertRaisesRegex(ResponseError,'RESPONSE_SIZE'):parse_json(' '*8192+'{}')
    def test_exact_limits(self):
        for limit in (True,0,-1,2_000_001,3.5):
            with self.subTest(limit=limit):
                with self.assertRaisesRegex(ValueError,'INVALID_RESPONSE_LIMIT'):parse_json('{}',max_bytes=limit)
    def test_no_entity_or_recursive_decoding(self):
        v={'x':'&quot; \\n <CodeBlock language="json" editable={false}> { } </CodeBlock>'}
        self.assertEqual(parse_json('<escape>'+json.dumps(v)+'</escape>'),v)
    def test_escaped_unicode_pair(self):
        self.assertEqual(parse_json('{"x":"\\ud83d\\ude00"}'),{'x':'😀'})

class Client:
    def __init__(self,rows):self.rows=rows;self.calls=[]
    def get_messages(self,conversation,*,limit,roles,include_empty):
        self.calls.append((conversation,limit,roles,include_empty));return self.rows[-limit:]

def msg(mid,role,text,finish='stop'):return Msg(message_id=mid,role=role,text=text,finish_reason=finish)

def material():
    raw='<escape>{"action":"reply","text":"ok"}</escape>'
    rows=[msg('p','assistant','ready'),msg('u','user','request'),msg('partial','assistant','',None),msg('a','assistant',raw)]
    args=dict(conversation_id='chat',parent_message_id='p',parent_sha256=sha('ready'),prompt_sha256=sha('request'),user_message_id='u',assistant_message_id='a',response_sha256=sha(raw))
    return rows,args

class ReadbackTests(unittest.TestCase):
    def test_nonconsecutive_lineage(self):
        rows,args=material(); c=Client(rows);r=verify_readback(c,**args);self.assertEqual(decode_verified(r),{'action':'reply','text':'ok'});self.assertEqual(r.raw,rows[-1].text);self.assertEqual(r.response_sha256,sha(r.raw));self.assertEqual(c.calls,[('chat',10,('user','assistant'),True)])
        with self.assertRaises(LineageError):decode_verified(replace(r,raw='{}'))
    def test_window_expansion(self):
        rows,args=material();rows[2:2]=[msg('part'+str(i),'assistant','',None) for i in range(45)];c=Client(rows);verify_readback(c,**args);self.assertEqual([x[1] for x in c.calls],[10,40,80])
    def test_invalid_lineage(self):
        for fault in ('wrong-parent-text','wrong-user','wrong-prompt','wrong-final','unfinished','more-user','trailing-empty','duplicate','missing-baseline','missing-final','wrong-final-role','empty-final'):
            with self.subTest(fault=fault):
                rows,args=material()
                if fault=='wrong-parent-text':rows[0].text='changed'
                elif fault=='wrong-user':rows[1].message_id='other'
                elif fault=='wrong-prompt':rows[1].text='other'
                elif fault=='wrong-final':rows[-1].text='{}'
                elif fault=='unfinished':rows[-1].finish_reason=None
                elif fault=='more-user':rows.insert(2,msg('u2','user','extra'))
                elif fault=='trailing-empty':rows.append(msg('new','assistant','',None))
                elif fault=='duplicate':rows.insert(2,msg('u','assistant',''))
                elif fault=='missing-baseline':rows=rows[1:]
                elif fault=='missing-final':rows=rows[:-1]
                elif fault=='wrong-final-role':rows[-1].role='user'
                elif fault=='empty-final':rows[-1].text='';args['response_sha256']=sha('')
                with self.assertRaisesRegex(LineageError,'DO NOT RETRY SEND'):verify_readback(Client(rows),**args)
    def test_bound_ids(self):
        rows,args=material();args['user_message_id']='p';c=Client(rows)
        with self.assertRaises(LineageError):verify_readback(c,**args)
        self.assertEqual(c.calls,[])
    def test_format_failure_not_transport_failure(self):
        rows,args=material();rows[-1].text='not JSON';args['response_sha256']=sha(rows[-1].text);r=verify_readback(Client(rows),**args)
        with self.assertRaises(ResponseError):decode_verified(r)
        self.assertEqual(r.raw,'not JSON')

def journal(args):
    return [dict(event='baseline',conversation_id=args['conversation_id'],baseline_assistant_id=args['parent_message_id'],prompt_sha256=args['prompt_sha256'],dispatch_identity_required=True,dispatch_ack_required=True),dict(event='dispatch_identity',dispatch_ack_protocol=1,conversation_id=args['conversation_id'],parent_message_id=args['parent_message_id'],request_message_id=args['user_message_id']),dict(event='summary',result='VERIFIED',assistant_id=args['assistant_message_id'],verification=dict(state='verified',finish_reason='stop',user_id=args['user_message_id'],assistant_id=args['assistant_message_id'],response_digest=args['response_sha256']))]

class AckTests(unittest.TestCase):
    def test_ack_then_readback(self):
        rows,args=material(); expected={k:args[k] for k in ('conversation_id','parent_message_id','prompt_sha256')}; out=verify_supervisor_ack(journal(args),**expected);r=verify_readback(Client(rows),**expected,**out,parent_sha256=args['parent_sha256']);self.assertEqual(decode_verified(r)['action'],'reply')
    def test_bad_ack(self):
        _,args=material();expected={k:args[k] for k in ('conversation_id','parent_message_id','prompt_sha256')}
        for fault in ('missing','duplicated','legacy','other-chat','wrong-parent','wrong-user','wrong-final','nonstop','wrong-prompt','wrong-result'):
            with self.subTest(fault=fault):
                events=journal(args)
                if fault=='missing':events.pop(1)
                elif fault=='duplicated':events.append(events[1])
                elif fault=='legacy':events[1]['dispatch_ack_protocol']=0
                elif fault=='other-chat':events[1]['conversation_id']='other'
                elif fault=='wrong-parent':events[1]['parent_message_id']='other'
                elif fault=='wrong-user':events[2]['verification']['user_id']='other'
                elif fault=='wrong-final':events[2]['assistant_id']='other'
                elif fault=='nonstop':events[2]['verification']['finish_reason']=None
                elif fault=='wrong-prompt':events[0]['prompt_sha256']='bad'
                elif fault=='wrong-result':events[2]['result']='UNKNOWN'
                with self.assertRaises(LineageError):verify_supervisor_ack(events,**expected)

if __name__=='__main__':unittest.main()
