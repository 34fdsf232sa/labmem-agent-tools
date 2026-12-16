"""Measure cache usage reported by consecutive Magpie/AGX conversations."""
import concurrent.futures
import json
import secrets
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
KEY = (Path.home()/'.config/magpie/self-secret').read_text().strip()
PREFIX = '\n'.join(f'Project reference rule {i:03}: Keep stable configuration, verify actual tool results, and report observed outcomes precisely.' for i in range(150))


def conversation(model):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    marker = 'CACHE_PROBE_' + secrets.token_hex(6)
    messages = []
    results = []
    for turn in range(3):
        text = f'Remember this test marker: {marker}. Reply with the marker only.' if turn == 0 else 'What was the test marker from the first turn? Reply with the marker only.'
        messages.append({'role':'user','content':text})
        body = {'model':'agx/gemini-4-'+model,'max_tokens':64,'stream':False,
                'system':[{'type':'text','text':PREFIX,'cache_control':{'type':'ephemeral'}}],
                'messages':messages}
        request = urllib.request.Request('http://127.0.0.1:3425/v1/messages',
            data=json.dumps(body).encode(),headers={'Authorization':'Bearer '+KEY,
            'Content-Type':'application/json','anthropic-version':'2023-06-01'})
        started = time.monotonic()
        with opener.open(request,timeout=150) as response:
            data = json.load(response)
        answer = ''.join(block.get('text','') for block in data['content'] if block['type']=='text')
        usage = data.get('usage',{})
        row = {'model':model,'turn':turn+1,'context_correct':marker in answer,
               'seconds':round(time.monotonic()-started,2),'usage':usage,
               'cache_read_tokens':usage.get('cache_read_input_tokens',usage.get('prompt_tokens_details',{}).get('cached_tokens')),
               'cache_write_tokens':usage.get('cache_creation_input_tokens'),
               'cache_counters_reported':any(k in usage for k in ('cache_read_input_tokens','cache_creation_input_tokens','prompt_tokens_details'))}
        results.append(row)
        print(json.dumps(row,ensure_ascii=False),flush=True)
        messages.append({'role':'assistant','content':data['content']})
    return results


if __name__ == '__main__':
    results = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
        futures = {pool.submit(conversation,m):m for m in ['hydrogen','carbon','neon']}
        for future in concurrent.futures.as_completed(futures):
            try:
                results.extend(future.result())
            except Exception as error:
                row = {'model':futures[future],'error':str(error)}
                results.append(row)
                print(json.dumps(row),flush=True)
    (ROOT/'conversation-cache-verification.local.json').write_text(json.dumps(results,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
