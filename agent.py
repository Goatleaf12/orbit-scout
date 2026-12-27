"""Orbit Scout - a BSC wallet-safety agent traced with Sentry Agent Tracing.

Model: free OpenAI-compatible endpoint (Pollinations, anonymous tier).
Tools: real read-only BSC JSON-RPC calls (balance, nonce, contract check).
Modes: --mode buggy (v1: no tool cache, full history resent) vs
       --mode fixed (v2: tool cache + trimmed history) so traces can be compared.
Set SENTRY_DSN to send traces to Sentry; without it, spans are captured
locally to spans.json via a capture transport (same SDK code path).
"""
import argparse, json, os, sys, time
import requests
import sentry_sdk
from sentry_sdk.transport import Transport

MODEL_URL = "https://text.pollinations.ai/openai"
MODEL = "openai-fast"
RPCS = ["https://bsc-dataseed.binance.org", "https://bsc-rpc.publicnode.com",
        "https://bsc-mainnet.public.blastapi.io"]
AGENT_NAME = "Orbit Scout"

TOOLS = [
 {"type":"function","function":{"name":"get_bnb_balance","description":"Get BNB balance (in BNB) of a BSC address","parameters":{"type":"object","properties":{"address":{"type":"string"}},"required":["address"]}}},
 {"type":"function","function":{"name":"get_tx_count","description":"Get transaction count (nonce) of a BSC address","parameters":{"type":"object","properties":{"address":{"type":"string"}},"required":["address"]}}},
 {"type":"function","function":{"name":"is_contract","description":"Check whether a BSC address is a smart contract","parameters":{"type":"object","properties":{"address":{"type":"string"}},"required":["address"]}}},
]

def rpc(method, params):
    last = None
    for url in RPCS:
        try:
            r = requests.post(url, json={"jsonrpc":"2.0","id":1,"method":method,"params":params},
                              headers={"User-Agent":"Mozilla/5.0"}, timeout=15)
            j = r.json()
            if "result" in j: return j["result"]
            last = j
        except Exception as e:
            last = e
    raise RuntimeError(f"RPC failed: {last}")

def run_tool(name, args):
    addr = args["address"]
    if name == "get_bnb_balance":
        wei = int(rpc("eth_getBalance",[addr,"latest"]),16)
        return {"address":addr,"bnb":wei/1e18}
    if name == "get_tx_count":
        return {"address":addr,"tx_count":int(rpc("eth_getTransactionCount",[addr,"latest"]),16)}
    if name == "is_contract":
        code = rpc("eth_getCode",[addr,"latest"])
        return {"address":addr,"is_contract":code not in ("0x","0x0"),"code_bytes":(len(code)-2)//2}
    raise ValueError(f"unknown tool {name}")

class CaptureTransport(Transport):
    """Local capture so the exact SDK envelopes can be inspected without a DSN."""
    def __init__(self): self.envelopes=[]
    def capture_envelope(self, envelope):
        items=[]
        for item in envelope.items:
            try: items.append({"type":item.type,"payload":item.payload.json})
            except Exception: items.append({"type":item.type})
        self.envelopes.append(items)

def main():
    ap=argparse.ArgumentParser()
    ap.add_argument("--mode",choices=["buggy","fixed"],default="fixed")
    ap.add_argument("--address",default="0x0988d5B7042A65c7ef4e3631700fB0F108D85fc6")
    ap.add_argument("--out",default="run.json")
    ap.add_argument("--repeat",type=int,default=1)
    a=ap.parse_args()

    dsn=os.environ.get("SENTRY_DSN","")
    transport=None if dsn else CaptureTransport()
    sentry_sdk.init(dsn=dsn or "https://public@example.invalid/1",
                    traces_sample_rate=1.0, environment=a.mode,
                    release="orbit-scout@1.0.0", transport=transport,
                    data_collection={"gen_ai":{"inputs":True,"outputs":True}})
    try:
        sentry_sdk.ai.set_conversation_id(f"orbit-{a.mode}-{int(time.time())}")
    except Exception:
        pass
    sentry_sdk.set_tag("scout.mode", a.mode)

    system=("You are Orbit Scout, a BSC wallet safety agent. Use tools to check "
            "balance, tx count, and contract status, then give a short risk verdict. "
            "Never ask for keys. Be concise.")
    messages=[{"role":"system","content":system},
              {"role":"user","content":f"Audit this BSC wallet and give a verdict: {a.address}"}]
    cache={}; log={"mode":a.mode,"address":a.address,"steps":[],"tool_calls":0,
                   "input_tokens":0,"output_tokens":0}
    t0=time.time()
    with sentry_sdk.start_span(name=f"invoke_agent {AGENT_NAME}", attributes={"sentry.op":"gen_ai.invoke_agent"}) as agent_span:
        agent_span.set_attributes({"gen_ai.agent.name":AGENT_NAME,
                                   "gen_ai.request.model":MODEL,"scout.mode":a.mode})
        for step in range(6*a.repeat):
            payload_messages = messages if a.mode=="buggy" else messages[-6:]
            with sentry_sdk.start_span(name=f"chat {MODEL}", attributes={"sentry.op":"gen_ai.chat"}) as span:
                span.set_attributes({"gen_ai.request.model":MODEL,
                    "gen_ai.input.messages":json.dumps(payload_messages)[:4000]})
                for attempt in range(5):
                    r=requests.post(MODEL_URL,json={"model":MODEL,"messages":payload_messages,
                                                    "tools":TOOLS},timeout=90)
                    if r.status_code not in (402,429): break
                    time.sleep(20*(attempt+1))
                r.raise_for_status(); data=r.json()
                usage=data.get("usage",{})
                span.set_attributes({
                    "gen_ai.response.model":data.get("model",MODEL),
                    "gen_ai.usage.input_tokens":usage.get("prompt_tokens",0),
                    "gen_ai.usage.output_tokens":usage.get("completion_tokens",0)})
            log["input_tokens"]+=usage.get("prompt_tokens",0)
            log["output_tokens"]+=usage.get("completion_tokens",0)
            msg=data["choices"][0]["message"]
            messages.append(msg)
            calls=msg.get("tool_calls") or []
            log["steps"].append({"step":step,"tool_calls":[c["function"]["name"] for c in calls],
                                 "usage":usage,"content":(msg.get("content") or "")[:500]})
            if not calls:
                log["verdict"]=msg.get("content")
                log["audits_done"]=log.get("audits_done",0)+1
                if log["audits_done"]>=a.repeat: break
                messages.append({"role":"user","content":f"Re-audit the same wallet {a.address} and confirm the verdict."})
                continue
            for c in calls:
                name=c["function"]["name"]; args=json.loads(c["function"]["arguments"] or "{}")
                key=name+json.dumps(args,sort_keys=True)
                with sentry_sdk.start_span(name=f"execute_tool {name}", attributes={"sentry.op":"gen_ai.execute_tool"}) as tspan:
                    tspan.set_attributes({"gen_ai.tool.name":name,
                        "gen_ai.tool.call.arguments":json.dumps(args)})
                    if a.mode=="fixed" and key in cache:
                        result=cache[key]; tspan.set_attribute("scout.cache_hit",True)
                    else:
                        result=run_tool(name,args); cache[key]=result
                        log["tool_calls"]+=1
                    tspan.set_attribute("gen_ai.tool.call.result",json.dumps(result))
                messages.append({"role":"tool","tool_call_id":c["id"],
                                 "content":json.dumps(result)})
        agent_span.set_attributes({"gen_ai.usage.input_tokens":log["input_tokens"],
                                   "gen_ai.usage.output_tokens":log["output_tokens"]})
    log["wall_seconds"]=round(time.time()-t0,2)
    sentry_sdk.flush(timeout=5)
    if transport:
        log["captured_envelopes"]=transport.envelopes
    json.dump(log,open(a.out,"w"),indent=1)
    print(json.dumps({k:log[k] for k in ("mode","tool_calls","input_tokens",
          "output_tokens","wall_seconds")},indent=1))
    print("VERDICT:",(log.get("verdict") or "")[:600])

if __name__=="__main__":
    main()
