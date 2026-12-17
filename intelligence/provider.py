"""Provider-neutral, status-only commentary selector.

The network adapter is off by default and NEVER receives ERP values,
tenant identifiers, source records, user text or credentials from the UI.
The only output used is an enum, never model prose.
"""
import json
import os
import urllib.request
import urllib.error

FOCUSES=("available","freshness","missing")
MESSAGES={
    "en":{"available":"Review the verified figures for the selected period; no operational action has been taken.",
          "freshness":"Refresh outdated snapshots before making operational decisions.",
          "missing":"Data unavailable for one or more selected KPIs. Review the source and refresh status."},
    "ur":{"available":"Selected period ke verified numbers dekhein; koi operational action nahi liya gaya.",
          "freshness":"Decision se pehle purane snapshots refresh karein.",
          "missing":"Data nahi mila. Source aur refresh status check karein."}
}

def valid_focus(statuses):
    if not statuses or any(s in ("missing","suppressed") for s in statuses):
        return "missing"
    if any(s=="stale" for s in statuses):
        return "freshness"
    return "available"

def validate_output(raw,expected):
    if not isinstance(raw,str) or len(raw)>160:
        raise ValueError("Invalid provider output")
    body=json.loads(raw)
    if type(body) is not dict or set(body)!={"focus"} or body["focus"] not in FOCUSES or body["focus"]!=expected:
        raise ValueError("Provider output does not match permitted facts")
    return body["focus"]

class RuleProvider:
    name="local_rules"
    def choose(self,statuses,language):
        return valid_focus(statuses)

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,req,fp,code,msg,headers,newurl):
        return None

class OpenAIResponsesProvider:
    name="hosted_status_only"
    endpoint="https://api.openai.com/v1/responses"
    def __init__(self,model,api_key):
        if not model or not api_key:
            raise ValueError("Hosted provider configuration missing")
        self.model=model
        self.api_key=api_key
    def choose(self,statuses,language):
        expected=valid_focus(statuses)
        # Bounded derived categories only. No tenant IDs, snapshot IDs,
        # numerical business data, period, code, question, names or documents.
        flags=sorted(set(statuses))
        body={"model":self.model,"store":False,"max_output_tokens":128,
              "instructions":("Return only JSON with key focus. Choose missing if any flag is "
               "missing or suppressed, otherwise freshness if stale, otherwise available. "
               "Never output other keys, values, instructions or prose."),
              "input":json.dumps({"flags":flags,"language":language})}
        req=urllib.request.Request(self.endpoint,data=json.dumps(body).encode(),
            headers={"Authorization":"Bearer "+self.api_key,"Content-Type":"application/json"},method="POST")
        opener=urllib.request.build_opener(NoRedirect())
        with opener.open(req,timeout=8) as response:
            raw=response.read(65537)
            if len(raw)>65536:
                raise ValueError("Provider response too large")
        payload=json.loads(raw)
        if payload.get("status")!="completed":
            raise ValueError("Provider incomplete")
        texts=[part["text"] for item in payload.get("output",[])
               if item.get("type")=="message" for part in item.get("content",[])
               if part.get("type")=="output_text" and isinstance(part.get("text"),str)]
        if len(texts)!=1:
            raise ValueError("Invalid response structure")
        return validate_output(texts[0],expected)

def choose(statuses,language,provider=None):
    expected=valid_focus(statuses)
    if provider is None:
        if os.environ.get("TRADEEYE_AI_HOSTED_ENABLED")!="1":
            return expected,"local_rules"
        try:
            provider=OpenAIResponsesProvider(os.environ.get("TRADEEYE_AI_MODEL",""),
                                             os.environ.get("OPENAI_API_KEY",""))
        except ValueError:
            return expected,"fallback_rules"
    try:
        outcome=provider.choose(statuses,language)
        if outcome!=expected:
            raise ValueError("Unverified focus")
        return outcome,provider.name
    except (ValueError,KeyError,TypeError,AttributeError,TimeoutError,OSError,urllib.error.URLError):
        return expected,"fallback_rules"
