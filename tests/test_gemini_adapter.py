"""Checks the Gemini adapter builds valid SDK objects and parses responses, with a fake client (no network)."""
import os
import sys
 
import pytest  # type: ignore[reportMissingImports]
 
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
types = pytest.importorskip("google.genai.types")
 
from tracker.agent import TOOLS, Answer  # noqa: E402
from tracker.llm import GeminiLLM, QuotaExceeded  # noqa: E402
 
 
class FakeModels:
    def __init__(self, responses):
        self.responses, self.seen = list(responses), []
 
    def generate_content(self, model, contents, config):
        self.seen.append((model, contents, config))
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r
 
 
def make(tmp_path, responses):
    llm = GeminiLLM.__new__(GeminiLLM)
    llm.types, llm.model, llm.cache_dir, llm.calls, llm.hits = types, "gemini-test", str(tmp_path), 0, 0
 
    class C:
        models = FakeModels(responses)
    llm.client = C
    return llm
 
 
def fc_response(name, args):
    return types.GenerateContentResponse(candidates=[types.Candidate(content=types.Content(
        role="model", parts=[types.Part(function_call=types.FunctionCall(name=name, args=args))]))])
 
 
def text_response(text):
    return types.GenerateContentResponse(candidates=[types.Candidate(content=types.Content(
        role="model", parts=[types.Part(text=text)]))])
 
 
def test_tool_call_roundtrip_and_cache(tmp_path, monkeypatch):
    monkeypatch.setattr("tracker.llm.PAUSE", 0)
    llm = make(tmp_path, [fc_response("search_rules", {"query": "buffer", "as_of": "2026-03-31"})])
    msgs = [{"role": "user", "text": "q"}]
    out = llm.chat("sys", msgs, TOOLS)
    assert out["tool_calls"] == [{"name": "search_rules", "args": {"query": "buffer", "as_of": "2026-03-31"}}]
    cfg = llm.client.models.seen[0][2]
    assert {d.name for d in cfg.tools[0].function_declarations} == {t["name"] for t in TOOLS}
    assert llm.chat("sys", msgs, TOOLS) == out and llm.hits == 1          # second time from disk, no call
    assert len(llm.client.models.seen) == 1
    # next turn: model content + tool results are rebuilt into SDK objects
    msgs += [{"role": "model", "tool_calls": out["tool_calls"], "raw": out["raw"]},
             {"role": "tool", "results": [{"name": "search_rules", "result": {"results": []}}]}]
    llm.client.models.responses.append(text_response("done"))
    assert llm.chat("sys", msgs, TOOLS) == {"text": "done"}
    contents = llm.client.models.seen[-1][1]
    assert contents[1].parts[0].function_call.name == "search_rules"
    assert contents[2].parts[0].function_response.name == "search_rules"
 
 
def test_structured_parses_json(tmp_path, monkeypatch):
    monkeypatch.setattr("tracker.llm.PAUSE", 0)
    llm = make(tmp_path, [text_response('{"answer": "x", "citations": [], "changes": [], "abstained": true}')])
    a = llm.structured("p", Answer)
    assert isinstance(a, Answer) and a.abstained
    assert llm.client.models.seen[0][2].response_schema is Answer
 
 
def test_daily_quota_raises(tmp_path, monkeypatch):
    monkeypatch.setattr("tracker.llm.PAUSE", 0)
    llm = make(tmp_path, [RuntimeError("429 RESOURCE_EXHAUSTED. Quota exceeded for GenerateRequestsPerDay")])
    with pytest.raises(QuotaExceeded):
        llm.structured("p", Answer)
 
 
def test_network_timeout_is_retried(monkeypatch):
    import tracker.llm as L
 
    class ReadTimeout(Exception):
        pass
 
    calls = []
 
    class Models:
        def generate_content(self, **kw):
            calls.append(1)
            if len(calls) < 3:
                raise ReadTimeout("[WinError 10060] A connection attempt failed")
            return "ok"
 
    g = L.GeminiLLM.__new__(L.GeminiLLM)
    g.client = type("C", (), {"models": Models()})()
    g.model, g.calls = "m", 0
    monkeypatch.setattr(L.time, "sleep", lambda s: None)
    assert g._call("x", None) == "ok" and len(calls) == 3
 