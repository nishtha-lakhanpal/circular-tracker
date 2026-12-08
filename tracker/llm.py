"""
One small interface over Gemini, so the agent and labeller don't care which LLM runs:
 
    llm.chat(system, messages, tools)  -> {"tool_calls": [{"name", "args"}]}  or  {"text": "..."}
    llm.structured(prompt, Schema)     -> Schema instance (Pydantic), via Gemini's JSON response schema
 
GeminiLLM  : real calls, pinned model (no silent fallback), every response cached on disk, so re-running
             after a code change or a quota stop costs zero calls for work already done.
RuleLLM    : no API, deterministic (see agent.RuleLLM). Used by tests, CI, --offline and as the quota fallback.
 
Key: GEMINI_API_KEY in the environment or in a .env file in the project root.
"""
 
import hashlib
import json
import os
import time
 
DEFAULT_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.1-flash-lite")
CACHE_DIR = os.environ.get("LLM_CACHE", os.path.join("data", "llm_cache"))
PAUSE = float(os.environ.get("LLM_PAUSE", "4"))   # seconds between real calls (free-tier rate limit)
 
 
class QuotaExceeded(RuntimeError):
    """Daily / per-minute quota used up. Callers fall back to rule-based mode or stop and --resume later."""
 
 
def _load_key():
    key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
    if key:
        return key
    if os.path.exists(".env"):
        raw = open(".env", "rb").read()
        text = raw.decode("utf-16") if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else raw.decode("utf-8-sig")
        lines = [ln.strip() for ln in text.splitlines() if ln.strip() and not ln.strip().startswith("#")]
        for line in lines:
            k, _, v = line.partition("=")
            if k.strip() in ("GEMINI_API_KEY", "GOOGLE_API_KEY") and v.strip():
                return v.strip().strip('"').strip("'")
        if len(lines) == 1 and "=" not in lines[0]:      # a .env holding just the key
            return lines[0].strip('"').strip("'")
    return None
 
 
class GeminiLLM:
    def __init__(self, model=DEFAULT_MODEL, cache_dir=CACHE_DIR):
        from google import genai
        from google.genai import types
        key = _load_key()
        if not key:
            raise RuntimeError("No GEMINI_API_KEY. Put GEMINI_API_KEY=... in a .env file, or use --offline.")
        self.client, self.types, self.model = genai.Client(api_key=key), types, model
        self.cache_dir = cache_dir
        os.makedirs(cache_dir, exist_ok=True)
        self.calls = self.hits = 0
 
    # ---------- cache ----------
    def _key(self, *parts):
        blob = json.dumps([self.model, *parts], sort_keys=True, default=str, ensure_ascii=False)
        return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:32]
 
    def _get(self, k):
        p = os.path.join(self.cache_dir, k + ".json")
        if os.path.exists(p):
            self.hits += 1
            return json.load(open(p, encoding="utf-8"))
        return None
 
    def _put(self, k, v):
        with open(os.path.join(self.cache_dir, k + ".json"), "w", encoding="utf-8") as f:
            json.dump(v, f, ensure_ascii=False)
 
    def _call(self, contents, config):
        for attempt in range(4):
            try:
                self.calls += 1
                r = self.client.models.generate_content(model=self.model, contents=contents, config=config)
                time.sleep(PAUSE)
                return r
            except Exception as e:  # the SDK raises different classes across versions; match on the message
                msg = str(e)
                daily = "per day" in msg.lower() or "PerDay" in msg
                if any(c in msg for c in ("429", "RESOURCE_EXHAUSTED")):
                    if daily or attempt == 3:
                        raise QuotaExceeded(msg[:300]) from e
                    time.sleep(20 * (attempt + 1))
                elif attempt < 3 and (any(c in msg for c in ("500", "503", "504", "UNAVAILABLE", "DEADLINE",
                                                             "10060", "timed out", "Connection"))
                                      or any(c in type(e).__name__ for c in ("Timeout", "Connect", "RemoteProtocol"))):
                    time.sleep(10 * (attempt + 1))   # server busy or network blip: wait 10, 20, 30 s
                else:
                    raise
 
    # ---------- tool calling ----------
    def chat(self, system, messages, tools):
        """messages: [{"role": "user", "text"}, {"role": "model", "tool_calls": [...]},
                      {"role": "tool", "results": [{"name", "result"}]}, ...]
        tools: [{"name", "description", "parameters": JSON schema}]"""
        k = self._key("chat", system, messages, tools)
        hit = self._get(k)
        if hit is not None:
            return hit
        t = self.types
        contents = []
        for m in messages:
            if m["role"] == "user":
                contents.append(t.Content(role="user", parts=[t.Part(text=m["text"])]))
            elif m["role"] == "model":
                if m.get("raw"):           # keep Gemini's own content (carries thought signatures)
                    contents.append(t.Content.model_validate(m["raw"]))
                else:
                    contents.append(t.Content(role="model", parts=[
                        t.Part(function_call=t.FunctionCall(name=c["name"], args=c["args"])) for c in m["tool_calls"]]))
            elif m["role"] == "tool":
                contents.append(t.Content(role="user", parts=[
                    t.Part.from_function_response(name=r["name"], response={"result": r["result"]})
                    for r in m["results"]]))
        decls = [t.FunctionDeclaration(name=x["name"], description=x["description"],
                                       parameters_json_schema=x["parameters"]) for x in tools]
        cfg = t.GenerateContentConfig(
            system_instruction=system, temperature=0,
            tools=[t.Tool(function_declarations=decls)],
            automatic_function_calling=t.AutomaticFunctionCallingConfig(disable=True))
        r = self._call(contents, cfg)
        if r.function_calls:
            out = {"tool_calls": [{"name": c.name, "args": dict(c.args or {})} for c in r.function_calls],
                   "raw": r.candidates[0].content.model_dump(mode="json", exclude_none=True)}
        else:
            out = {"text": r.text or ""}
        self._put(k, out)
        return out
 
    # ---------- structured output ----------
    def structured(self, prompt, schema, system=None):
        k = self._key("structured", system, prompt, schema.__name__, schema.model_json_schema())
        hit = self._get(k)
        if hit is not None:
            return schema.model_validate(hit)
        cfg = self.types.GenerateContentConfig(system_instruction=system, temperature=0,
                                               response_mime_type="application/json", response_schema=schema)
        r = self._call(prompt, cfg)
        obj = r.parsed if isinstance(r.parsed, schema) else schema.model_validate_json(r.text)
        self._put(k, obj.model_dump(mode="json"))
        return obj
 
 
def get_llm(offline=False, model=DEFAULT_MODEL):
    if offline:
        from .agent import RuleLLM
        return RuleLLM()
    return GeminiLLM(model=model)
 