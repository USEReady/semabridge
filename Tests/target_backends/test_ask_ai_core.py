"""Ask AI core (platform-neutral): routing matcher, conversation tokens,
access checks and the service, plus contract tests every registered platform
must pass. No network, no database."""

from __future__ import annotations

from typing import Dict, List, Mapping

import pytest

from semabridge.ai.access import AskAiAccess, AskAiSettings
from semabridge.ai.analyst.base import (
    AnalystBackend,
    AnalystRequest,
    AskTarget,
    Capabilities,
    Completed,
    ConversationHandle,
    NeedsChoice,
    Pending,
    Refused,
)
from semabridge.ai.errors import (
    AccessDenied,
    AskAiNotEnabled,
    CapabilityNotSupported,
    FeatureNotSupported,
    ScopeMismatch,
    TargetNotReady,
)
from semabridge.ai.platforms.base import AiPlatform
from semabridge.ai.platforms.registry import PlatformRegistry
from semabridge.ai.routing.base import RoutingCandidate, RoutingTermSource
from semabridge.ai.routing.matcher import choose_target, norm_terms
from semabridge.ai.scope import ConversationScope
from semabridge.ai.service import AskAiService, response_to_dict


def _t(mk: str) -> AskTarget:
    return AskTarget(project_id="p", model_key=mk, display_name=mk or "Model")


def _cand(mk: str, strong=(), weak=()) -> RoutingCandidate:
    return RoutingCandidate(target=_t(mk), strong_terms=norm_terms(strong), weak_terms=norm_terms(weak))


# --- matcher ------------------------------------------------------------------------------------

def test_single_model_always_answers() -> None:
    assert choose_target("anything at all", [_cand("sales")]) == _t("sales")


def test_measure_beats_field_and_longer_term_wins() -> None:
    cands = [_cand("sales", strong=["Revenue"], weak=["Region"]), _cand("service", strong=["Case Count"],
                                                                         weak=["Revenue Region"])]
    assert choose_target("revenue by revenue region", cands) == _t("sales")       # strong beats weak
    cands2 = [_cand("a", strong=["Count"]), _cand("b", strong=["Case Count"])]
    assert choose_target("what is the case count", cands2) == _t("b")              # longer wins


def test_whole_words_and_underscores() -> None:
    cands = [_cand("a", strong=["case_count"]), _cand("b", strong=["cases"])]
    assert choose_target("Case Count please", cands) == _t("a")
    assert isinstance(choose_target("showcase counting", cands), NeedsChoice)      # no partial-word match


def test_tie_and_no_match_never_guess() -> None:
    cands = [_cand("a", strong=["Revenue"]), _cand("b", strong=["Revenue"])]
    tie = choose_target("revenue", cands)
    assert isinstance(tie, NeedsChoice) and [o.model_key for o in tie.options] == ["a", "b"]
    none = choose_target("hello", cands)
    assert isinstance(none, NeedsChoice) and len(none.options) == 2
    assert isinstance(choose_target("x", []), NeedsChoice)


# --- conversation tokens ------------------------------------------------------------------------

def _scope(now=[1000.0]) -> ConversationScope:
    return ConversationScope(secret=lambda: "s3cret", ttl_seconds=60, clock=lambda: now[0])


def _handle() -> ConversationHandle:
    return ConversationHandle(backend="fake", ids={"conversation_id": "c1", "message_id": "m1"})


def test_token_round_trip() -> None:
    sc = _scope()
    tok = sc.issue(user_id="u1", project_id="p", model_key="m", handle=_handle(), binding={"space_id": "s"})
    c = sc.verify(tok, user_id="u1", project_id="p")
    assert c.handle.get("conversation_id") == "c1" and c.model_key == "m" and c.binding == {"space_id": "s"}


@pytest.mark.parametrize("user,project", [("u2", "p"), ("u1", "other"), (None, "p")])
def test_token_refused_for_another_user_or_project(user, project) -> None:
    sc = _scope()
    tok = sc.issue(user_id="u1", project_id="p", model_key="", handle=_handle(), binding={})
    with pytest.raises(ScopeMismatch):
        sc.verify(tok, user_id=user, project_id=project)


def test_token_tampered_expired_or_other_secret() -> None:
    now = [1000.0]
    sc = _scope(now)
    tok = sc.issue(user_id="u1", project_id="p", model_key="", handle=_handle(), binding={})
    body, sig = tok.split(".")
    with pytest.raises(ScopeMismatch):
        sc.verify(body[:-2] + ("AA" if body[-2:] != "AA" else "BB") + "." + sig, user_id="u1", project_id="p")
    with pytest.raises(ScopeMismatch):
        sc.verify("garbage", user_id="u1", project_id="p")
    with pytest.raises(ScopeMismatch):
        ConversationScope(secret=lambda: "other", clock=lambda: now[0]).verify(tok, user_id="u1", project_id="p")
    now[0] += 61
    with pytest.raises(ScopeMismatch, match="expired"):
        sc.verify(tok, user_id="u1", project_id="p")


# --- access ------------------------------------------------------------------------------------

def _access(settings: AskAiSettings, *, supported=True, auth=True) -> AskAiAccess:
    return AskAiAccess(supports=lambda t: supported, settings_for=lambda pid: settings, auth_enabled=lambda: auth)


def test_access_three_separate_checks_in_order() -> None:
    on = AskAiSettings(enabled=True, users=frozenset({"u1"}))
    with pytest.raises(FeatureNotSupported):
        _access(on, supported=False).require(target="databricks", project_id="p", user_id="u1")
    with pytest.raises(AskAiNotEnabled):
        _access(AskAiSettings(enabled=False, users=frozenset({"u1"}))).require(target="x", project_id="p",
                                                                               user_id="u1")
    with pytest.raises(AccessDenied):
        _access(on).require(target="x", project_id="p", user_id="u2")
    assert _access(on).require(target="x", project_id="p", user_id="u1") is on


def test_empty_allowed_list_means_nobody_owner_included() -> None:
    s = AskAiSettings(enabled=True, users=frozenset())
    with pytest.raises(AccessDenied, match="empty"):
        _access(s).require(target="x", project_id="p", user_id="owner")
    with pytest.raises(AccessDenied):                      # auth off: still an explicit non-empty list
        _access(s, auth=False).require(target="x", project_id="p", user_id=None)
    _access(AskAiSettings(enabled=True, users=frozenset({"anyone"})), auth=False).require(
        target="x", project_id="p", user_id=None)


def test_default_settings_are_off() -> None:
    assert AskAiSettings().enabled is False and not AskAiSettings().users


# --- a fake platform ----------------------------------------------------------------------------

class FakeBackend(AnalystBackend):
    name = "fake"

    def __init__(self, caps: Capabilities, binding: Dict[str, str], script: List) -> None:
        self._caps, self._binding, self.script, self.calls = caps, binding, script, []

    @property
    def capabilities(self) -> Capabilities:
        return self._caps

    def binding(self, target: AskTarget) -> Mapping[str, str]:
        return dict(self._binding, model_key=target.model_key)

    def _next(self, kind, *args):
        self.calls.append((kind, *args))
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    def ask(self, req: AnalystRequest):
        return self._next("ask", req.question, req.target.model_key)

    def follow_up(self, req, handle):
        if not self._caps.follow_ups:
            return super().follow_up(req, handle)
        return self._next("follow_up", req.question, handle.get("conversation_id"))

    def poll(self, handle):
        if not self._caps.async_answers:
            return super().poll(handle)
        return self._next("poll", handle.get("message_id"))


class FakeTerms(RoutingTermSource):
    def __init__(self, cands):
        self.cands = cands

    def candidates(self, project_id):
        return list(self.cands)


class FakePlatform(AiPlatform):
    name = "fakeplat"

    def __init__(self, backend: FakeBackend, cands) -> None:
        self.backend, self.cands = backend, cands

    @property
    def capabilities(self):
        return self.backend.capabilities

    def analyst(self, project_id):
        return self.backend

    def term_source(self, project_id):
        return FakeTerms(self.cands)


ASYNC = Capabilities(async_answers=True, follow_ups=True)
H = ConversationHandle(backend="fake", ids={"conversation_id": "c1", "message_id": "m1"})


def _service(backend, cands=None, settings=None):
    reg = PlatformRegistry()
    plat = FakePlatform(backend, cands if cands is not None else [_cand("m", strong=["revenue"])])
    reg.register(plat)
    st = {"s": settings or AskAiSettings(enabled=True, users=frozenset({"u1"}))}
    svc = AskAiService(reg, AskAiAccess(supports=lambda t: True, settings_for=lambda pid: st["s"],
                                        auth_enabled=lambda: True),
                       ConversationScope(secret=lambda: "k"))
    return svc, st


def test_service_pending_then_poll_then_follow_up() -> None:
    be = FakeBackend(ASYNC, {"space_id": "s1"}, [Pending(H, "ASKING_AI"), Completed(H, text="42", sql="SELECT 42"),
                                                  Completed(H, text="43")])
    svc, _ = _service(be)
    r1 = svc.ask(user_id="u1", project_id="p", target_type="fakeplat", question="revenue?")
    d1 = response_to_dict(r1)
    assert d1["status"] == "pending" and d1["token"] and "c1" not in str({k: v for k, v in d1.items() if k != "token"})
    r2 = svc.poll(user_id="u1", project_id="p", target_type="fakeplat", token=r1.token)
    assert response_to_dict(r2)["text"] == "42"
    r3 = svc.follow_up(user_id="u1", project_id="p", target_type="fakeplat", token=r2.token, question="and 43?")
    assert response_to_dict(r3)["text"] == "43" and be.calls[-1] == ("follow_up", "and 43?", "c1")


def test_service_needs_choice_and_explicit_model() -> None:
    be = FakeBackend(ASYNC, {}, [Completed(None, text="ok")])
    svc, _ = _service(be, cands=[_cand("a", strong=["x"]), _cand("b", strong=["x"])])
    r = svc.ask(user_id="u1", project_id="p", target_type="fakeplat", question="x")
    assert isinstance(r.answer, NeedsChoice) and not be.calls          # nothing asked before the user picks
    r2 = svc.ask(user_id="u1", project_id="p", target_type="fakeplat", question="x", model_key="b")
    assert be.calls == [("ask", "x", "b")] and isinstance(r2.answer, Completed)
    r3 = svc.ask(user_id="u1", project_id="p", target_type="fakeplat", question="x", model_key="zzz")
    assert isinstance(r3.answer, Refused) and r3.answer.reason_code == "unknown_model"


def test_service_rechecks_access_on_every_poll() -> None:
    be = FakeBackend(ASYNC, {}, [Pending(H, "ASKING_AI"), Completed(H)])
    svc, st = _service(be)
    tok = svc.ask(user_id="u1", project_id="p", target_type="fakeplat", question="revenue").token
    st["s"] = AskAiSettings(enabled=False, users=frozenset({"u1"}))
    with pytest.raises(AskAiNotEnabled):
        svc.poll(user_id="u1", project_id="p", target_type="fakeplat", token=tok)
    st["s"] = AskAiSettings(enabled=True, users=frozenset({"u9"}))
    with pytest.raises(AccessDenied):
        svc.poll(user_id="u1", project_id="p", target_type="fakeplat", token=tok)


def test_service_refuses_changed_binding_and_other_user() -> None:
    be = FakeBackend(ASYNC, {"space_id": "s1"}, [Pending(H, "ASKING_AI")])
    svc, st = _service(be, settings=AskAiSettings(enabled=True, users=frozenset({"u1", "u2"})))
    tok = svc.ask(user_id="u1", project_id="p", target_type="fakeplat", question="revenue").token
    with pytest.raises(ScopeMismatch):
        svc.poll(user_id="u2", project_id="p", target_type="fakeplat", token=tok)
    be._binding = {"space_id": "s2"}                    # space / workspace / identity changed
    with pytest.raises(ScopeMismatch, match="changed"):
        svc.poll(user_id="u1", project_id="p", target_type="fakeplat", token=tok)


def test_service_capability_gate_and_unregistered_platform() -> None:
    sync_only = Capabilities()
    be = FakeBackend(sync_only, {}, [Completed(H, text="x")])
    svc, _ = _service(be)
    tok = svc.ask(user_id="u1", project_id="p", target_type="fakeplat", question="revenue").token
    with pytest.raises(CapabilityNotSupported):
        svc.poll(user_id="u1", project_id="p", target_type="fakeplat", token=tok)
    with pytest.raises(CapabilityNotSupported):
        svc.follow_up(user_id="u1", project_id="p", target_type="fakeplat", token=tok, question="q")
    with pytest.raises(FeatureNotSupported):
        svc.ask(user_id="u1", project_id="p", target_type="snowflake", question="q")
    assert svc.capabilities_for("snowflake", "p") is None and not svc.is_registered("snowflake")


def test_registry_refuses_duplicates() -> None:
    reg = PlatformRegistry()
    reg.register(FakePlatform(FakeBackend(ASYNC, {}, []), []))
    with pytest.raises(RuntimeError):
        reg.register(FakePlatform(FakeBackend(ASYNC, {}, []), []))


# --- contract: every platform ---------------------------------------------------------------------

def _databricks_platform():
    """The real Databricks platform with a fake Genie client and fake deploy data."""
    from types import SimpleNamespace

    from semabridge.target_backends.databricks.ai_platform import DatabricksAiPlatform
    from semabridge.target_backends.databricks.auth import DatabricksConnectionInfo
    from semabridge.target_backends.databricks.deployed_views import DeployedItem, DeployedModel, DeployedView

    class Client:
        def __init__(self, info):
            pass

        def start_conversation(self, space_id, content):
            return {"conversation_id": "c1", "message_id": "m1", "message": {"status": "ASKING_AI"}}

        def send_message(self, space_id, conversation_id, content):
            return {"conversation_id": conversation_id, "message_id": "m2", "status": "SUBMITTED"}

        def get_message(self, space_id, conversation_id, message_id):
            return {"status": "COMPLETED", "attachments": [{"text": {"content": "done"}}]}

    view = DeployedView(view="v", fqn="c.s.v", readiness="real", plan_revision=1, comment="",
                        fields=(DeployedItem("region", "Region"),), measures=(DeployedItem("revenue", "Revenue"),))
    model = DeployedModel(project_id="p", model_key="", views=[view])
    store = SimpleNamespace(owned_objects=lambda pid, mk: {})
    return DatabricksAiPlatform(
        connection_for=lambda pid: DatabricksConnectionInfo(host="adb-1.azuredatabricks.net", token="t"),
        space_overrides_for=lambda pid: {"": "space1"}, models_for=lambda pid: [model], store=store,
        client_factory=Client)


def _fake_platform():
    return FakePlatform(FakeBackend(ASYNC, {"space_id": "s"}, [Pending(H, "ASKING_AI"), Completed(H, text="done"),
                                                                Pending(H, "SUBMITTED")]),
                        [_cand("", strong=["revenue"])])


@pytest.mark.parametrize("make", [_fake_platform, _databricks_platform], ids=["fake", "databricks"])
def test_platform_contract(make) -> None:
    plat = make()
    reg = PlatformRegistry()
    reg.register(plat)
    svc = AskAiService(reg, AskAiAccess(supports=lambda t: True,
                                        settings_for=lambda pid: AskAiSettings(enabled=True, users=frozenset({"u"})),
                                        auth_enabled=lambda: True), ConversationScope(secret=lambda: "k"))
    caps = plat.capabilities
    assert caps == plat.analyst("p").capabilities                     # known without a connection, and consistent
    first = svc.ask(user_id="u", project_id="p", target_type=plat.name, question="revenue by region")
    assert isinstance(first.answer, (Pending, Completed, NeedsChoice, Refused))
    if isinstance(first.answer, Pending):
        assert caps.async_answers and first.token
        done = svc.poll(user_id="u", project_id="p", target_type=plat.name, token=first.token)
        assert isinstance(done.answer, Completed)
        if caps.follow_ups:
            nxt = svc.follow_up(user_id="u", project_id="p", target_type=plat.name, token=done.token, question="more")
            assert isinstance(nxt.answer, (Pending, Completed, Refused))
    for d in (response_to_dict(first),):
        assert set(d["capabilities"]) == {"async_answers", "follow_ups", "run_sql", "certify", "local_draft"}


def test_databricks_backend_without_space_is_not_ready() -> None:
    plat = _databricks_platform()
    plat.space_overrides_for = lambda pid: {}
    with pytest.raises(TargetNotReady, match="No Genie space"):
        plat.analyst("p").ask(AnalystRequest("q", _t(""), "u"))


# --- multi-pbix projects: the user picks the model; real names everywhere ---------------------------

def test_service_lists_the_models_to_choose_from() -> None:
    be = FakeBackend(ASYNC, {}, [])
    svc, _ = _service(be, cands=[_cand("NORTH", strong=["x"]), _cand("SOUTH", strong=["y"])])
    assert svc.models("fakeplat", "p") == [{"model_key": "NORTH", "display_name": "NORTH"},
                                           {"model_key": "SOUTH", "display_name": "SOUTH"}]
    assert svc.models("unregistered", "p") == []


def test_chosen_model_is_used_without_word_routing() -> None:
    """A multi-pbix question names its model: no word routing, no guessing (a question naming
    another model's measure is first confirmed; confirmed, it goes to the chosen model)."""
    be = FakeBackend(ASYNC, {}, [Completed(None, text="ok")])
    svc, _ = _service(be, cands=[_cand("AI", strong=["revenue won"]), _cand("SALES", strong=["totalsales"])])
    svc.ask(user_id="u1", project_id="p", target_type="fakeplat", question="What is Revenue Won?", model_key="SALES",
            confirm_model=True)
    assert be.calls == [("ask", "What is Revenue Won?", "SALES")]


def test_follow_up_answer_carries_the_model_name() -> None:
    be = FakeBackend(ASYNC, {"space_id": "s1"}, [Completed(H, text="42"), Completed(H, text="43")])
    named = RoutingCandidate(target=AskTarget(project_id="p", model_key="AI", display_name="AI Sample 2"),
                             strong_terms=norm_terms(["revenue"]))
    svc, _ = _service(be, cands=[named])
    r1 = svc.ask(user_id="u1", project_id="p", target_type="fakeplat", question="revenue?")
    r2 = svc.follow_up(user_id="u1", project_id="p", target_type="fakeplat", token=r1.token, question="more")
    assert response_to_dict(r2)["model"] == {"model_key": "AI", "display_name": "AI Sample 2"}


def test_databricks_routing_candidates_use_the_real_model_name() -> None:
    from semabridge.target_backends.databricks.ai_platform import PlanTermSource
    from semabridge.target_backends.databricks.deployed_views import DeployedItem, DeployedModel, DeployedView

    view = DeployedView(view="v", fqn="c.s.v", readiness="real", plan_revision=1, comment="",
                        fields=(), measures=(DeployedItem("revenue", "Revenue"),))
    model = DeployedModel(project_id="p", model_key="ARTIFICIAL_INTELLIGENCE_SAMPLE_2", views=[view])
    named = PlanTermSource(lambda pid: [model], lambda pid, mk: "Artificial Intelligence Sample 2")
    assert named.candidates("p")[0].target.display_name == "Artificial Intelligence Sample 2"
    plain = PlanTermSource(lambda pid: [model])
    assert plain.candidates("p")[0].target.display_name == "ARTIFICIAL_INTELLIGENCE_SAMPLE_2"
    broken = PlanTermSource(lambda pid: [model], lambda pid, mk: (_ for _ in ()).throw(RuntimeError("x")))
    assert broken.candidates("p")[0].target.display_name == "ARTIFICIAL_INTELLIGENCE_SAMPLE_2"


# --- "this looks like another model's question" (multi-pbix, model chosen) -----------------------

def _two_models():
    return [RoutingCandidate(target=AskTarget(project_id="p", model_key="AI", display_name="AI Sample 2"),
                             strong_terms=norm_terms(["revenue won"]), weak_terms=norm_terms(["territory", "region"])),
            RoutingCandidate(target=AskTarget(project_id="p", model_key="SALES", display_name="Store_Sales"),
                             strong_terms=norm_terms(["totalsales", "store count"]), weak_terms=norm_terms(["territory"]))]


def test_question_for_another_model_asks_before_sending() -> None:
    be = FakeBackend(ASYNC, {}, [Completed(None, text="ok")])
    svc, _ = _service(be, cands=_two_models())
    r = svc.ask(user_id="u1", project_id="p", target_type="fakeplat", question="What is TotalSales?", model_key="AI")
    assert isinstance(r.answer, NeedsChoice) and not be.calls                  # nothing sent to the wrong space
    assert "Store_Sales" in r.answer.message and [o.model_key for o in r.answer.options] == ["SALES", "AI"]
    # the user confirms: sent to the model they picked, no second check
    svc.ask(user_id="u1", project_id="p", target_type="fakeplat", question="What is TotalSales?", model_key="AI",
            confirm_model=True)
    assert be.calls == [("ask", "What is TotalSales?", "AI")]


def test_question_naming_both_models_says_they_are_separate() -> None:
    be = FakeBackend(ASYNC, {}, [])
    svc, _ = _service(be, cands=_two_models())
    r = svc.ask(user_id="u1", project_id="p", target_type="fakeplat", question="Compare TotalSales with Revenue Won",
                model_key="SALES")
    assert isinstance(r.answer, NeedsChoice) and "separate" in r.answer.message and not be.calls
    assert [o.model_key for o in r.answer.options] == ["SALES", "AI"]


def test_own_or_unclear_questions_go_straight_through() -> None:
    be = FakeBackend(ASYNC, {}, [Completed(None, text="a"), Completed(None, text="b"), Completed(None, text="c")])
    svc, _ = _service(be, cands=_two_models())
    for q in ("What is Revenue Won?", "Revenue Won by territory", "how are we doing?"):
        svc.ask(user_id="u1", project_id="p", target_type="fakeplat", question=q, model_key="AI")
    assert [c[2] for c in be.calls] == ["AI", "AI", "AI"]                        # fields shared or no match: no prompt


def test_a_measure_both_models_have_is_no_reason_to_ask() -> None:
    be = FakeBackend(ASYNC, {}, [Completed(None, text="ok")])
    svc, _ = _service(be, cands=[_cand("a", strong=["total sales"]), _cand("b", strong=["total sales", "margin"])])
    svc.ask(user_id="u1", project_id="p", target_type="fakeplat", question="What is Total Sales?", model_key="a")
    assert be.calls == [("ask", "What is Total Sales?", "a")]


def test_single_model_projects_are_never_checked() -> None:
    be = FakeBackend(ASYNC, {}, [Completed(None, text="ok")])
    svc, _ = _service(be, cands=[_two_models()[0]])
    svc.ask(user_id="u1", project_id="p", target_type="fakeplat", question="What is TotalSales?", model_key="AI")
    assert be.calls == [("ask", "What is TotalSales?", "AI")]
