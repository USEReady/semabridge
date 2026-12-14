"""PR #48 review, group 7 (Ask AI): A3 the longest phrase wins across models (no
wrong "which model?" for "Sales" inside "Sales Amount"), A4 the model name travels
in the signed conversation token (no lookup on every poll). A1/A2 are page fixes
(Retry keeps the confirmation; /ask?q= waits for the page settings)."""

from __future__ import annotations

from semabridge.ai.analyst.base import Completed, NeedsChoice, Pending
from semabridge.ai.routing.matcher import model_mismatch
from semabridge.ai.scope import ConversationScope

from test_ask_ai_core import ASYNC, H, FakeBackend, _cand, _service  # noqa: E402  (same directory)


# --- A3 ----------------------------------------------------------------------------------------------

def test_chosen_models_longer_measure_hides_the_shorter_one_of_another_model():
    ai = _cand("AI", strong=["Sales Amount"])
    store = _cand("SALES", strong=["Sales"])
    assert model_mismatch("Show Sales Amount by month", [ai, store], "AI") is None


def test_other_models_longer_measure_still_prompts():
    ai = _cand("AI", strong=["Sales"])
    store = _cand("SALES", strong=["Sales Amount"])
    out = model_mismatch("Show Sales Amount by month", [ai, store], "AI")
    assert isinstance(out, NeedsChoice) and "'sales amount' in SALES" in out.message
    assert out.options[0].model_key == "SALES"


def test_shared_names_and_own_fields_are_no_reason_to_ask():
    a = _cand("A", strong=["Revenue"], weak=["Region"])
    b = _cand("B", strong=["Revenue", "Region"])
    assert model_mismatch("Revenue by Region", [a, b], "A") is None


def test_measures_of_both_models_say_they_are_separate():
    a = _cand("A", strong=["Revenue"])
    b = _cand("B", strong=["Headcount"])
    out = model_mismatch("Revenue per Headcount", [a, b], "A")
    assert isinstance(out, NeedsChoice) and "separate models" in out.message
    assert [o.model_key for o in out.options] == ["A", "B"]


def test_each_word_counts_once():
    a = _cand("A", strong=["net sales amount"])
    b = _cand("B", strong=["sales", "amount"])
    assert model_mismatch("what is net sales amount", [a, b], "A") is None
    out = model_mismatch("net sales amount and sales", [a, b], "A")
    assert isinstance(out, NeedsChoice) and "'sales' in B" in out.message


# --- A4 ----------------------------------------------------------------------------------------------

def test_token_carries_the_model_name_and_old_tokens_still_work():
    from semabridge.ai.analyst.base import ConversationHandle

    sc = ConversationScope(secret=lambda: "k")
    h = ConversationHandle(backend="fake", ids={"conversation_id": "c"})
    tok = sc.issue(user_id="u", project_id="p", model_key="m", handle=h, binding={}, model_name="Store Sales")
    assert sc.verify(tok, user_id="u", project_id="p").model_name == "Store Sales"
    old = sc.issue(user_id="u", project_id="p", model_key="m", handle=h, binding={})
    assert sc.verify(old, user_id="u", project_id="p").model_name == ""


def test_polls_do_not_look_the_model_name_up_again(monkeypatch):
    from semabridge.ai import service as service_mod

    be = FakeBackend(ASYNC, {"space_id": "s1"}, [Pending(H, "ASKING_AI"), Pending(H, "ASKING_AI"),
                                                  Completed(H, text="42")])
    svc, _ = _service(be)
    r1 = svc.ask(user_id="u1", project_id="p", target_type="fakeplat", question="revenue?")
    calls = []
    monkeypatch.setattr(service_mod.AskAiService, "_model_name",
                        staticmethod(lambda *a: calls.append(a) or "looked up"))
    r2 = svc.poll(user_id="u1", project_id="p", target_type="fakeplat", token=r1.token)
    r3 = svc.poll(user_id="u1", project_id="p", target_type="fakeplat", token=r2.token)
    assert calls == [] and r3.target.display_name == r1.target.display_name
