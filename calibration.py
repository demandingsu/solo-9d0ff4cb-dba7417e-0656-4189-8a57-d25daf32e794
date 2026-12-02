"""Line-check (校线) diagnosis for the StudioGuard drill page.

The wiring table records every send line's switch position (open/closed).
On the rehearsal page the tuner pages **one microphone at a time** and,
for one chosen pair of headphones, records whether that mic is heard.
Per the drill brief the hearing predicate is a plain OR:

    heard(mic, hp) = any actually-open line whose source is ``mic`` and
                      whose targets include ``hp``

so a shared send (one line feeding several packs) is heard at every
target as long as that line is open.

Diagnosis model (the troubleshooting assumption)
------------------------------------------------
* hypothesis ``table``: the table is exactly right — every line's actual
  switch equals its recorded ``closed`` flag;
* one hypothesis per **non-locked** line ``L``: exactly that line's
  actual switch is opposite to the table (a table-closed line is a full
  candidate — it may physically be open).  Locked lines are never assumed
  wrong.

There are at most ``1 + len(non-locked lines) <= 13`` hypotheses because
the table caps lines at 12.  Records filter the hypotheses; every
consistent hypothesis is a possible wiring and is listed, including the
all-correct table.

When several hypotheses survive and listening can still separate them,
:func:`minimax_recommendation` picks the next ``(mic, headphone)`` test
that minimises the worst-case number of further trials needed to reach a
conclusion (one hypothesis, or a class whose hearing signatures are
identical for every possible test — listening then cannot distinguish).
The recursion is exact memoised minimax over subsets of hypotheses
(<= 2**13 states).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import lru_cache

from engine import State, ValidationError, clean_name


STATUS_EXPLORE = "exploring"
STATUS_IDENTIFIED = "identified"
STATUS_CONTRADICTION = "contradiction"
STATUS_INDISTINGUISHABLE = "indistinguishable"


# ---------------------------------------------------------------------------
# Records and hypotheses
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Record:
    mic: str
    headphone: str
    heard: bool


@dataclass(frozen=True)
class Hypothesis:
    """One possible actual wiring: every line's real switch position."""
    key: str                 # "table" or "flip:<line_id>"
    kind: str                # "table" | "flip"
    line_id: str | None
    actual_closed: dict[str, bool]
    title: str
    detail: str

    def predicts(self, state: State, mic: str, headphone: str) -> bool:
        """Whether ``mic`` is heard at ``headphone`` under this wiring."""
        for ln in state.lines:
            if ln.source != mic or headphone not in ln.targets:
                continue
            if not self.actual_closed.get(ln.id, ln.closed):
                return True  # an actually-open send carries the mic
        return False


def switch_word(closed: bool) -> str:
    return "已关" if closed else "开"


def parse_records(raw) -> list[Record]:
    """Validate/normalise trial records.

    The page keeps at most one answer per ``(mic, headphone)`` pair and
    edits it in place; if duplicates ever arrive, the last answer wins
    (that is the corrected value).
    """
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ValidationError("records 必须是数组")
    by_pair: dict[tuple[str, str], Record] = {}
    for i, item in enumerate(raw):
        if not isinstance(item, dict):
            raise ValidationError(f"第 {i + 1} 条试听记录格式错误")
        mic = clean_name(item.get("mic"))
        headphone = clean_name(item.get("headphone", item.get("hp")))
        if not mic:
            raise ValidationError(f"第 {i + 1} 条记录缺少发声话筒")
        if not headphone:
            raise ValidationError(f"第 {i + 1} 条记录缺少试听耳机")
        heard = item.get("heard")
        if not isinstance(heard, bool):
            raise ValidationError(
                f"记录「{mic} → {headphone}」的听到结果必须是 true/false")
        by_pair[(mic, headphone)] = Record(mic, headphone, heard)
    return list(by_pair.values())


def build_hypotheses(state: State) -> list[Hypothesis]:
    """The full hypothesis space: table-correct + one flip per unlocked line."""
    table_closed = {ln.id: ln.closed for ln in state.lines}
    hypotheses = [
        Hypothesis(
            key="table", kind="table", line_id=None,
            actual_closed=dict(table_closed),
            title="接线表全对",
            detail="所有线路的实际开关都与接线表记录一致，没有错线。",
        )
    ]
    for ln in state.lines:
        if ln.locked:
            continue  # a "不能关" line is outside the troubleshooting model
        actual = dict(table_closed)
        actual[ln.id] = not ln.closed
        route = f"{ln.source} → {'、'.join(ln.targets)}"
        hypotheses.append(Hypothesis(
            key=f"flip:{ln.id}", kind="flip", line_id=ln.id,
            actual_closed=actual,
            title=f"错线 {ln.id}",
            detail=(f"线路 {ln.id}（{route}）表上记为「{switch_word(ln.closed)}」，"
                    f"实际开关与表相反，应为「{switch_word(not ln.closed)}」。"),
        ))
    return hypotheses


def informative_tests(state: State) -> list[tuple[str, str]]:
    """All listening tests that can ever carry information.

    A test is ``(mic, headphone)``; only edges that exist in the table
    (a line with that source targeting that headphone) can ever be heard,
    because flipping a switch never changes the source/target wiring.
    Ordered deterministically by mic order then headphone order so tie
    breaks are stable.
    """
    mic_rank = {m: i for i, m in enumerate(state.mics)}
    hp_rank = {hid: i for i, hid in enumerate(state.headphones)}
    pairs: set[tuple[str, str]] = set()
    for ln in state.lines:
        for target in ln.targets:
            pairs.add((ln.source, target))
    return sorted(
        pairs,
        key=lambda p: (mic_rank.get(p[0], 10**9),
                       hp_rank.get(p[1], 10**9), p[0], p[1]),
    )


# ---------------------------------------------------------------------------
# Minimax recommendation
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Recommendation:
    mic: str
    headphone: str
    worst_case_tests: int       # optimal worst-case total trials from now
    heard_count: int            # candidates predicting 听到 for this test
    not_heard_count: int        # candidates predicting 没听到
    remaining_if_heard: int      # extra trials after a 听到 outcome
    remaining_if_not_heard: int  # extra trials after a 没听到 outcome

    def as_dict(self) -> dict:
        return {
            "mic": self.mic,
            "headphone": self.headphone,
            "worst_case_tests": self.worst_case_tests,
            "heard_count": self.heard_count,
            "not_heard_count": self.not_heard_count,
            "remaining_if_heard": self.remaining_if_heard,
            "remaining_if_not_heard": self.remaining_if_not_heard,
        }


def minimax_recommendation(
    tests: list[tuple[str, str]],
    signatures: dict[str, tuple[bool, ...]],
    candidate_keys: list[str],
) -> Recommendation | None:
    """Pick the test minimising worst-case trials to a terminal conclusion.

    Terminal = one hypothesis left, or all remaining hypotheses have the
    same hearing signature (no listening test separates them).
    """
    keys = list(candidate_keys)
    n = len(keys)
    if n <= 1 or not tests:
        return None
    vec = [signatures[k] for k in keys]
    full = (1 << n) - 1

    @lru_cache(maxsize=None)
    def depth(mask: int) -> int:
        """Optimal worst-case additional tests for the candidate subset."""
        members = [i for i in range(n) if mask & (1 << i)]
        if len(members) <= 1:
            return 0
        if len({vec[i] for i in members}) == 1:
            return 0  # indistinguishable by listening
        best: int | None = None
        for t in range(len(tests)):
            yes_mask = no_mask = 0
            for i in members:
                if vec[i][t]:
                    yes_mask |= 1 << i
                else:
                    no_mask |= 1 << i
            if yes_mask == 0 or no_mask == 0:
                continue  # this test does not split the subset
            value = 1 + max(depth(yes_mask), depth(no_mask))
            if best is None or value < best:
                best = value
        return 0 if best is None else best

    worst = depth(full)
    for t, (mic, hp) in enumerate(tests):
        yes_mask = no_mask = 0
        for i in range(n):
            if not (full & (1 << i)):
                continue
            if vec[i][t]:
                yes_mask |= 1 << i
            else:
                no_mask |= 1 << i
        if yes_mask == 0 or no_mask == 0:
            continue
        value = 1 + max(depth(yes_mask), depth(no_mask))
        if value != worst:
            continue
        return Recommendation(
            mic=mic,
            headphone=hp,
            worst_case_tests=worst,
            heard_count=yes_mask.bit_count(),
            not_heard_count=no_mask.bit_count(),
            remaining_if_heard=depth(yes_mask),
            remaining_if_not_heard=depth(no_mask),
        )
    return None


# ---------------------------------------------------------------------------
# Analysis result
# ---------------------------------------------------------------------------

@dataclass
class Analysis:
    status: str
    reason: str
    records: list[Record]
    candidates: list[Hypothesis]
    hypothesis_count: int
    recommendation: Recommendation | None = None
    hints: list[str] = field(default_factory=list)

    @property
    def identified_line_id(self) -> str | None:
        if self.status == STATUS_IDENTIFIED and len(self.candidates) == 1:
            return self.candidates[0].line_id
        return None

    def as_dict(self) -> dict:
        return {
            "status": self.status,
            "reason": self.reason,
            "hints": list(self.hints),
            "records": [
                {"mic": r.mic, "headphone": r.headphone, "heard": r.heard}
                for r in self.records
            ],
            "candidate_count": len(self.candidates),
            "hypothesis_count": self.hypothesis_count,
            "identified_line_id": self.identified_line_id,
            "recommendation": (self.recommendation.as_dict()
                               if self.recommendation else None),
            "candidates": [hypothesis_view(h) for h in self.candidates],
        }


def hypothesis_view(hyp: Hypothesis) -> dict:
    return {
        "key": hyp.key,
        "kind": hyp.kind,
        "line_id": hyp.line_id,
        "title": hyp.title,
        "detail": hyp.detail,
        "switches": {lid: switch_word(closed)
                     for lid, closed in hyp.actual_closed.items()},
    }


def analyze(state: State, raw_records) -> Analysis:
    """Filter the hypothesis space by the records and advise the next test."""
    records = parse_records(raw_records)
    known_hps = set(state.headphones)
    for rec in records:
        if rec.headphone not in known_hps:
            raise ValidationError(
                f"试听记录指向未登记的耳机「{rec.headphone}」，"
                "请先在「耳返名单」里添加该耳机")

    hypotheses = build_hypotheses(state)
    tests = informative_tests(state)
    signatures = {h.key: tuple(h.predicts(state, m, hp) for m, hp in tests)
                   for h in hypotheses}

    candidates = [
        h for h in hypotheses
        if all(h.predicts(state, r.mic, r.headphone) == r.heard
               for r in records)
    ]

    base = dict(records=records, candidates=candidates,
                hypothesis_count=len(hypotheses))

    if not candidates:
        reason = (
            f"现有 {len(records)} 条试听记录，没有任何一种接法能全部解释："
            f"在「接线表全对」加上「至多一条未锁定线路与表上开关相反」的 "
            f"{len(hypotheses)} 种可能中，没有一种与全部记录相符。"
        )
        hints = [
            "可能是实际有不止一条线路的开关与接线表相反（本演练每次只排查一条错线）。",
            "出错的可能是标记「不能关」的锁定线，它不在本次排查模型内。",
            "某条试听记录可能记错了：在下方记录上直接「改判」或删除后再看。",
            "如果接线表刚被改动，校线应已按新接法重新开始；可清空记录后重测。",
        ]
        return Analysis(status=STATUS_CONTRADICTION, reason=reason, hints=hints,
                        **base)

    if len(candidates) == 1:
        only = candidates[0]
        if only.kind == "table":
            reason = ("全部试听记录都与接线表一致：没有发现与表相反的错线。"
                      "若现场仍听到对不上，可继续补充别的话筒/耳机组合验证，"
                      "或检查开关之外的跳线、线材与耳机通道。")
        else:
            reason = (f"全部记录唯一指向 {only.line_id}：{only.detail}"
                      " 现在可以把实际开关回填进接线表，并重算隔离。")
        return Analysis(status=STATUS_IDENTIFIED, reason=reason, **base)

    # Multiple survivors: can listening still separate them?
    sig_set = {signatures[h.key] for h in candidates}
    if len(sig_set) == 1:
        line_ids = [h.line_id for h in candidates if h.kind == "flip"]
        if line_ids:
            target = "、".join(line_ids)
            reason = (
                f"剩下 {len(candidates)} 种可能（含接线表全对与错线 {target}）"
                "在所有可试听的话筒×耳机组合上，听到/没听到的结果完全相同，"
                "已无法靠试听区分。"
            )
        else:
            reason = (f"剩下 {len(candidates)} 种可能的试听结果完全相同，"
                      "已无法靠试听区分。")
        hints = [
            "这些候选接法的送声矩阵等价，常见于同一话筒到同一耳机有多条并行线，"
            "或某条共享送声的影响被其它始终开放的线路覆盖。",
            "需要到机柜直接核对候选线路的物理开关与标签/跳线，或用线路电平测量"
            "定位；本页试听不能再缩小范围，因此不提供单条回填。",
        ]
        return Analysis(status=STATUS_INDISTINGUISHABLE, reason=reason,
                        hints=hints, **base)

    recommendation = minimax_recommendation(
        tests, signatures, [h.key for h in candidates])
    reason = (
        f"符合全部记录的可能有 {len(candidates)} 种（假设空间共 "
        f"{len(hypotheses)} 种，含接线表全对），还能继续试听区分。"
    )
    return Analysis(status=STATUS_EXPLORE, reason=reason,
                    recommendation=recommendation, **base)


def apply_backfill(state: State, line_id: str) -> State:
    """Return the table state with ``line_id``'s recorded switch flipped.

    The caller must have verified via :func:`analyze` that the unique
    consistent hypothesis is the flip of exactly this line.  The backfill
    is an authoritative correction of the table, so unlike a trial close
    it is applied even when the resulting network cannot be isolated.
    """
    target = clean_name(line_id)
    line = next((ln for ln in state.lines if ln.id == target), None)
    if line is None:
        raise ValidationError(f"没有找到线路「{target}」")
    if line.locked:
        raise ValidationError(f"线路 {target} 标记为不能关，不能作为错线回填")
    new_lines = [
        type(line)(id=ln.id, source=ln.source, targets=ln.targets,
                   locked=ln.locked,
                   closed=(not ln.closed if ln.id == target else ln.closed))
        for ln in state.lines
    ]
    return State(mics=list(state.mics), headphones=state.headphones,
                 lines=new_lines)
