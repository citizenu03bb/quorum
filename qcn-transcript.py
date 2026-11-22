#!/usr/bin/env python3
# qcn-transcript.py <session.jsonl> — print a readable transcript of a pi coms-net node session.
import json, sys
def txt(content):
    if isinstance(content, str): return content
    if isinstance(content, list):
        out=[]
        for p in content:
            if isinstance(p, dict):
                out.append(p.get("text") or p.get("content") or ("[tool:%s]"%p.get("name") if p.get("type")=="tool_call" else ""))
            else: out.append(str(p))
        return "".join(out)
    return str(content)
p=sys.argv[1]; model=name=""
with open(p) as f:
    for line in f:
        try: o=json.loads(line)
        except: continue
        t=o.get("type")
        if t=="session": model=o.get("model",{}).get("id","") if isinstance(o.get("model"),dict) else o.get("model","")
        if t=="model_change": model=o.get("model",{}).get("id", model) if isinstance(o.get("model"),dict) else o.get("model",model)
        if t in ("message","custom"):
            m=o.get("message",o)
            role=m.get("role") or o.get("customType") or t
            body=txt(m.get("content","")).strip()
            if body:
                print(f"\n──[{role}]"+(f" ({o.get('customType')})" if t=='custom' else "")+"──")
                print(body[:4000])
print(f"\n=== model={model} lines done ===", file=sys.stderr)
