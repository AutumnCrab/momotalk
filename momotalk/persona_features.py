"""Compact optional persona-v2 rendering. No network or GUI dependency."""
import json
import re

BLOCKS = (
    ("speech_patterns", "말투 세부 패턴"),
    ("speech_constraints", "말투 주의사항"),
    ("teacher_relationship", "선생과의 관계"),
    ("emotional_modes", "상황별 감정 반응 원칙"),
    ("behavior_rules", "행동 원칙"),
    ("peer_relations", "다른 학생과의 주요 관계"),
)
MAX_FIELD_CHARS = 1800
MAX_EXAMPLES = 5
EXAMPLE_CHAR_BUDGET = 1800


def structured_persona_lines(persona):
    lines = []
    for field, title in BLOCKS:
        value = persona.get(field)
        if not isinstance(value, dict) or not value:
            continue
        # Preserve complete rules, not arbitrary truncated sentences. Validators
        # reject oversize new drafts before registration.
        compact = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        if len(compact) > MAX_FIELD_CHARS:
            compact = json.dumps({k: v for k, v in list(value.items())[:12]},
                                 ensure_ascii=False, separators=(",", ":"))
        if len(compact) <= MAX_FIELD_CHARS:
            lines.append("[%s] %s" % (title, compact))
        else:
            lines.append("[%s] 설정이 너무 길어 생략됨. 기본 말투와 호칭을 우선한다." % title)
    if lines:
        lines.append("[규칙 적용] 감정 모드는 자동 선택되는 사실이 아니라 반응 원칙이다. 실제 대화 맥락에 맞는 것만 적용한다. 현재 일정·날씨·동행 정보가 예시보다 우선하며, 시뮬레이션 일정을 원작의 공식 설정으로 주장하지 않는다.")
    return lines


def _clean_example(value):
    if not isinstance(value, dict) or not isinstance(value.get("user"), str):
        return None
    reply = value.get("reply")
    if isinstance(reply, str):
        reply = [reply]
    if not isinstance(reply, list) or not reply or not all(isinstance(x, str) and x.strip() for x in reply):
        return None
    return dict(value, reply=reply)


def _ngrams(text):
    text = re.sub(r"[\W_]+", "", text.lower())
    return {text[i:i+2] for i in range(max(0, len(text)-1))}


def select_few_shots(persona, user_text="", limit=MAX_EXAMPLES, budget=EXAMPLE_CHAR_BUDGET):
    """Rank examples only, never replace a student's behavior with keyword logic.

    Existing personas keep their legacy-anchor policy. A persona can explicitly
    opt into ``voice_first`` to rank its entire few_shot voice bank and reserve
    room for teacher/context examples (normally three voice plus two context).
    Latest user words only rank examples; they are never made into system rules.
    """
    if limit <= 0 or budget <= 0:
        return []
    legacy = [_clean_example(x) for x in persona.get("few_shot", []) if isinstance(x, dict)] if isinstance(persona.get("few_shot", []), list) else []
    modern = [_clean_example(x) for x in persona.get("teacher_few_shot", []) if isinstance(x, dict)] if isinstance(persona.get("teacher_few_shot", []), list) else []
    legacy, modern = [x for x in legacy if x], [x for x in modern if x]
    grams = _ngrams(user_text)
    preferred = ("comfort", "praise", "unknown", "serious", "tease", "help", "concern", "affection")
    def score(ex):
        g = _ngrams(ex["user"])
        overlap = len(g & grams) / max(1, len(g | grams))
        fallback = (len(preferred)-preferred.index(ex.get("scenario"))) if ex.get("scenario") in preferred else 0
        return (overlap, fallback)
    if persona.get("few_shot_selection") == "voice_first" and legacy and modern:
        # Preserve context metadata when the two banks contain the same pair.
        # Deduplication below counts that pair once, not as two examples.
        modern_by_pair = {(ex["user"], tuple(ex["reply"])): ex for ex in modern}
        voices = [modern_by_pair.get((ex["user"], tuple(ex["reply"])), ex)
                  for ex in legacy]
        ranked_voice = sorted(voices, key=score, reverse=True)
        ranked_context = sorted(modern, key=score, reverse=True)
        context_slots = min(2, limit // 2)
        voice_slots = limit - context_slots
        # Unused entries are fallbacks for duplicates or over-budget examples.
        # Rank ALL voice entries, not only few_shot[0].
        candidates = (ranked_voice[:voice_slots] + ranked_context[:context_slots]
                      + ranked_voice[voice_slots:] + ranked_context[context_slots:])
    else:
        # Backward-compatible policy for the other students.
        ranked = sorted(modern or legacy, key=score, reverse=True)
        candidates = (ranked[:max(0, limit-1)] + legacy[:1]
                      + ranked[max(0, limit-1):]) if modern and legacy else ranked
    out, seen, used = [], set(), 0
    for ex in candidates:
        signature = (ex["user"], tuple(ex["reply"]))
        size = len(ex["user"]) + sum(map(len, ex["reply"]))
        if signature in seen or used + size > budget:
            continue
        out.append(ex); seen.add(signature); used += size
        if len(out) >= limit:
            break
    return out


def latest_teacher_input(store_list):
    """Only the currently unanswered teacher burst, not old unrelated questions."""
    texts = []
    for row in reversed(store_list):
        if not isinstance(row, (list, tuple)) or len(row) < 2:
            continue
        if row[0] != "send":
            break
        if isinstance(row[1], str):
            texts.append(row[1])
    return "\n".join(reversed(texts))[-1000:]
