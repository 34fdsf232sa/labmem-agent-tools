"""Exercise real local read/write/shell round trips through Magpie and AGX."""
import json
import secrets
import subprocess
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / 'tool-verification'
FIXTURE.mkdir(exist_ok=True)
TOKEN = secrets.token_hex(12)
(FIXTURE / 'input.txt').write_text(TOKEN, encoding='utf-8')
KEY = (Path.home()/'.config/magpie/self-secret').read_text().strip()
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

TOOLS = [
    {'type':'function','function':{'name':'read_file','description':'Read a real local file on the Windows host.',
     'parameters':{'type':'object','properties':{'path':{'type':'string'}},'required':['path']}}},
    {'type':'function','function':{'name':'write_file','description':'Write text to a real local file on the Windows host.',
     'parameters':{'type':'object','properties':{'path':{'type':'string'},'content':{'type':'string'}},'required':['path','content']}}},
    {'type':'function','function':{'name':'execute','description':'Execute PowerShell on the real local Windows host.',
     'parameters':{'type':'object','properties':{'command':{'type':'string'}},'required':['command']}}},
]


def dispatch(name, args):
    if name in ('read_file','write_file'):
        path = Path(args['path']).resolve()
        assert path.parent == FIXTURE.resolve(), 'Test is restricted to its fixture folder'
        if name == 'read_file':
            return path.read_text(encoding='utf-8')
        path.write_text(args['content'], encoding='utf-8')
        return 'File written successfully'
    if name == 'execute':
        command = args['command']
        assert command.strip().lower().startswith('get-content '), 'Test only permits Get-Content'
        assert str(FIXTURE).lower() in command.lower(), 'Test only permits the fixture folder'
        result = subprocess.run(['powershell.exe','-NoProfile','-Command',command],
                                capture_output=True,text=True,encoding='utf-8',timeout=15)
        return json.dumps({'exit_code':result.returncode,'stdout':result.stdout,'stderr':result.stderr})
    raise ValueError(name)


def verify(model, anthropic=False):
    output = FIXTURE / (model + '-output.txt')
    messages = [
        {'role':'system','content':'You are a coding agent. Use the supplied real local tools. Execute the task, do not explain how. Tool results are authoritative.'},
        {'role':'user','content':f'Read the local file {FIXTURE / "input.txt"} using read_file. Write its exact content to {output} using write_file. Then execute PowerShell Get-Content -LiteralPath \'{output}\' to verify. Finally reply with the exact content returned by execute. You must actually use all three tools.'},
    ]
    history = []
    started = time.monotonic()
    for turn in range(8):
        body = {'model':'agx/gemini-4-'+model,'messages':messages,'tools':TOOLS,'stream':False,'max_tokens':1024}
        route = '/v1/chat/completions'
        if anthropic:
            route = '/v1/messages'
            converted = []
            for msg in messages[1:]:
                if msg['role'] == 'tool':
                    converted.append({'role':'user','content':[{'type':'tool_result','tool_use_id':msg['tool_call_id'],'content':msg['content']}]})
                elif msg.get('tool_calls'):
                    blocks = ([{'type':'text','text':msg['content']}] if msg.get('content') else [])
                    blocks += [{'type':'tool_use','id':c['id'],'name':c['function']['name'],'input':json.loads(c['function']['arguments'])} for c in msg['tool_calls']]
                    converted.append({'role':'assistant','content':blocks})
                else:
                    converted.append(msg)
            body.update(system=messages[0]['content'],messages=converted,
                        tools=[{'name':t['function']['name'],'description':t['function']['description'],'input_schema':t['function']['parameters']} for t in TOOLS])
        request = urllib.request.Request('http://127.0.0.1:3425'+route,
            data=json.dumps(body).encode(),headers={'Authorization':'Bearer '+KEY,'Content-Type':'application/json'})
        with OPENER.open(request,timeout=180) as response:
            data = json.load(response)
        if anthropic:
            message = {'role':'assistant','content':''.join(p.get('text','') for p in data['content'] if p['type']=='text')}
            tool_calls = [{'id':p['id'],'type':'function','function':{'name':p['name'],'arguments':json.dumps(p['input'])}} for p in data['content'] if p['type']=='tool_use']
            if tool_calls:
                message['tool_calls'] = tool_calls
        else:
            message = data['choices'][0]['message']
        messages.append(message)
        calls = message.get('tool_calls',[])
        print(json.dumps({'model':model,'turn':turn,'tools':[c['function']['name'] for c in calls],
                          'text':(message.get('content') or '')[:500]},ensure_ascii=False),flush=True)
        if not calls:
            passed = set(history) >= {'read_file','write_file','execute'} and output.exists() and output.read_text(encoding='utf-8') == TOKEN and TOKEN in (message.get('content') or '')
            return {'model':model,'protocol':'anthropic' if anthropic else 'openai','ok':passed,'tools':history,'seconds':round(time.monotonic()-started,1)}
        for call in calls:
            name = call['function']['name']
            result = dispatch(name,json.loads(call['function']['arguments']))
            history.append(name)
            messages.append({'role':'tool','tool_call_id':call['id'],'content':result})
    return {'model':model,'ok':False,'tools':history,'error':'turn limit'}


if __name__ == '__main__':
    import sys
    results = []
    anthropic = '--anthropic' in sys.argv
    for model in ([a for a in sys.argv[1:] if a != '--anthropic'] or ['hydrogen','carbon','neon']):
        try:
            result = verify(model, anthropic=anthropic)
        except Exception as error:
            result = {'model':model,'ok':False,'error':str(error)}
        results.append(result)
        print(json.dumps(result),flush=True)
    report = ROOT/('tool-verification-anthropic.local.json' if anthropic else 'tool-verification.local.json')
    report.write_text(json.dumps(results,indent=2)+'\n',encoding='utf-8')
    raise SystemExit(0 if all(r['ok'] for r in results) else 1)
