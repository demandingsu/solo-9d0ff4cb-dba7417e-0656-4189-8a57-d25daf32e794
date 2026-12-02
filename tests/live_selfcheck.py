#!/usr/bin/env python3
"""Live self-test driving the same HTTP calls the drill page makes.

Run against a started stack (``docker compose up --build`` then):

    python3 tests/live_selfcheck.py
    # or: SELFCHECK_BASE=http://localhost:8000 python3 tests/live_selfcheck.py

It uses only the Python standard library.

Scenario A: shared send CL1 (Kick -> Drummer + Bassist), truth = CL1 really
closed; diagnose via listening records and backfill -> isolation still OK.
Scenario B: CL6 is Singer's only Kick route; truth = CL6 really closed;
diagnose and backfill -> isolation infeasible, but the switch is retained.
Also fetches the page/assets exactly as the browser would.
"""
import json
import os
import sys
import urllib.request
import urllib.error

BASE = os.environ.get("SELFCHECK_BASE", "http://127.0.0.1:8000").rstrip("/")
failures = []


def call(method, path, payload=None):
    data = None
    headers = {}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(BASE + path, data=data, headers=headers,
                                 method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def check(name, cond, detail=""):
    print(f"[{'PASS' if cond else 'FAIL'}] {name}" + (f" -- {detail}" if detail else ""))
    if not cond:
        failures.append(name)


def get_text(path):
    with urllib.request.urlopen(BASE + path, timeout=10) as resp:
        return resp.status, resp.read().decode("utf-8")


# 0. Page and static assets load and reference the new feature.
status, html = get_text("/")
check("GET / serves 200", status == 200, str(status))
check("page contains 校线 panel", 'id="cal-panel"' in html and "校线排查" in html)
check("page renumbers isolation to 4", "4. 隔离方案" in html)
for asset in ("/static/app.js", "/static/styles.css"):
    st, text = get_text(asset)
    check(f"GET {asset} 200", st == 200, str(st))
js = get_text("/static/app.js")[1]
check("app.js calls calibrate analyze/backfill",
      "/api/calibrate/analyze" in js and "/api/calibrate/backfill" in js
      and "loadCalSample" in js and "checkCalibReset" in js)
css = get_text("/static/styles.css")[1]
check("styles.css has calibration styles", ".cal-banner" in css and ".cal-rec" in css)

# 1. Calibration sample wiring.
st, body = call("GET", "/api/calibrate/sample")
check("GET /api/calibrate/sample 200", st == 200 and body["ok"], str(st))
sample = body["state"]
cl1 = next(l for l in sample["lines"] if l["id"] == "CL1")
check("sample CL1 is a shared send to two packs",
      cl1["source"] == "Kick" and set(cl1["targets"]) == {"Drummer", "Bassist"},
      str(cl1["targets"]))

# 2. Empty records -> minimax recommendation with exact worst case.
st, body = call("POST", "/api/calibrate/analyze", {**sample, "records": []})
a = body["analysis"]
print("\n--- empty-record analysis ---")
print("status:", a["status"], "| candidates:", a["candidate_count"],
      "/", a["hypothesis_count"])
print("recommendation:", a["recommendation"])
check("empty analysis is exploring with 8 hypotheses",
      a["status"] == "exploring" and a["hypothesis_count"] == 8)
rec = a["recommendation"]
check("first minimax pick is Click@Bassist, worst=7",
      (rec["mic"], rec["headphone"], rec["worst_case_tests"]) == ("Click", "Bassist", 7),
      json.dumps(rec, ensure_ascii=False))

# 3. Scenario A: shared-send diagnosis.
records_a = [
    {"mic": "Kick", "headphone": "Drummer", "heard": False},
    {"mic": "Kick", "headphone": "Bassist", "heard": False},
]
st, body = call("POST", "/api/calibrate/analyze", {**sample, "records": records_a})
a = body["analysis"]
print("\n--- scenario A (shared CL1 really closed) ---")
print("reason:", a["reason"])
for c in a["candidates"]:
    print(" candidate:", c["title"], "|", c["detail"])
check("A: two shared-target records uniquely identify CL1",
      a["status"] == "identified" and a["identified_line_id"] == "CL1"
      and len(a["candidates"]) == 1)

# A record correction path: flip the Drummer answer to heard=True would no
# longer fit CL1 alone; verify edit semantics via a corrected single record.
st, body = call("POST", "/api/calibrate/analyze", {
    **sample,
    "records": [{"mic": "Kick", "headphone": "Drummer", "heard": True}],
})
a = body["analysis"]
check("A-edit: Kick heard at Drummer keeps table+other flips possible",
      a["status"] == "exploring" and a["candidate_count"] >= 2,
      f"{a['status']}/{a['candidate_count']}")

# Backfill CL1 (using the corrected-back-to-false records).
st, body = call("POST", "/api/calibrate/backfill",
                {**sample, "records": records_a, "line_id": "CL1"})
print("\n--- scenario A backfill CL1 ---")
print("http", st, "| reason:", body.get("reason"))
bf = body.get("backfill")
line_cl1 = next(l for l in body["state"]["lines"] if l["id"] == "CL1")
print("CL1 now:", line_cl1)
print("solution feasible:", body["solution"]["feasible"], "cut:", body["solution"]["cut"])
check("A: backfill 200 and CL1 switch written to closed",
      st == 200 and bf == {"line_id": "CL1", "previous_closed": False, "closed": True}
      and line_cl1["closed"] is True)
check("A: isolation after shared-line backfill is feasible with cut CL7,CL8",
      body["solution"]["feasible"] and body["solution"]["cut"] == ["CL7", "CL8"])
check("A: every headphone verification row ok",
      all(row["ok"] for row in body["verification"]),
      json.dumps(body["verification"], ensure_ascii=False))

# 4. Scenario B: backfill CL6 -> no solution, switch retained.
st, fresh = call("GET", "/api/calibrate/sample")
sample_b = fresh["state"]
records_b = [{"mic": "Kick", "headphone": "Singer", "heard": False}]
st, body = call("POST", "/api/calibrate/analyze", {**sample_b, "records": records_b})
a = body["analysis"]
print("\n--- scenario B (CL6 really closed; Singer needs Kick) ---")
print("reason:", a["reason"])
check("B: record uniquely identifies CL6",
      a["status"] == "identified" and a["identified_line_id"] == "CL6")

st, body = call("POST", "/api/calibrate/backfill",
                {**sample_b, "records": records_b, "line_id": "CL6"})
print("\n--- scenario B backfill CL6 (expect infeasible, retained) ---")
print("http", st, "| reason:", body.get("reason"))
print("solution feasible:", body["solution"]["feasible"])
print("failures:", body["solution"]["failures"])
cl6 = next(l for l in body["state"]["lines"] if l["id"] == "CL6")
print("CL6 in returned state:", cl6)
check("B: backfill returns 200", st == 200)
check("B: CL6 backfilled closed AND retained despite no solution",
      cl6["closed"] is True and body["solution"]["feasible"] is False
      and any("Singer" in f and "Kick" in f for f in body["solution"]["failures"]))

st, body2 = call("POST", "/api/solve", body["state"])
check("B: subsequent /api/solve on retained state stays infeasible",
      st == 200 and body2["solution"]["feasible"] is False
      and next(l for l in body2["state"]["lines"] if l["id"] == "CL6")["closed"] is True)

# 5. Contradiction path over HTTP.
st, body = call("POST", "/api/calibrate/analyze", {**sample_b, "records": [
    {"mic": "Kick", "headphone": "Singer", "heard": False},
    {"mic": "GTR", "headphone": "Singer", "heard": False},
]})
a = body["analysis"]
print("\n--- contradiction ---")
print(a["status"], "|", a["reason"])
check("contradiction reported with no candidates and no recommendation",
      a["status"] == "contradiction" and a["candidates"] == []
      and a["recommendation"] is None)

# 6. Backfill guard: ambiguous session -> 409, table untouched.
st, body = call("POST", "/api/calibrate/backfill",
                {**sample_b, "records": [], "line_id": "CL6"})
check("ambiguous backfill rejected 409 with exploring analysis",
      st == 409 and body["analysis"]["status"] == "exploring"
      and next(l for l in body["state"]["lines"] if l["id"] == "CL6")["closed"] is False)

print("\n================ LIVE SELF-TEST SUMMARY ================")
if failures:
    print(f"{len(failures)} FAILURE(S): {failures}")
    sys.exit(1)
print("ALL LIVE CHECKS PASSED")
