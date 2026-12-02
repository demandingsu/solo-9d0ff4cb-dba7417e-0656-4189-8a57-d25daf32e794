"""Tests for the 校线 (line-check) diagnosis, minimax advice and backfill."""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as app_module  # noqa: E402
import calibration as cal  # noqa: E402
import engine  # noqa: E402


# ---------------------------------------------------------------------------
# fixtures / helpers
# ---------------------------------------------------------------------------

@pytest.fixture()
def client():
    app_module.app.config.update(TESTING=True)
    return app_module.app.test_client()


@pytest.fixture()
def cal_sample(client):
    res = client.get("/api/calibrate/sample")
    assert res.status_code == 200
    return res.get_json()["state"]


def analyze(client, state, records):
    return client.post("/api/calibrate/analyze",
                       json={**state, "records": records})


def backfill(client, state, records, line_id):
    return client.post("/api/calibrate/backfill",
                       json={**state, "records": records, "line_id": line_id})


def parse(payload):
    return engine.parse_state(payload)


# Independent minimax oracle: exhaustive subset recursion over the FULL
# mic x headphone test cartesian, using Hypothesis.predicts directly.
def oracle_optimal_depth(state, hypotheses, candidate_keys):
    keys = list(candidate_keys)
    n = len(keys)
    hyps = {h.key: h for h in hypotheses}
    mics = list(state.mics)
    hps = list(state.headphones)
    tests = [(m, h) for m in mics for h in hps]

    from functools import lru_cache

    @lru_cache(maxsize=None)
    def depth(mask):
        members = [i for i in range(n) if mask & (1 << i)]
        if len(members) <= 1:
            return 0
        sigs = {tuple(hyps[keys[i]].predicts(state, m, h) for m, h in tests)
                for i in members}
        if len(sigs) == 1:
            return 0
        best = None
        for t in range(len(tests)):
            yes = no = 0
            for i in members:
                if hyps[keys[i]].predicts(state, tests[t][0], tests[t][1]):
                    yes |= 1 << i
                else:
                    no |= 1 << i
            if not yes or not no:
                continue
            value = 1 + max(depth(yes), depth(no))
            best = value if best is None else min(best, value)
        return 0 if best is None else best

    return depth((1 << n) - 1)


def simulate_adaptive(state, truth_key, max_steps=20):
    """Follow the server's recommended test until a unique hypothesis remains.

    Returns the final analysis, the records actually performed, and the
    number of listening tests performed.
    """
    records = []
    for _ in range(max_steps):
        analysis = cal.analyze(state, records)
        if analysis.status == cal.STATUS_IDENTIFIED:
            return analysis, records, len(records)
        assert analysis.status == cal.STATUS_EXPLORE
        rec = analysis.recommendation
        assert rec is not None
        truth = next(h for h in cal.build_hypotheses(state)
                     if h.key == truth_key)
        heard = truth.predicts(state, rec.mic, rec.headphone)
        records.append({"mic": rec.mic, "headphone": rec.headphone,
                        "heard": heard})
    raise AssertionError("adaptive diagnosis did not converge")


# ---------------------------------------------------------------------------
# hypothesis space
# ---------------------------------------------------------------------------

def test_space_is_table_plus_one_flip_per_unlocked_line_including_closed():
    state = parse({
        "lines": [
            {"id": "L1", "source": "A", "targets": ["H1"], "locked": True},
            {"id": "L2", "source": "B", "targets": ["H1"], "closed": True},
            {"id": "L3", "source": "C", "targets": ["H1"]},
        ],
        "headphones": [{"id": "H1", "must": [], "forbid": []}],
    })
    hyps = cal.build_hypotheses(state)
    assert [h.key for h in hyps] == ["table", "flip:L2", "flip:L3"]
    table = hyps[0]
    assert table.actual_closed == {"L1": False, "L2": True, "L3": False}
    # A table-closed unlocked line is a candidate and flips to actually open.
    l2 = next(h for h in hyps if h.key == "flip:L2")
    assert l2.actual_closed["L2"] is False
    assert "表上记为「已关」" in l2.detail and "应为「开」" in l2.detail
    # The locked line is never flipped.
    assert all("L1" not in (h.line_id or "") for h in hyps)


def test_hearing_is_or_over_actually_open_lines():
    state = parse({
        "lines": [
            {"id": "CL1", "source": "Kick", "targets": ["Drummer", "Bassist"]},
            {"id": "CL2", "source": "Click", "targets": ["Drummer"],
             "locked": True},
        ],
        "headphones": [
            {"id": "Drummer", "must": [], "forbid": []},
            {"id": "Bassist", "must": [], "forbid": []},
        ],
    })
    hyps = cal.build_hypotheses(state)
    table = hyps[0]
    shared_flip = next(h for h in hyps if h.key == "flip:CL1")
    # Table view: the shared line reaches both packs.
    assert table.predicts(state, "Kick", "Drummer") is True
    assert table.predicts(state, "Kick", "Bassist") is True
    # Reality with the shared line switched off: neither pack hears Kick.
    assert shared_flip.predicts(state, "Kick", "Drummer") is False
    assert shared_flip.predicts(state, "Kick", "Bassist") is False
    # The locked Click line is still open and heard at Drummer.
    assert shared_flip.predicts(state, "Click", "Drummer") is True
    # A mic with no line to that pack is never heard.
    assert table.predicts(state, "Ghost", "Drummer") is False


def test_table_all_correct_can_be_the_unique_conclusion():
    state = parse({
        "lines": [{"id": "L1", "source": "A", "targets": ["H1"]}],
        "headphones": [{"id": "H1", "must": [], "forbid": []}],
    })
    a = cal.analyze(state, [{"mic": "A", "headphone": "H1", "heard": True}])
    assert a.status == cal.STATUS_IDENTIFIED
    assert a.identified_line_id is None
    assert a.candidates[0].kind == "table"
    # With no records both hypotheses remain and advice is offered.
    a0 = cal.analyze(state, [])
    assert a0.status == cal.STATUS_EXPLORE
    assert len(a0.candidates) == 2


def test_contradiction_when_records_need_two_different_flips():
    state = parse({
        "lines": [
            {"id": "L1", "source": "A", "targets": ["H1"]},
            {"id": "L2", "source": "B", "targets": ["H1"]},
        ],
        "headphones": [{"id": "H1", "must": [], "forbid": []}],
    })
    a = cal.analyze(state, [
        {"mic": "A", "headphone": "H1", "heard": False},
        {"mic": "B", "headphone": "H1", "heard": False},
    ])
    assert a.status == cal.STATUS_CONTRADICTION
    assert a.candidates == []
    assert a.recommendation is None
    assert "没有任何一种接法" in a.reason
    assert len(a.hints) >= 3


def test_parallel_identical_routes_are_indistinguishable_by_listening():
    state = parse({
        "lines": [
            {"id": "L1", "source": "A", "targets": ["H1"]},
            {"id": "L2", "source": "A", "targets": ["H1"]},
        ],
        "headphones": [{"id": "H1", "must": [], "forbid": []}],
    })
    # Even with no records, every hypothesis has the same hearing matrix:
    # at least one of the two parallel lines is always open.
    a = cal.analyze(state, [])
    assert a.status == cal.STATUS_INDISTINGUISHABLE
    assert a.recommendation is None
    ids = {h.line_id for h in a.candidates if h.kind == "flip"}
    assert ids == {"L1", "L2"}
    assert "无法靠试听区分" in a.reason


def test_record_edits_replace_answer_for_same_pair():
    state = parse({
        "lines": [{"id": "L1", "source": "A", "targets": ["H1"]}],
        "headphones": [{"id": "H1", "must": [], "forbid": []}],
    })
    # Duplicate pair with a corrected answer: last wins (heard=False).
    a = cal.analyze(state, [
        {"mic": "A", "headphone": "H1", "heard": True},
        {"mic": "A", "headphone": "H1", "heard": False},
    ])
    assert len(a.records) == 1
    assert a.records[0].heard is False
    assert a.status == cal.STATUS_IDENTIFIED
    assert a.identified_line_id == "L1"


def test_invalid_record_rejected():
    state = parse({
        "lines": [{"id": "L1", "source": "A", "targets": ["H1"]}],
        "headphones": [{"id": "H1", "must": [], "forbid": []}],
    })
    with pytest.raises(engine.ValidationError):
        cal.analyze(state, [{"mic": "A", "headphone": "Nope", "heard": True}])
    with pytest.raises(engine.ValidationError):
        cal.analyze(state, [{"mic": "A", "headphone": "H1", "heard": "yes"}])


# ---------------------------------------------------------------------------
# minimax recommendation optimality
# ---------------------------------------------------------------------------

def test_recommendation_is_exact_minimax_for_cal_sample(cal_sample):
    state = engine.parse_state(cal_sample)
    a = cal.analyze(state, [])
    assert a.status == cal.STATUS_EXPLORE
    rec = a.recommendation
    # Deterministic tie-break: (Click, Bassist) is the first optimal test.
    assert (rec.mic, rec.headphone) == ("Click", "Bassist")
    assert rec.worst_case_tests == 7
    hyps = cal.build_hypotheses(state)
    oracle = oracle_optimal_depth(state, hyps, [h.key for h in hyps])
    assert rec.worst_case_tests == oracle
    # The chosen test really attains the oracle value.
    tests = cal.informative_tests(state)
    sigs = {h.key: tuple(h.predicts(state, m, hp) for m, hp in tests)
            for h in hyps}
    keys = [h.key for h in hyps]
    n = len(keys)
    vec = [sigs[k] for k in keys]
    t = tests.index((rec.mic, rec.headphone))
    yes = no = 0
    for i in range(n):
        if vec[i][t]:
            yes |= 1 << i
        else:
            no |= 1 << i
    from functools import lru_cache

    @lru_cache(maxsize=None)
    def depth(mask):
        members = [i for i in range(n) if mask & (1 << i)]
        if len(members) <= 1:
            return 0
        if len({vec[i] for i in members}) == 1:
            return 0
        best = None
        for tt in range(len(tests)):
            yy = nn = 0
            for i in members:
                if vec[i][tt]:
                    yy |= 1 << i
                else:
                    nn |= 1 << i
            if not yy or not nn:
                continue
            v = 1 + max(depth(yy), depth(nn))
            best = v if best is None else min(best, v)
        return 0 if best is None else best

    assert 1 + max(depth(yes), depth(no)) == rec.worst_case_tests


def test_recommendation_optimal_on_main_sample():
    state = engine.parse_state(app_module.SAMPLE)
    a = cal.analyze(state, [])
    assert a.status == cal.STATUS_EXPLORE
    hyps = cal.build_hypotheses(state)
    oracle = oracle_optimal_depth(state, hyps, [h.key for h in hyps])
    assert a.recommendation.worst_case_tests == oracle == 10


def test_adaptive_loop_finds_shared_line_under_truth_flip():
    state = engine.parse_state(app_module.CAL_SAMPLE)
    analysis, records, steps = simulate_adaptive(state, "flip:CL1")
    assert analysis.status == cal.STATUS_IDENTIFIED
    assert analysis.identified_line_id == "CL1"
    # The shared-line pair itself is among the recorded tests.
    pairs = {(r["mic"], r["headphone"]) for r in records}
    assert ("Kick", "Drummer") in pairs
    assert steps <= 7  # the minimax worst-case bound from the empty set


def test_adaptive_loop_under_table_truth_uses_exactly_worst_case():
    state = engine.parse_state(app_module.CAL_SAMPLE)
    analysis, records, steps = simulate_adaptive(state, "table")
    assert analysis.status == cal.STATUS_IDENTIFIED
    assert analysis.identified_line_id is None
    assert steps == 7  # every flip must be ruled out; the bound is tight


# ---------------------------------------------------------------------------
# HTTP API
# ---------------------------------------------------------------------------

def test_calibrate_sample_has_shared_send(client):
    res = client.get("/api/calibrate/sample")
    assert res.status_code == 200
    state = res.get_json()["state"]
    cl1 = next(l for l in state["lines"] if l["id"] == "CL1")
    assert cl1["source"] == "Kick"
    assert set(cl1["targets"]) == {"Drummer", "Bassist"}


def test_analyze_shared_send_records_identify_cl1(client, cal_sample):
    res = analyze(client, cal_sample, [
        {"mic": "Kick", "headphone": "Drummer", "heard": False},
        {"mic": "Kick", "headphone": "Bassist", "heard": False},
    ])
    assert res.status_code == 200
    a = res.get_json()["analysis"]
    assert a["status"] == "identified"
    assert a["identified_line_id"] == "CL1"
    assert len(a["candidates"]) == 1
    cand = a["candidates"][0]
    assert cand["kind"] == "flip" and cand["line_id"] == "CL1"
    assert "CL1" in a["reason"]
    assert "Kick → Drummer、Bassist" in cand["detail"]


def test_analyze_empty_reports_minimax_recommendation(client, cal_sample):
    res = analyze(client, cal_sample, [])
    assert res.status_code == 200
    a = res.get_json()["analysis"]
    assert a["status"] == "exploring"
    assert a["candidate_count"] == 8
    rec = a["recommendation"]
    assert rec["mic"] == "Click" and rec["headphone"] == "Bassist"
    assert rec["worst_case_tests"] == 7
    assert rec["heard_count"] == 7 and rec["not_heard_count"] == 1


def test_analyze_contradiction_over_http(client, cal_sample):
    # Two records that no single flip can explain.
    res = analyze(client, cal_sample, [
        {"mic": "Kick", "headphone": "Singer", "heard": False},  # forces CL6
        {"mic": "GTR", "headphone": "Singer", "heard": False},   # forces CL7
    ])
    assert res.status_code == 200
    a = res.get_json()["analysis"]
    assert a["status"] == "contradiction"
    assert a["candidates"] == [] and a["recommendation"] is None


def test_analyze_rejects_unknown_headphone(client, cal_sample):
    res = analyze(client, cal_sample, [
        {"mic": "Kick", "headphone": "Nowhere", "heard": True},
    ])
    assert res.status_code == 400
    assert "Nowhere" in res.get_json()["error"]


def test_backfill_shared_line_recomputes_and_stays_isolatable(
        client, cal_sample):
    records = [{"mic": "Kick", "headphone": "Drummer", "heard": False}]
    pre = analyze(client, cal_sample, records).get_json()["analysis"]
    assert pre["identified_line_id"] == "CL1"

    res = backfill(client, cal_sample, records, "CL1")
    assert res.status_code == 200
    body = res.get_json()
    assert body["accepted"] is True
    line = {l["id"]: l for l in body["state"]["lines"]}["CL1"]
    assert line["closed"] is True  # table open -> actual closed written back
    assert body["backfill"] == {"line_id": "CL1", "previous_closed": False,
                                "closed": True}
    # Recomputed isolation on the new wiring: CL1 is now history; the two
    # remaining leaks CL7/CL8 are cut and every rule holds.
    assert body["solution"]["feasible"] is True
    assert body["solution"]["cut"] == ["CL7", "CL8"]
    assert all(row["ok"] for row in body["verification"])


def test_backfill_no_solution_but_backfilled_switch_is_retained(
        client, cal_sample):
    # Required self-test path: CL6 is Singer's only Kick line; the records
    # say Kick is NOT heard at Singer, diagnosing CL6 (table open, really
    # closed).  Backfilling makes isolation impossible, but the switch must
    # be kept rather than rolled back.
    records = [{"mic": "Kick", "headphone": "Singer", "heard": False}]
    pre = analyze(client, cal_sample, records).get_json()["analysis"]
    assert pre["status"] == "identified"
    assert pre["identified_line_id"] == "CL6"

    res = backfill(client, cal_sample, records, "CL6")
    assert res.status_code == 200
    body = res.get_json()
    assert body["accepted"] is True
    cl6 = {l["id"]: l for l in body["state"]["lines"]}["CL6"]
    assert cl6["closed"] is True  # retained even though isolation fails
    assert body["solution"]["feasible"] is False
    joined = "；".join(body["solution"]["failures"])
    assert "Singer" in joined and "Kick" in joined
    assert body["backfill"]["closed"] is True

    # A fresh solve on the returned state confirms the corrected switch
    # persists and the no-solution result is stable.
    again = client.post("/api/solve", json=body["state"])
    assert again.status_code == 200
    solved = again.get_json()
    assert solved["solution"]["feasible"] is False
    assert {l["id"]: l for l in solved["state"]["lines"]}["CL6"]["closed"] is True


def test_backfill_refused_when_not_unique_or_wrong_line(client, cal_sample):
    # No records: many possibilities -> cannot backfill.
    res = backfill(client, cal_sample, [], "CL6")
    assert res.status_code == 409
    body = res.get_json()
    assert body["ok"] is False
    assert body["analysis"]["status"] == "exploring"
    assert {l["id"]: l for l in body["state"]["lines"]}["CL6"]["closed"] is False

    # Records uniquely diagnose CL6, but the request names CL1 -> 409 and
    # the table is untouched.
    records = [{"mic": "Kick", "headphone": "Singer", "heard": False}]
    res = backfill(client, cal_sample, records, "CL1")
    assert res.status_code == 409
    body = res.get_json()
    assert body["analysis"]["identified_line_id"] == "CL6"
    lines = {l["id"]: l for l in body["state"]["lines"]}
    assert lines["CL6"]["closed"] is False and lines["CL1"]["closed"] is False

    # Unknown line id is a 400 validation error.
    res = backfill(client, cal_sample, records, "CL99")
    assert res.status_code == 400


def test_calibration_endpoints_keep_existing_solve_contract(client):
    # The original sample still solves exactly as before alongside the new
    # calibration endpoints.
    sample_state = client.get("/api/sample").get_json()["state"]
    res = client.post("/api/solve", json=sample_state)
    assert res.status_code == 200
    assert res.get_json()["solution"]["cut"] == [
        "L3", "L4", "L5", "L9", "L10", "L12"]
