# -*- coding: utf-8 -*-
"""
학생별 프롬프트 JSON(prompts/<key>.json)을 읽어
Gemini에 보낼 [시스템 프롬프트 문자열] + [대화 히스토리]로 조립한다.

- daily_context 는 요일별 '배열'이며, 답장할 때마다 그중 하나를 랜덤으로 뽑는다(B 방식).
- 실제 API 호출은 하지 않는다. (그건 gemini_client 단계에서)
- 파일명 key 는 dialogues.json 의 학생 key 와 같아야 한다. (shiroko.json ↔ "shiroko")
"""

import os
from momotalk.paths import get_base_dir
from momotalk import weather
from momotalk import event_loader
from momotalk import student_registry
from momotalk.persona_features import structured_persona_lines, select_few_shots, latest_teacher_input, mark_request_end, REQUEST_END
from momotalk.register_guard import register_policy, formal_register_instruction, FORMAL_DECLARATIVES_INSTRUCTION, INFORMAL_REGISTER_INSTRUCTION
from momotalk.persona_text_rules import transform_unquoted, active_address_contexts
import json
import re
import random
import datetime

BASE_DIR = get_base_dir()
PROMPTS_DIR = os.path.join(BASE_DIR, "prompts")

WEEKDAY_KEYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]  # datetime.weekday(): 월=0

# main.py 의 on_message(..., reason=...) 중 캐릭터가 실제로 한 말이 아닌 UI/오류 폴백 문구.
# build_history() 가 대화 기록에서 이 reason 이 붙은 항목은 건너뛴다(모델 자기참조 오염 방지).
NON_DIALOGUE_REASONS = {
    "live_error", "live_blocked", "live_failed", "live_timeout",
    "wake_error", "wake_blocked", "wake_failed", "wake_timeout",
}

# address_terms 필드의 키(교사/학생 key)를 실제 사람 이름으로 표시하기 위한 매핑.
# UI에 명시적으로 등록된 로스터에서 읽는다. 등록/호칭 변경 뒤 앱 재시작이 필요하다.
try:
    _ADDRESS_TARGET_NAMES = {"teacher": "선생님", **student_registry.display_names()}
except (OSError, ValueError, TypeError, AttributeError):
    # A damaged UI roster must not prevent standalone legacy persona rendering.
    _ADDRESS_TARGET_NAMES = {"teacher": "선생님"}


def build_address_terms_line(persona, user_text=''):
    """[호칭] 블록: 이 학생이 선생님/다른 학생을 부를 때 쓰는 정확한 호칭을 프롬프트에 명시.
    실제 대화에서 그 사람 얘기가 나올 때 이 표현을 쓰게 해서, 캐릭터 간 호칭이
    대화마다 흔들리지 않고 항상 일관되게 유지되도록 한다."""
    terms = persona.get("address_terms")
    if not terms:
        return ""
    parts = []
    for who, term in terms.items():
        label = _ADDRESS_TARGET_NAMES.get(who, who)
        term_str = " / ".join(term) if isinstance(term, list) else term
        parts.append("%s → '%s'" % (label, term_str))
    line = (
        "[호칭] 현재 관계에서 평소에 쓰는 기본 호칭: " + ", ".join(parts)
        + ". 명시적인 상황별 예외가 있을 때만 그 예외를 쓰며, 평소에는 이 기본 호칭을 따른다"
          "(존댓말/반말 선택과는 별개로, 이 명칭 자체는 지킬 것). [매우 중요] 이 호칭은 그 사람의"
          " 실제 이름과 절대 같이 붙여 쓰지 않는다 — 예를 들어 '사장'이 정해진 호칭이면 '아루 사장'이"
          " 아니라 그냥 '사장'이라고만 부른다."
    )
    contexts = active_address_contexts(persona, user_text)
    if contexts:
        line += (" [상황 한정 호칭] 이번에 명시적으로 묻거나 요청한 상황에서만 참고한다: "
                 + json.dumps(contexts, ensure_ascii=False)
                 + ". 초면·과거·복장·비꼼·위기·이름 설명의 표현을 평소 기본 호칭으로 옮기지 않는다.")
    return line


def load_persona(key):
    """prompts/<key>.json 을 읽어 dict 로 반환. 없으면 None."""
    if not student_registry.valid_key(key):
        return None
    path = os.path.join(PROMPTS_DIR, key + ".json")
    if not os.path.exists(path):
        return None
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception as e:
        print("[페르소나 로드 실패]", key, e)
        return None


def _parse_hhmm(s):
    h, m = s.strip().split(":")
    return int(h) * 60 + int(m)


def _entry_text(entry):
    """activity 항목 하나(신규 dict {"text","place","with","tag"} 또는 구형 문자열)에서
    사람이 읽는 설명 텍스트만 뽑는다. 하위호환용."""
    if isinstance(entry, dict):
        return entry.get("text", "")
    return entry or ""


def _entry_place(entry):
    """신규 dict 항목이면 place(문자열 또는 None), 구형 문자열이면 None(구조화 정보 없음)."""
    if isinstance(entry, dict):
        return entry.get("place")
    return None


def _entry_tag(entry):
    """구조화 activity 항목의 tag를 반환. 구형 문자열은 None."""
    if isinstance(entry, dict):
        return entry.get("tag")
    return None


def _activity_map(persona, date):
    """그 '날짜'에 실제로 적용되는 activity 맵.
    특별기간(여름휴가/제설작전) 중이면 이벤트 전용 스케줄, 아니면 평소 요일 스케줄.
    이벤트가 없거나 그 학생이 참가자가 아니면 기존과 100% 동일하게 동작한다."""
    ev_map = event_loader.activity_for(persona.get("key", ""), date)
    if ev_map is not None:
        return ev_map
    return (persona.get("activity") or {}).get(WEEKDAY_KEYS[date.weekday()])


def _awake_raw(persona, date):
    """그 '날짜'에 실제로 적용되는 awake 구간 문자열 리스트.
    특별기간이면 이벤트 awake_override, 아니면 평소 요일 awake."""
    ev_awake = event_loader.awake_for(persona.get("key", ""), date)
    if ev_awake is not None:
        return ev_awake
    return (persona.get("awake") or {}).get(WEEKDAY_KEYS[date.weekday()])


def _sorted_entries(day_map):
    out = []
    for t, entry in (day_map or {}).items():
        try:
            out.append((_parse_hhmm(t), t, entry))
        except Exception:
            continue
    out.sort(key=lambda x: x[0])
    return out


def _apply_weather_fallback(entry):
    """지금 날씨가 궂고(비/눈 등) 이 슬롯에 weather_fallback 이 있으면 그걸로 갈아끼운다.
    원본 entry 는 건드리지 않고 대체본을 새로 만들어 돌려준다(다음 호출에 영향 없게).
    날씨 정보가 없으면(키 미설정·조회 실패) 항상 원본 그대로 → 기존 동작과 동일."""
    if not isinstance(entry, dict):
        return entry
    fb = entry.get("weather_fallback")
    if not fb or not weather.is_bad_weather():
        return entry
    merged = dict(entry)
    merged["text"] = fb.get("text", entry.get("text", ""))
    merged["place"] = fb.get("place")
    merged["tag"] = fb.get("tag")
    merged["with"] = list(fb.get("with") or [])  # Do not inherit outdoor companions.
    return merged


def current_activity_entry(persona, now=None):
    """
    persona['activity'][요일] = {"HH:MM": entry, ...} 에서
    지금 시각이 속한 구간(가장 최근에 시작된 항목)의 '원본 entry'를 찾는다(dict 또는 구형 문자열 그대로).
    자정을 넘겨 이어지는 경우(오늘 첫 항목보다 이른 시각)엔 어제의 마지막 항목을 이어서 본다.
    비/눈이 오는 중이고 그 슬롯에 weather_fallback 이 있으면 대체 일정으로 바꿔서 돌려준다.
    반환: (시작시각 문자열, entry) 또는 (None, None).
    """
    if now is None:
        now = datetime.datetime.now()
    activity = persona.get("activity")
    if not activity:
        return None, None

    cur = now.hour * 60 + now.minute
    today = now.date()

    today_entries = _sorted_entries(_activity_map(persona, today))
    best = None
    for mins, t, entry in today_entries:
        if mins <= cur:
            best = (t, entry)
        else:
            break
    if best is not None:
        return best[0], _apply_weather_fallback(best[1])

    # 오늘 첫 항목보다 이른 시각(자정 근처)이면 어제의 마지막 항목이 이어지는 것으로 본다
    yest_entries = _sorted_entries(_activity_map(persona, today - datetime.timedelta(days=1)))
    if yest_entries:
        _, t, entry = yest_entries[-1]
        return t, _apply_weather_fallback(entry)
    return None, None


def current_activity(persona, now=None):
    """기존 호출부 하위호환용: (시작시각, 설명텍스트) 만 반환."""
    t, entry = current_activity_entry(persona, now)
    if entry is None:
        return None, None
    return t, _entry_text(entry)


def recent_schedule_context(persona, now=None, hours=12):
    """
    [선톡 전용] 대화 원문(build_history) 대신 쓸 '사실 기반' 근황 요약.
    최근 hours 시간 동안 activity 에 적힌 시각들을 시간순으로 그대로 나열한다.
    (자정을 넘는 구간도 어제 activity 까지 이어서 포함한다.)
    과거 '대화 내용'이 아니라 '스케줄 사실'만 다루므로, 예전 대화 문구를 그대로
    다시 말하게 될 위험이 구조적으로 없다.
    반환: 사람이 읽을 수 있는 여러 줄 문자열, 또는 activity 가 없으면 "".
    """
    if now is None:
        now = datetime.datetime.now()
    activity = persona.get("activity")
    if not activity:
        return ""

    today = now.date()
    cur_abs = now.hour * 60 + now.minute            # 오늘=day 0 기준 절대 분(0~1439)
    window_start_abs = cur_abs - hours * 60          # 음수면 어제로 걸침

    today_entries = _sorted_entries(_activity_map(persona, today))
    yest_entries = _sorted_entries(_activity_map(persona, today - datetime.timedelta(days=1)))

    # 어제 항목은 절대 분 기준으로 -1440 오프셋(어제 00:00 = -1440)
    combined = [(mins - 1440, t, entry) for mins, t, entry in yest_entries]
    combined += [(mins, t, entry) for mins, t, entry in today_entries]
    combined.sort(key=lambda x: x[0])

    window = [(t, entry) for mins, t, entry in combined
              if window_start_abs <= mins <= cur_abs]
    if not window:
        return ""

    lines = ["[최근 %d시간 흐름]" % hours]
    for t, entry in window:
        lines.append("  %s - %s" % (t, _entry_text(entry)))
    return "\n".join(lines)


def upcoming_schedule_context(persona, now=None, hours=6):
    """
    앞으로 hours 시간 동안 activity 에 적힌 예정된 일정을 시간순으로 나열.
    '이따 뭐 할 거야?' 류 질문에 스케줄 근거로 답할 수 있게 하기 위함.
    (자정을 넘는 구간은 내일 activity 까지 이어서 포함한다.)
    아직 안 일어난 일이므로, 호출부에서 반드시 '예정' 뉘앙스로 쓰라고 별도 지시가 필요하다
    (이 함수 자체는 사실 나열만 하고 뉘앙스 지시는 build_system_prompt 쪽에서 붙인다).
    반환: 사람이 읽을 수 있는 여러 줄 문자열, 또는 activity 가 없으면 "".
    """
    if now is None:
        now = datetime.datetime.now()
    activity = persona.get("activity")
    if not activity:
        return ""

    today = now.date()
    cur_abs = now.hour * 60 + now.minute
    window_end_abs = cur_abs + hours * 60            # 1440 넘으면 내일로 걸침

    today_entries = _sorted_entries(_activity_map(persona, today))
    tomo_entries = _sorted_entries(_activity_map(persona, today + datetime.timedelta(days=1)))

    combined = [(mins, t, entry) for mins, t, entry in today_entries]
    combined += [(mins + 1440, t, entry) for mins, t, entry in tomo_entries]
    combined.sort(key=lambda x: x[0])

    # 지금 시각 이후에 '시작'하는 항목만 (지금 하는 일은 [지금 하는 일]에서 이미 다룸)
    window = [(t, entry) for mins, t, entry in combined
              if cur_abs < mins <= window_end_abs]
    if not window:
        return ""

    lines = ["[앞으로 %d시간 예정]" % hours]
    for t, entry in window:
        lines.append("  %s - %s" % (t, _entry_text(entry)))
    return "\n".join(lines)


def today_key_events_context(persona, now=None, max_items=2):
    """
    [오늘 하루 요약 - 토큰 절약형] 오늘 이미 지나간 일정 중 (O)/(X) 마커가 붙은
    '중요 일정'만 최대 max_items개(가장 최근 것 위주) 골라 한두 줄로 요약한다.
    '오늘 뭐 했어?' 류의 하루 전체 질문에 답할 근거를 주기 위함이며, 전체 시간표를
    다 나열하지 않고 굵직한 사건만 담아 토큰을 아낀다.
    반환: 사람이 읽을 수 있는 여러 줄 문자열, 또는 해당 없으면 "".
    """
    if now is None:
        now = datetime.datetime.now()
    activity = persona.get("activity")
    if not activity:
        return ""
    cur = now.hour * 60 + now.minute
    today_entries = _sorted_entries(_activity_map(persona, now.date()))
    passed = [(t, entry) for mins, t, entry in today_entries if mins <= cur]
    # 마지막 항목은 '지금 진행 중인 일'이라 [지금 하는 일]과 그대로 겹친다.
    # 이걸 '이미 지나간 일정'이라며 요약에 넣으면, 지금 하고 있는 걸 과거형으로
    # 말해버린다(예: 아직 저녁을 먹는 중인데 "저녁을 먹었어"). 그래서 항상 제외한다.
    passed = passed[:-1]
    if not passed:
        return ""

    def _is_key(entry):
        # (W)=바쁨(알바·훈련·순찰 등)도 '오늘 있었던 굵직한 일'이다.
        # 예전엔 (O)/(X)만 봐서, 세리카가 저녁 내내 알바를 했는데도 요약에 안 잡혀
        # "오후에 대책위 업무 마치고 쉬는 중"처럼 알바를 통째로 빠뜨리고 답하는 일이 있었다.
        tag = entry.get("tag") if isinstance(entry, dict) else None
        return tag in ("O", "X", "W")

    key_events = [(t, entry) for t, entry in passed if _is_key(entry)]
    if not key_events:
        # (O)/(X) 가 하나도 없는 학생(예: 대책위 활동을 같이 안 하는 시로코*테러)은
        # 이 요약이 통째로 비어서 '오늘 뭐 했어?'에 지금 하는 일만 답하게 된다.
        # 그런 경우엔 태그와 무관하게 '이미 지나간 슬롯'으로 대신 채운다.
        key_events = passed
    key_events = key_events[-max_items:]

    lines = ["[오늘 있었던 주요 일정 - 요약]"]
    for t, entry in key_events:
        lines.append("  %s - %s" % (t, _entry_text(entry)))
    lines.append(
        "위는 오늘 이미 지나간 굵직한 일정 몇 가지 요약이다(하루 전체 일정 전부는 아님). '오늘 뭐"
        " 했어?'처럼 했던 행동을 직접 물으면 이 사실을 근거로 답한다. [지금 하는 일]만 보고 방금"
        " 한 일로 좁히지 않는다. '오늘 하루 어땠어/잘 지냈어?'는 느낌과 상태를 묻는 안부이므로"
        " 이 목록을 보고할 필요가 없다. 일정 정보는 사실을 확인하는 배경이며 모두 말할 의무는 없다."
    )
    return "\n".join(lines)


# B: 학생 간 맥락 공유 — activity 텍스트에서 반복 등장하는 장소성 키워드.
# 완전한 장소 필드가 없으니 문자열 겹침으로 "같이 있을 가능성"만 느슨하게 추정한다.
_PLACE_KEYWORDS = ["시바세키", "동아리실", "학교", "아비도스", "마트", "라멘집", "라멘", "창고", "카페", "식당"]

# 그룹별로 나눠 둔다 — 아비도스 6명과 흥신소 68 4명은 co-presence를 서로 절대
# 엮지 않기로 했다(설계 제약). 하나의 평평한 리스트로 합치면 "시바세키 라멘집"처럼
# 두 그룹이 우연히 같은 장소 문자열을 쓰는 경우 place 일치만으로 서로 잘못 엮인다.
def _group_peers(char_key):
    """Only explicitly registered peers in the same simulation group."""
    try:
        return student_registry.group_peers(char_key)
    except (OSError, ValueError, TypeError):
        return []  # Do not invent co-presence when registration data is unreadable.


def _activity_markers(desc):
    """(O)/(X) 마커 존재 여부만 뽑는다. (S)/(W)는 취침/부재중 판정용이라 여기선 안 씀."""
    return {"O": "(O)" in desc, "X": "(X)" in desc}


def _co_present_legacy_estimate(char_key, me, my_desc, now):
    """구형(문자열) activity 데이터용 폴백 추정. place 필드가 없을 때만 쓴다.
    판정 신호(하나라도 맞으면 채택): (O)/(X) 마커 겹침, 이름 언급, 장소 키워드 겹침.
    완벽한 장소 필드가 없는 상태에서의 느슨한 추정이라 신뢰도가 낮다."""
    my_name = _ADDRESS_TARGET_NAMES.get(char_key, char_key)
    my_places = {kw for kw in _PLACE_KEYWORDS if kw in my_desc}
    my_markers = _activity_markers(my_desc)

    found, apart = [], []
    for other_key in _group_peers(char_key):
        other = load_persona(other_key)
        if other is None:
            continue
        if availability_status(other, now) == "sleep":
            continue
        _, other_desc = current_activity(other, now)
        if not other_desc:
            continue
        other_name = _ADDRESS_TARGET_NAMES.get(other_key, other_key)
        name_match = (other_name in my_desc) or (my_name in other_desc)
        other_places = {kw for kw in _PLACE_KEYWORDS if kw in other_desc}
        place_match = bool(my_places & other_places)
        other_markers = _activity_markers(other_desc)
        marker_match = (
            (my_markers["O"] and other_markers["O"])
            or (my_markers["X"] and other_markers["X"])
        )
        if name_match or place_match or marker_match:
            found.append((other_name, other_desc))
        else:
            apart.append((other_name, other_desc))
    return found, apart


def build_co_present_note(char_key, now=None):
    """
    [B: 맥락 공유] 지금 이 시각, 다른 학생들과 같이 있는지를 판정해 안내문으로 만든다.
    신규(구조화) 데이터: place 필드가 정확히 일치하면 '같이 있음' 확정(느슨한 추정 아님).
    구형(문자열) 데이터가 남아있는 경우에 한해서만 기존 키워드/마커/이름 기반 추정으로 폴백한다.
    반환: 안내 문자열, 또는 아무도 안 겹치면 "".
    """
    if now is None:
        now = datetime.datetime.now()
    me = load_persona(char_key)
    if me is None:
        return ""
    _, my_entry = current_activity_entry(me, now)
    if my_entry is None:
        return ""
    my_desc = _entry_text(my_entry)
    if not my_desc:
        return ""
    my_place = _entry_place(my_entry)

    # '집'은 문자열은 같아도 사람마다 물리적으로 다른 장소(각자의 자택)라서,
    # 다른 장소들처럼 "문자열 일치 = 실제로 같이 있음"으로 취급하면 안 된다.
    # (룸메이트처럼 진짜 한 집에 같이 사는 설정이 생기면, 그때는 "OO네 집" 식으로
    #  place 이름 자체를 다르게 지어서 구분하는 걸 권장.)
    HOME_PLACE = "집"

    if my_place is not None:
        # 신규 구조화 경로: place 정확 일치로 확정 판정(추정 아님). 단, '집'은 예외(아래 참고).
        my_name = _ADDRESS_TARGET_NAMES.get(char_key, char_key)
        found, apart = [], []
        for other_key in _group_peers(char_key):
            other = load_persona(other_key)
            if other is None:
                continue
            # 잠든 학생은 마지막 activity 장소가 남아 있어도 현재 동석자로 취급하지 않는다.
            # 취침 중 실제 위치를 단정할 수 없으므로 '따로 있음' 목록에도 넣지 않는다.
            if availability_status(other, now) == "sleep":
                continue
            _, other_entry = current_activity_entry(other, now)
            if other_entry is None:
                continue
            other_desc = _entry_text(other_entry)
            if not other_desc:
                continue
            other_name = _ADDRESS_TARGET_NAMES.get(other_key, other_key)
            other_place = _entry_place(other_entry)
            if (
                other_place is not None
                and other_place == my_place
                and my_place != HOME_PLACE
            ):
                found.append((other_name, other_desc))
            else:
                apart.append((other_name, other_desc))
        return _render_co_present_note(found, apart, confirmed=True)

    # 구형 문자열 데이터 폴백(하위호환)
    found, apart = _co_present_legacy_estimate(char_key, me, my_desc, now)
    return _render_co_present_note(found, apart, confirmed=False)


def _render_co_present_note(found, apart, confirmed):
    if not found and not apart:
        return ""

    lines = []
    if found:
        if confirmed:
            lines.append("[지금 같이 있는 사람] (같은 장소에 있는 것으로 확인됨)")
        else:
            lines.append("[함께 있을 가능성이 있는 사람] (스케줄 텍스트 기반 느슨한 추정, 100% 확정 아님)")
        for other_name, other_desc in found:
            lines.append("  %s: %s" % (other_name, other_desc))
        if confirmed:
            lines.append(
                "위 사람들은 지금 너와 실제로 같은 곳에 있다. 대화 중 자연스럽게 그 사실을 참고해도 된다"
                "(예: 그 사람 얘기가 나오면 지금 옆에 있다는 걸 아는 것처럼 반응해도 된다)."
            )
        else:
            lines.append(
                "확실하지 않으면 단정짓지 말고, 대화 중 자연스럽게 참고만 한다(예: 그 사람 얘기가 나오면"
                " 지금 상황을 아는 것처럼 반응해도 되지만, 굳이 먼저 나서서 확정적으로 언급하지 않는다)."
            )
    if apart:
        if lines:
            lines.append("")
        lines.append("[지금 따로 있는 사람] (너와 다른 곳에서 각자 다른 일을 하는 중)")
        for other_name, other_desc in apart:
            lines.append("  %s: %s" % (other_name, other_desc))
        lines.append(
            "이 사람들은 지금 너와 같이 있지 않다. 선생님이 '다른 애들은 뭐 해?'처럼 물어보면"
            " 위 사실을 근거로 답하되, 마치 네 눈앞에 있는 것처럼(같이 구경 중이라거나 옆에 있다는 식으로)"
            " 지어내지 않는다. 직접 보고 있는 게 아니니 '아마', '~하고 있을걸' 처럼 전해 들은 투로 말하거나,"
            " 잘 모르겠으면 모른다고 해도 된다. 위 목록에 없는 내용을 새로 지어내지 않는다."
        )
    return "\n".join(lines)


def build_proactive_note(activity_desc, schedule_context="", persona=None):
    """활동 전환 시점에 학생이 먼저 말 거는(B안) 상황을 시스템 프롬프트에 얹을 안내문.
    schedule_context 를 주면 '최근 N시간 스케줄 흐름'(사실 기반, 대화 원문 아님)도 같이 얹는다.
    선톡의 소재는 이 스케줄 사실에서 가져오게 유도해, 예전 대화 문구를 그대로 다시
    말하게 되는 반복을 구조적으로 줄인다."""
    if not activity_desc:
        return ""
    if persona and persona.get("few_shot_selection") == "voice_reference":
        lines = [
            "[선톡 상황] 지금은 선생님이 새 질문을 보낸 것이 아니라 네가 먼저 연락하는 상황이다.",
            "[활동 참고] %s" % activity_desc,
        ]
        if schedule_context:
            lines.append(schedule_context)
        lines += [
            "현재 활동은 사실 확인용 배경이지 매번 보고해야 하는 대화 주제가 아니다.",
            "안부, 이야기하고 싶은 마음, 작은 관심사 공유, 함께할 일의 제안, 구체적인 도움 요청 중"
            " 성격과 현재 상황에 맞는 연락을 한다. 안부로 시작한 뒤 반드시 근황 보고로 이어갈 필요는 없다.",
            "매번 '뭐 해?'나 같은 인사로 시작하거나 질문을 붙이지 않는다. 1~2개의 짧은 말풍선이면 충분하다.",
            "'시간 괜찮아?'라는 말 자체를 금지하지는 않는다. 다만 설명할 내용 없는 용건 암시는 하지 않는다."
            " 실제로 설명할 수 있는 부탁이 있으면 그 내용을 함께 전한다.",
            "새로운 사건·자료·약속·이동·만남을 지어내서 연락 이유를 만들지 않는다."
            " 특별한 사건 없이 그냥 이야기하고 싶어서 연락해도 된다.",
        ]
        return "\n".join(lines)
    lines = [
        "[선톡 상황]",
        "지금은 선생님이 아무 말도 하지 않았고, 네가 먼저 말을 거는 상황이다.",
        "지금 네가 하고 있는 일: %s" % activity_desc,
    ]
    if schedule_context:
        lines.append("")
        lines.append(schedule_context)
        lines.append(
            "지금 무슨 말을 할지는 위 [최근 N시간 흐름]에 있는 사실을 근거로 정한다."
            " 대화 기록에 예전에 네가 썼던 문구가 있더라도 그걸 그대로 다시 쓰지 말고,"
            " 방금 확인한 이 최신 스케줄 사실을 기준으로 지금 처음 하는 말처럼 새로 표현한다."
        )
    lines.append(
        "너무 뜬금없이 네 상황부터 늘어놓지 말 것. 먼저 선생님을 부르거나 안부·근황을 묻는"
        " 짧은 한마디로 시작한 다음(예: 지금 뭐 하고 있는지 궁금해하는 식), 자연스럽게"
        " 네가 하고 있는 일이나 하고 싶은 말로 이어가라. 1~2개의 짧은 말풍선으로, 편하게"
        " 톡을 보내는 느낌이면 된다. 너무 격식 차리지 말 것."
    )
    lines.append(
        "[중요] '혹시 시간 괜찮아?', '물어볼 거 있어', '부탁이 있는데' 처럼 뒤에 구체적인 용건이"
        " 더 있다는 걸 암시하는 표현은 쓰지 않는다. 너한테 지금 실제로 있는 건 위에 적힌 활동·스케줄"
        " 사실뿐이고 그 이상의 숨겨진 용건은 없기 때문에, 그런 식으로 운을 띄우면 선생님이 '무슨"
        " 일이야?'라고 물었을 때 대답할 거리가 없어 앞뒤가 안 맞게 된다. 그냥 지금 하는 일이나 근황을"
        " 담백하게 공유하는 걸로 끝내라 — 그게 이 톡의 용건이다."
    )
    return "\n".join(lines)


def is_persona_birthday(persona, now=None):
    """persona['birthday'] = 'MM-DD' 가 오늘이면 True."""
    bday = persona.get("birthday")
    if not bday:
        return False
    if now is None:
        now = datetime.datetime.now()
    return now.strftime("%m-%d") == bday


def build_event_note(kind, extra=None, persona=None, already_sent=False):
    """기념일 종류별 시스템 프롬프트 지시문. AI가 알아서 자연스럽게 표현하도록만 지시하고,
    구체적 대사는 하나도 미리 정해두지 않는다 — 단, persona에 birthday_few_shot이 있고
    kind가 own_birthday/teacher_birthday면 그 캐릭터 목소리의 예시 대사를 참고용으로 덧붙인다.

    already_sent: teacher_birthday 한정. '오늘 축하 인사를 이미 보냈는지'를 대화 기록에서
    모델이 스스로 추론하게 하면 반복적으로 틀렸다(이미 축하해놓고 안 한 척하는 등) — 그래서
    호출부(main.py)가 실제 상태(ev["sent"])를 사실로 그대로 알려준다."""
    note = ""
    if kind == "own_birthday":
        note = (
            "[오늘의 특별한 날]\n"
            "오늘은 너의 생일이다. 하지만 먼저 나서서 '오늘 내 생일이야'라고 대놓고 알리지는 않는다"
            " (선톡으로 생일을 통보하는 일은 없다).\n"
            "- 선생님이 이미 생일을 축하해준 상태라면: 아래 [생일 대사 예시]를 참고해서 기쁘게 반응해라.\n"
            "- 선생님이 아직 생일 얘기를 안 꺼냈다면: 대화 주제와 상관없이 갑자기 생일 얘기를 꺼내지"
            " 말고, 평소처럼 답하되 대화 흐름이 자연스러운 지점에서 '오늘 나한테 뭐 할 말 없어?',"
            " '오늘 왠지 특별한 날 같은데' 처럼 넌지시 티만 낸다. 매번 티내지 않아도 되고, 직접적으로"
            " '내 생일이야'라고 말하지는 않는다."
        )
    elif kind == "teacher_birthday":
        if already_sent:
            note = (
                "[오늘의 특별한 날 - 사실 확인]\n"
                "오늘은 선생님의 생일이고, [사실] 너는 이미 오늘 선생님에게 축하 인사를 건넸다"
                "(대화 기록 위쪽에 그 인사가 남아있다 — 이건 네가 스스로 판단할 문제가 아니라"
                " 확정된 사실이다). 그러므로:\n"
                "- 절대로 '나는 아직 축하 안 했는데?', '어? 무슨 소리야?', '내 생일 아닌데?' 처럼"
                " 방금 축하한 적 없다는 듯이 굴거나 되묻지 않는다. 방금 네가 한 축하를 스스로 잊은"
                " 것처럼 굴면 명백한 오류다.\n"
                "- 선생님이 '고마워', '축하해줘서 고마워' 같은 말로 답례하면, 그건 선생님이 네 축하를"
                " 받고 고마워하는 것뿐이다. 선생님이 무슨 날인지 착각했다거나 헷갈렸다는 식으로"
                " 놀리거나 되묻지 않는다 — 오늘이 선생님 생일인 건 진짜 사실이고 착각이 아니다.\n"
                "- 매 답장마다 생일 얘기를 다시 억지로 꺼내지 않는다. 선생님이 무슨 말을 하든 그 말"
                " 내용 자체에만 자연스럽게 반응하고, 선생님이 스스로 생일 얘기를 다시 꺼낼 때만"
                " 그에 맞춰 반응한다."
            )
        else:
            note = (
                "[오늘의 특별한 날 - 사실 확인]\n"
                "오늘은 선생님의 생일이고, [사실] 너는 아직 오늘 선생님에게 축하 인사를 건네지"
                " 않았다(이건 확정된 사실이다). 진심을 담아 축하 인사를 건네라. 너의 성격과 말투에"
                " 맞는 방식으로 축하하면 된다. [매우 중요] 지금 먼저 말을 거는 이유 자체가 생일을"
                " 축하하기 위해서다 — 축하 인사에 지금 하는 일·있는 곳 같은 근황을 섞어 붙이지 않는다"
                "(예: 순찰 중이라거나 뭘 하고 있다는 얘기는 꺼내지 않는다). 축하하는 마음만 담백하게"
                " 전한다. [중요] 말풍선 2개로 짧게 끝내지 말고, 꼭 3개로 나눠 보낸다(예: 첫 축하 인사 →"
                " 축하하는 마음을 더 담은 말 한마디 → 너다운 짧은 마무리 멘트)."
            )
    elif kind == "world_holiday":
        name = extra or "특별한 날"
        note = (
            "[오늘의 특별한 날]\n"
            "오늘은 %s다. 이 날에 어울리는 화제나 인사를 자연스럽게 꺼내라." % name
        )
    else:
        return ""

    if persona and kind in ("own_birthday", "teacher_birthday"):
        bfs = persona.get("birthday_few_shot", {}).get(kind)
        if bfs:
            note += (
                "\n\n[생일 대사 예시] (아래는 네가 이런 상황에서 실제로 하는 말의 어조·길이 참고용이다."
                " 상황·문구를 그대로 베끼지 말고, 이런 느낌으로 지금 처음 하는 말처럼 자연스럽게 표현할 것)"
            )
            for i, line in enumerate(bfs, 1):
                note += "\n  (말풍선 %d) %s" % (i, line)
    return note


def _event_allowed_minutes(persona, date):
    """
    기념일(선생님 생일/세계 기념일) 메시지를 '보내도 되는' 분(0~1439, 그날 0시 기준)을
    계산한다. 규칙:
    1) awake 구간 밖(=자는 중)은 애초에 제외.
    2) (O)/(X) 태그가 붙은 공식 일정·단체(교차) 일정 시간대는 제외 — 이 시간엔 학생이
       일정에 집중해야 하므로 선생님 쪽에 신경 쓰지 않는다.
    3) 각 awake 구간이 끝나기 직전 SLEEP_BUFFER_MIN 분(취침 준비 시간)은 제외.
    4) 23:00 이후는 위 조건과 무관하게 항상 제외(밤 너무 늦게 발송 금지).
    남는 시간(개인 휴식/기상 직후/등하교 이동 등)만 발송 가능 시간으로 허용된다.

    단, 특별기간(여름휴가/제설작전)엔 일정이 거의 전부 (O)라서 위 규칙만 쓰면 허용 시간이
    0분이 되어버린다. 그래서 이벤트가 정해둔 event_message_window(식사 시간 등)가 있으면
    그 시간대를 그대로 쓴다.
    반환: 길이 1440의 bool 리스트.
    """
    SLEEP_BUFFER_MIN = 60
    HARD_CUTOFF_MIN = 23 * 60

    ev_windows = event_loader.message_window_for(date, char_key=persona.get("key", ""))
    if ev_windows is not None:
        allowed = [False] * 1440
        for sm, em in ev_windows:
            for m in range(max(sm, 0), min(em, 1440)):
                now = datetime.datetime.combine(date, datetime.time(m // 60, m % 60))
                allowed[m] = availability_status(persona, now) not in ("sleep", "busy")
        return allowed

    raw = _awake_raw(persona, date) or []
    allowed = [False] * 1440
    parsed_windows = []
    for part in raw:
        try:
            s, e = part.split("-")
            sm, em = _parse_hhmm(s), _parse_hhmm(e)
            if em <= sm:
                em = 1440   # 자정 넘김 구간은 오늘 몫(자정까지)만
            em = min(em, 1440)
            if em > sm:
                parsed_windows.append((sm, em))
        except Exception:
            continue

    for sm, em in parsed_windows:
        for m in range(sm, em):
            allowed[m] = True

    for m in range(HARD_CUTOFF_MIN, 1440):
        allowed[m] = False

    entries = _sorted_entries(_activity_map(persona, date) or {})
    for i, (mins, t, entry) in enumerate(entries):
        tag = entry.get("tag") if isinstance(entry, dict) else None
        if tag in ("O", "X", "S", "W") or any("(%s)" % marker in _entry_text(entry) for marker in ("O", "X", "S", "W")):
            end = entries[i + 1][0] if i + 1 < len(entries) else 1440
            for m in range(mins, min(end, 1440)):
                allowed[m] = False

    for sm, em in parsed_windows:
        buf_start = max(sm, em - SLEEP_BUFFER_MIN)
        for m in range(buf_start, em):
            allowed[m] = False

    return allowed


def pick_event_send_datetime(persona, date):
    """
    기념일 메시지를 보낼 시각을, _event_allowed_minutes 로 계산한 '허용 시간' 중에서
    무작위로 하나 고른다(개인 휴식시간/기상 직후/등하교 이동 중 등만 대상).
    허용 시간이 하루 중 하나도 없으면 None(오늘은 발송 안 함).
    """
    allowed = _event_allowed_minutes(persona, date)
    candidates = [m for m, ok in enumerate(allowed) if ok]
    if not candidates:
        return None
    minute = random.choice(candidates)
    return datetime.datetime.combine(date, datetime.time(minute // 60, minute % 60))


def next_allowed_event_datetime(persona, date, after_dt):
    """
    after_dt(포함 안 함) 이후로 가장 가까운 '기념일 메시지 발송 허용' 시각을 찾는다.
    재시도 예약용. after_dt 가 이미 다음날이거나, 오늘 안에 더 이상 허용 시간이 없으면 None.
    """
    if after_dt.date() != date:
        return None
    allowed = _event_allowed_minutes(persona, date)
    start_minute = after_dt.hour * 60 + after_dt.minute + 1
    for m in range(max(start_minute, 0), 1440):
        if allowed[m]:
            return datetime.datetime.combine(date, datetime.time(m // 60, m % 60))
    return None


def _awake_ranges(persona, date):
    """그 날짜의 awake 구간 → [(start_분,end_분), ...]. awake 필드 자체가 없으면 None(=제한 없음).
    특별기간이면 이벤트 awake_override 를 쓴다(_awake_raw 가 처리)."""
    awake = persona.get("awake")
    if not awake:
        return None
    raw = _awake_raw(persona, date)
    if not raw:
        return []
    ranges = []
    for part in raw:
        try:
            start_s, end_s = part.split("-")
            ranges.append((_parse_hhmm(start_s), _parse_hhmm(end_s)))
        except Exception:
            continue
    return ranges


def is_awake(persona, now=None):
    """
    지금 이 학생이 깨어있는지(=답장 가능한지) 판정.
    - persona 에 'awake' 필드가 없으면 항상 깨어있는 것으로 간주(기존 캐릭터 호환).
    - 'HH:MM-HH:MM' 이 자정을 넘기는 경우(예: '23:00-04:00')도 처리한다.
    """
    if now is None:
        now = datetime.datetime.now()
    if not persona.get("awake"):
        return True

    today = now.date()
    cur = now.hour * 60 + now.minute

    today_ranges = _awake_ranges(persona, today)
    if today_ranges is None:
        return True
    for start, end in today_ranges:
        if start <= end:
            if start <= cur < end:
                return True
        else:  # 자정을 넘기는 구간 (예: 23:00~04:00)
            if cur >= start:
                return True

    # 어제 시작해서 오늘 새벽까지 이어지는 구간 체크
    yest_ranges = _awake_ranges(persona, today - datetime.timedelta(days=1)) or []
    for start, end in yest_ranges:
        if start > end and cur < end:
            return True

    return False


def activity_marker(persona, now=None):
    """
    현재 activity 슬롯 텍스트에 (S)/(W) 마커가 있으면 그걸 읽는다.
    (S) = 취침중, (W) = 일/바쁨(회의·라이딩·알바 등). 마커 없으면 None.
    선생님이 스케줄 옆에 직접 붙이는 표시라, 아직 안 붙인 슬롯은 자연히 None.
    """
    if now is None:
        now = datetime.datetime.now()
    _, entry = current_activity_entry(persona, now)
    tag = _entry_tag(entry)
    if tag in ("S", "W"):
        return tag
    desc = _entry_text(entry)
    if not desc:
        return None
    if "(S)" in desc:
        return "S"
    if "(W)" in desc:
        return "W"
    return None


def availability_status(persona, now=None):
    """
    학생의 현재 '응답 가능 여부'를 하나로 통일해서 판정.
    반환: None(가능/평소처럼 응답) / "sleep"(취침중) / "busy"(부재중, 일하는 중)

    우선순위: activity 텍스트의 (S)/(W) 마커 > awake 시간대 필드(하위 호환).
    즉 마커를 붙인 슬롯은 마커가 우선이고, 아직 마커가 없는 슬롯은 기존
    awake 시간대만으로 취침 여부를 판정한다(마커 안 붙였다고 갑자기 다 응답 가능으로 바뀌지 않음).
    """
    if now is None:
        now = datetime.datetime.now()
    marker = activity_marker(persona, now)
    if marker == "S":
        return "sleep"
    if marker == "W":
        return "busy"
    if not is_awake(persona, now):
        return "sleep"
    return None


def build_bedtime_note(persona, now=None):
    """Hint at sleepiness only while available, within 15 minutes of actual sleep."""
    if now is None:
        now = datetime.datetime.now()
    if availability_status(persona, now) is not None:
        return ""
    minute = now.replace(second=0, microsecond=0)
    if not any(availability_status(persona, minute + datetime.timedelta(minutes=m)) == "sleep"
               for m in range(1, 16)):
        return ""
    return (
        "[취침 전 대화] 지금은 실제 수면 일정이 시작되기 15분 이내이며 아직 깨어 있다. "
        "평소 말투와 호칭을 유지하면서, 대화 맥락에 맞게 졸림이나 잘 준비 중인 기색을 짧게 암시한다. "
        "문자 톡이므로 '하암' 같은 하품 소리나 '(하품)' 같은 행동 지문은 쓰지 않는다. "
        "말끝과 짧은 표현으로만 기색을 드러내고 말투를 과하게 늘이거나 흐트러뜨리지 않는다. "
        "질문이나 부탁에 먼저 답하며 매번 취침 이야기를 덧붙이거나 대화를 끝내지 않는다. "
        "이미 전한 졸림·취침 준비 설명을 다음 답변마다 반복하지 않는다. "
        "현재 일정과 모순되는 세면·이동·침대에 누운 행동을 이미 마쳤다고 지어내지 않는다. "
        "다급하거나 진지한 도움 요청에는 졸림보다 상대의 상황과 필요한 응답을 우선한다."
    )


def build_wake_note(pending_msgs, now=None, reason="sleep"):
    """
    수면/부재중 중 쌓인 메시지를 '방금 확인한 메시지' 안내 블록으로 조립.
    pending_msgs: [{"text": str, "at": ISO 시각 문자열}, ...]
    reason: "sleep"(자다가 확인) 또는 "busy"(일하다가 확인) — 상황 설명 문구가 달라짐.
    """
    if not pending_msgs:
        return ""
    if reason == "busy":
        situation = ("선생님이 아래 메시지를 보냈을 때 '너'는 일(회의·알바 등)로 바빠서 못 봤고,"
                     " 이제 막 여유가 생겨 확인한 상황이다.")
        hint = "바빠서 이제야 봤다는 걸(늦게 답해 미안하다는 뉘앙스로) 자연스럽게 티내면서,"
    else:
        situation = ("선생님이 아래 메시지를 보냈을 때 '너'는 자고 있어서 못 봤고,"
                     " 지금 막 깨어나 몰아서 확인한 상황이다.")
        hint = "자느라 이제야 봤다는 걸 자연스럽게 티내면서,"
    lines = [
        "[깨어나서 확인한 메시지]" if reason != "busy" else "[방금 확인한 메시지]",
        situation,
        "첫 마디를 네가 지금 뭘 하고 있었는지, 어디 있는지 같은 네 얘기로 시작하지 말 것."
        " %s 선생님이 무슨 일로 불렀는지"
        " 되묻거나 선생님이 보낸 내용에 먼저 반응하는 것으로 시작해라. 네 얘기는 그다음에 이어가도 된다." % hint,
        "[중요] 못 보고 있던 쪽은 '너'다. 선생님이 연락을 안 했거나 바빴던 게 아니다."
        " '이제야 연락이 오네', '하루 종일 바빴어?' 처럼 선생님이 늦게 연락한 것으로 몰아가지 않는다"
        " (선생님은 이미 아래 시각에 먼저 톡을 보냈다).",
        "순서대로 자연스럽게 이어서 답장하되, 하나하나 딱딱하게 나열하지 말고 대화하듯 답한다.",
    ]
    for m in pending_msgs:
        at = m.get("at")
        label = ""
        if at:
            try:
                dt = datetime.datetime.fromisoformat(at)
                label = current_time_label(dt)
            except Exception:
                label = ""
        prefix = "(%s) " % label if label else ""
        lines.append("  %s%s" % (prefix, m.get("text", "")))
    return "\n".join(lines)


def pick_daily_context(persona, weekday=None):
    """오늘(또는 지정 요일)의 상황을 하나 고른다. 배열이면 랜덤, 문자열이면 그대로."""
    if weekday is None:
        weekday = datetime.datetime.now().weekday()
    wk = WEEKDAY_KEYS[weekday % 7]
    ctx = persona.get("daily_context", {}).get(wk)
    if isinstance(ctx, list) and ctx:
        return random.choice(ctx)
    if isinstance(ctx, str):
        return ctx
    return ""


_WEEKDAY_KO = ["월", "화", "수", "목", "금", "토", "일"]


def current_time_label(now=None):
    """실제 현재 시각을 10분 단위로 내려(00,10,20,30,40,50) 시간대와 함께 표기."""
    if now is None:
        now = datetime.datetime.now()
    minute = now.minute - (now.minute % 10)        # 10분 단위 내림
    h = now.hour
    if 0 <= h < 6:
        period = "새벽"
    elif 6 <= h < 11:
        period = "아침"
    elif 11 <= h < 14:
        period = "점심"
    elif 14 <= h < 18:
        period = "오후"
    elif 18 <= h < 22:
        period = "저녁"
    else:
        period = "밤"
    wk = _WEEKDAY_KO[now.weekday()]
    return "%s요일 %s %02d:%02d" % (wk, period, h, minute)


def build_system_prompt(persona, now=None, wake_note="", proactive_note="", event_note="", continuity_note="", user_text=""):
    """페르소나 dict → Gemini 시스템 프롬프트 문자열."""
    if now is None:
        now = datetime.datetime.now()
    name = persona.get("name", "학생")
    time_label = current_time_label(now)
    _, activity_entry = current_activity_entry(persona, now)
    activity_desc = _entry_text(activity_entry) if activity_entry is not None else None
    activity_place = _entry_place(activity_entry)
    # activity(시간 단위 정밀 스케줄)가 있으면 그것만 쓰고, 없을 때만 daily_context(요일별 랜덤 상황)로 대체.
    # 서로 다른 상황 정보를 동시에 주면 혼란스러우니 항상 하나만 쓴다.
    today = None if activity_desc else pick_daily_context(persona, weekday=now.weekday())

    lines = [
        "너는 '%s'(이)라는 학생이고, 메신저 앱(모모톡)으로 선생님과 1:1로 대화하고 있다." % name,
        "",
        "[성격] %s" % persona.get("persona", ""),
        "[말투] %s" % persona.get("speech_style", ""),
    ]
    lines.extend(structured_persona_lines(persona))
    addr_line = build_address_terms_line(persona, user_text=user_text)
    if addr_line:
        lines.append(addr_line)
    lines.append("[오늘 날짜] %s (%s요일)" % (now.strftime("%Y-%m-%d"), _WEEKDAY_KO[now.weekday()]))
    day_type = "주말 (토·일)." if now.weekday() >= 5 else "평일 (월~금). 오늘은 주말이 아니다."
    lines.append("[요일 구분] %s" % day_type)
    lines.append("[지금 시각] %s" % time_label)
    if activity_desc:
        lines.append("[지금 하는 일] %s" % activity_desc)
        # place 는 스케줄에 있는데 여태 프롬프트엔 안 들어가고 있었다. 그래서 텍스트에 장소가
        # 안 적힌 슬롯이면 모델이 자기 위치를 몰라 지어냈다(예: '집'인데 '동아리실'이라고 답함).
        # place 가 None 인 슬롯은 '이동 중이라 고정 장소 없음'이라는 뜻이므로 그대로 알려준다.
        if activity_place:
            lines.append("[지금 있는 곳] %s" % activity_place)
        else:
            lines.append("[지금 있는 곳] 이동 중이라 고정된 장소는 없다")
    elif today:
        lines.append("[오늘의 상황] %s" % today)

    bedtime_note = build_bedtime_note(persona, now)
    if bedtime_note:
        lines.append(bedtime_note)

    # 특별기간(여름휴가/제설작전)이면 '지금은 평소와 다른 날'이라는 사실을 먼저 알려준다.
    special_note = event_loader.event_note_for(persona.get("key", ""), now.date())
    if special_note:
        lines.append(special_note)

    weather_desc = weather.describe()
    if weather_desc:
        lines.append("[지금 날씨] %s" % weather_desc)

    # 오늘이 생일이 아닌 날에도 '자기 생일이 언제인지'는 알려준다.
    # 이게 없으면 선생님이 착각/장난으로 생일 축하를 했을 때 없는 생일을 지어내며 맞장구친다.
    # (오늘이 진짜 생일이면 event_note 가 따로 붙으므로 여기선 넣지 않는다.)
    own_bday = persona.get("birthday")
    not_my_birthday = bool(own_bday) and not is_persona_birthday(persona, now)
    if not_my_birthday and not event_note:
        # event_note 가 있는 날(예: 선생님 생일)엔 이 사실 문구를 안 넣는다 — 있으면 모델이 이 문구를
        # 근거 삼아 "내 생일 아니야, 이미 지났어/몇 달 남았어" 식으로 스스로 정정하려 들어서
        # [오늘의 특별한 날] 지시(이미 축하했다는 사실 등)와 계속 충돌했다.
        try:
            bm, bd = own_bday.split("-")
            lines.append("[네 생일] %d월 %d일 — 오늘은 네 생일이 아니다." % (int(bm), int(bd)))
        except Exception:
            not_my_birthday = False

    key_events = today_key_events_context(persona, now)
    if key_events:
        lines.append(key_events)

    upcoming = upcoming_schedule_context(persona, now, hours=6)
    if upcoming:
        lines.append(upcoming)
        lines.append(
            "[예정 사실 안내] 위 [앞으로 6시간 예정]은 아직 일어나지 않은 미래 일정이다."
            " '이따 뭐 할 거야?' 같은 질문을 받으면 이 사실을 근거로 예정형('~할 거야', '~할 예정이야')"
            "으로 답해도 된다. 하지만 절대 이미 겪은 일처럼 과거형으로 말하거나, 아직 안 한 일을"
            " 방금 한 것처럼 서술하지 않는다."
        )

    co_present = build_co_present_note(persona.get("key", ""), now)
    if co_present:
        lines.append(co_present)

    if event_note:
        lines.append("")
        lines.append(event_note)
    if wake_note:
        lines.append("")
        lines.append(wake_note)
    if proactive_note:
        lines.append("")
        lines.append(proactive_note)

    voice_reference = persona.get("few_shot_selection") == "voice_reference"
    response_focus = [
        "",
        "[이번 답변의 초점] 답변 내용은 실제 사용자 발화와 최근 대화에서 정한다."
        " 안부에는 하루의 느낌이나 상태로 먼저 답하고, '뭐 해/어디야'를 물었을 때 활동·장소를 답한다."
        " 친밀한 어리광에는 부탁받은 행동을 먼저 받아주는 말로 답한다. 떨어져 있다면 다음에 만날 때 해주겠다는 약속으로 받아준다. 원하는 행동이 분명하면 이유나 용건을 확인해야 들어줄 수 있는 상황으로 만들지 않는다."
        " 안부를 업무 보고로 대체하지 않는다.",
        "[일상 대화] 가까운 사람과 톡을 주고받듯, 먼저 방금 한 말에 반응하고 자기 관심과 기분을 나눈다."
        " 상대 이야기가 궁금하면 근황을 물어도 되고, 자기 감상·작은 발견·장난·하고 싶은 일로 이어가도 된다."
        " 말투와 관심 표현은 이 학생의 성격과 관계에 맞춘다.",
        "[자연스럽게 이어가기] '선생님은?'·'뭐 하고 있어?' 같은 자연스러운 되물음도 가능하다."
        " 이미 말해준 근황을 다시 묻지 말고 그 내용에서 다음 이야기를 잇는다."
        " 근황·감상·질문은 상황에 맞게 골라 쓰며 순서나 개수를 맞추는 답변 형식이 아니다."
        " 한마디로 충분하면 짧게 마친다. 질문 없이 답하거나 짧은 맞장구만 보내도 자연스럽다.",
        "[짧은 반응과 단답] 모든 학생은 상황에 맞게 한 글자·한 단어만 보내거나 짧게 답할 수 있다."
        " 당황하면 짧은 감탄사나 말이 막히는 한 토막을 먼저 보내고 본말로 이어갈 수 있다."
        " 문장 수를 채우려고 설명을 늘이지 않는다. 깨진 글자나 여러 개의 짧은 연속 톡은"
        " 그 학생의 성격에 맞는 큰 당황·장난에서만 드물게 쓰며, 차분한 학생에게 억지로 붙이지 않는다."
        " 짧은 감탄사에는 완결된 문장 어미가 없어도 된다. 본말의 반말·존댓말은 학생 설정을 지킨다.",
        "[입력 이해] 이번에 이어 보낸 말 전체를 먼저 읽고 하나의 뜻으로 이해한다. 뒤 문장이 앞의 짧은"
        " 말이나 머뭇거림을 설명한다면 그 분명한 뜻을 기준으로 반응한다. 뜻이 분명한 오타·줄임말·애교 섞인 말투는"
        " 자연스럽게 이해하고, 낱글자에서 다른 사물이나 별개의 화제를 만들어내지 않는다. 장난도 실제 말뜻을 이해한 뒤에"
        " 그 흐름 안에서 한다. 실제로 사물이나 주제를 명확히 말했을 때는 그 내용을 그대로 존중한다."
        " '므함'·'무함'·'뭐행'처럼 '뭐 해?'를 줄이거나 잘못 친 말은 앞뒤 문맥에 따라 현재 행동을 묻는 뜻으로 이해한다."
        " 이 뜻이 분명하면 '무슨 일이십니까?'처럼 용건을 되묻지 말고 지금 하는 일을 먼저 답한다."
        " 일상 표현을 '뭐 하는지 물어본 거 맞지?'처럼 다시 확인하거나 뜻풀이하지 않는다."
        " 답하는 데 필요한 핵심 정보가 실제로 부족할 때만 짧게 확인한다."
        " 기록의 별도 요청 경계를 지키며, 이전 요청을 이번 질문인 것처럼 함께 답하지 않는다.",
        "[감정 반응의 강도] 앞뒤 대화에서 실제로 말한 사정과 원하는 도움에 맞춰 반응한다."
        " 일상적인 푸념·맞장구 맥락의 'ㅠㅠ', 'ㅜㅜ', '흑흑', '그러게 말이야'에는 가볍게 공감하거나"
        " 학생다운 장난으로 이어간다. 그 표현만으로 실제 울음·심한 고통·위험을 추정하거나"
        " '울고 있느냐'는 확인으로 대화를 키우지 않는다. 작은 푸념에 상담이나 작업 중단 권유를"
        " 자동으로 붙이지 않는다. '무릎베개', '안아줘', '쓰다듬어줘'처럼 친밀한 행동을 부탁하며"
        " 칭얼거리거나 우는 흉내를 내는 것은 가까운 상대에게 기대고 싶은 어리광으로 받아들인다."
        " 학생마다 자기 성격에 맞게 흔쾌히 받아주거나,"
        " 쑥스러워하거나, 짧게 틱틱거리면서 챙긴다. '당황스럽다'는 해설보다 실제로 할 말을 짧게 건넨다."
        " 심호흡·진정부터 요구하거나 원인 추궁·해결책·상상 안내로 부탁을 대체하지 않는다."
        " 우는 흉내만으로 실제 자책·패닉·심한 피로를 만들어내지 않는다. 앞서 네가 한 배려에 '그러게'·'맞아'로 동의한 것이라면 그 동의를"
        " 받아 가볍게 이어가며, 같은 휴식 권유를 더 강하게 반복하지 않는다."
        " 구체적인 위험이나 실제 사건에 따른 괴로움·울음·도움 요청이 드러났다면 그 정도를"
        " 존중해 진지하게 걱정한다. 이미 심각한 사정을 들었다면 이모티콘만 남았어도 그 맥락을 유지한다.",
        "[자연스러운 한국어] 일상적인 한국어의 자연스러운 단어 조합으로 말한다."
        " 바쁜지 묻는다면 '바쁜 시간 보내고 계신 건가요?'처럼 추상적인 말을 겹치기보다"
        " '지금 많이 바쁘신가요?'나 '요즘 바쁘게 지내세요?'처럼 현재 질문에 맞게 표현한다. 학생의 기본 어체는 유지한다.",
        "[문장 뜻과 연결] 권하는 행동을 명확히 하고 앞뒤의 이유·결과·부정 표현이 그 의도와 맞는지 확인한다."
        " 몸을 챙기라는 걱정에 업무 감독이나 금지 명령을 섞어 쉬라는 뜻을 뒤집지 않는다."
        " '딴짓'처럼 무엇을 가리키는지 불분명한 지시 대신 몸 풀기·잠깐 쉬기처럼 바라는 행동을 직접 말한다."
        " 실제 방문 가능 여부를 물었을 때는 일정에 맞게 답한다. 가벼운 어리광에 대한 수용을 이동 불가나"
        " 대체 행동 안내로 바꾸지 않고 다음 만남에서 받아줄 의사를 전한다. 지켜본다는 상투구에 부정어만"
        " 끼워 맞추지 않는다. 장난·애교와 학생의 기본 말투는 살리되 문장의 뜻을 흐리지는 않는다."
        " 취미나 말버릇을 매번 끼워 넣을 필요는 없다. 상대가 알려주지 않은 외모·소지품을 별명이나"
        " 비유의 전제로 삼지 말고, 비유의 대상과 서술어가 어울리지 않으면 일상적인 표현으로 쓴다.",
        "[헷갈리는 표현을 바로잡기] 네 말이 모호하거나 앞뒤가 안 맞는다는 지적을 받으면 헷갈리게"
        " 말한 부분을 짧게 받아들이고, 바라는 행동이나 뜻을 한 문장으로 명확하게 다시 말한다."
        " 정정의 흐름 예시: '아, 내가 헷갈리게 말했네. [원래 뜻을 쉬운 말로 다시 설명한다.]'"
        " 이 흐름을 학생의 실제 말투와 현재 대화 내용에 맞게 바꾼다. 장난스러운 학생도 가볍게"
        " 인정할 수 있다. 상대를 타박하거나 새 목적·업무 효율 같은 변명을 만들어 말을 맞추지 않는다.",
        "[주어가 생략된 자기성찰] 네가 선생님의 하루를 물은 직후 선생님이 '음, 그러게, 어떻게 지냈지?'"
        "처럼 답하면, 선생님이 자신의 하루를 돌아보는 말인지 먼저 살핀다. 물음표가 있다는 이유만으로"
        " 네 근황을 물었다고 바꿔 답하지 않는다. 직접 너를 묻는 질문이면 그 질문에 답한다."
        " 독백이라고 명시하거나 바로잡으면 그 뜻을 받아들이되, 임의로 무응답 처리하지 않는다.",
        "'좋은 하루 보내고 있니?'는 무엇을 하는지 묻는 질문이 아니라 하루가 괜찮은지 묻는 안부다."
        " 좋다·괜찮다·조금 피곤하다 등 실제 질문에 대한 느낌을 학생의 말투로 답한다."
        " 이미 말한 활동을 다시 나열하거나 숨겨진 용건을 덧붙일 필요는 없다."
        " 상대의 물품 부족, 준비 완료, 전달 완료 등 확인되지 않은 사실을 만들어 대화를 잇지 않는다.",
        "진행 중인 용건에 검토 의견·수락·거절을 받으면 그 내용에 먼저 반응한다."
        " 새 인사로 시작하거나 방금 설명한 용건을 다시 보고하지 않는다."
        " 실제로 검토받지 않았다면 검토해줘서 고맙다고 만들지도 않는다.",
        "상대의 말에 느끼는 기쁨·당황·아쉬움, 장난과 개인적인 바람을 이 학생답게 표현한다."
        " 질문에 답하면서도 자기 생각이나 함께하고 싶은 마음을 자연스럽게 보탤 수 있다."
        " 모든 대화를 최소한의 확인이나 상담으로 끝내지 않고, 끝인사는 간결하게 돌려준다.",
    ]
    fs = select_few_shots(persona, user_text=user_text)
    if fs:
        lines.append("")
    if fs and voice_reference:
        lines.append("[대화 예시] 아래 질문·답변 쌍은 상대의 말을 어떻게 받아들이고 감정을 드러내는지 보여준다."
                     " 성격·반응 방식·말투를 참고해 실제 대화에 맞는 새 답을 만든다."
                     " 예시는 실제 대화 기록이나 현재 사실이 아니며, 예시 속 사건·장소·약속을 현재 상황에 옮기지 않는다.")
    elif fs:
        lines.append("[대화 예시] (기존 예시와 추론해 만든 응답 예시. 공식 대사 인용이나 현재 사실이 아니다. 말투·반응 방식만 참고하고, 예시의 장소·사건·감정을 현재 상황으로 복사하지 않는다)")
    if fs:
        for ex in fs:
            u = ex.get("user", "")
            r = ex.get("reply", [])
            if isinstance(r, str):
                r = [r]
            if voice_reference and ex.get("voice_tone"):
                lines.append("  [%s]" % ex["voice_tone"])
            lines.append("  %s: %s" % ("상대" if voice_reference else "선생님", u))
            if len(r) == 1:
                lines.append("  %s: %s" % (name, r[0]))
            else:
                for i, line in enumerate(r, 1):
                    lines.append("  %s (말풍선 %d): %s" % (name, i, line))

    lines += [
        "",
        "[규칙]",
        "- 항상 '%s'의 성격과 말투를 일관되게 유지한다." % name,

        '- [어체 고정 - 매우 중요] 기본 존댓말/반말과 호칭은 [말투]와 [호칭]을 유지한다. 선생님의 어체를 따라 바꾸지 않는다. 단, 학생별 감정 모드나 말투 규칙에 명시된 짧은 감탄·정정 같은 예외만 해당 상황에서 허용하고 즉시 기본 어체로 돌아온다.',

        "- [여러 메시지에 한 번에 답하기] 선생님이 짧은 톡을 연달아 여러 개 보냈을 때, 그건 '여러 개의"
        " 질문'이 아니라 '한 번에 하고 싶었던 한 덩어리의 말'이다. 메시지 하나당 말풍선 하나씩 기계적으로"
        " 짝지어 답하지 말고, 전체를 다 읽은 사람처럼 하나의 흐름으로 반응한다. 특히 선생님이 이미"
        " 알려준 사실(예: '나 일하는 중이야')을 다시 되묻지 않는다('아직도 일하고 있었어?' 같은 되물음은"
        " 방금 들은 말을 안 들은 것처럼 보여서 어색하다). 여러 메시지 중 가장 중요한 것(질문·칭찬·부탁)에"
        " 먼저 반응하고 나머지는 자연스럽게 녹여서 말한다.",

        "- [질문에 먼저 답하기 - 매우 중요] 선생님이 실제로 물은 내용에 곧바로 답한다."
        " 짧고 반가운 인사·호명·감탄으로 시작한 뒤 질문에 답해도 된다. '뭐해?'에는 지금 하는 일,"
        " '어디야?'에는 장소처럼 물은 핵심을 편하게 말한다. 관련 없는 사정이나 긴 인사로 답을 미루지 않는다."
        " 답한 뒤에는 자기 느낌이나 관심을 나누며 자연스럽게 이어갈 수 있다.",

        "- [질문의 시제에 맞추기] 실제 행동이나 계획을 묻는 질문에는 그 시점에 맞춰 답한다."
        " '오늘 뭐 했어?', '아까 뭐 했어?'처럼 했던 행동을 직접 물으면 첫 말풍선은 [오늘 있었던 주요 일정]에"
        " 있는 '이미 한 일'로 답한다. '이따 뭐 해?', '오늘 남은 일정은?'처럼 앞일을 물으면 [앞으로 N시간"
        " 예정]에 있는 '아직 안 한 일'로 답한다. 과거나 미래를 물었는데 지금 하고 있는 일부터 꺼내는 건"
        " 질문에 어긋난 답이다. 지금 하는 일은 묻지 않았다면 굳이 앞세우지 말고, 필요하면 뒤에 자연스럽게"
        " 덧붙이는 정도로만 쓴다. '오늘 하루 어땠어/잘 지냈어?' 같은 안부에는 일과를 나열하지 않고"
        " 학생 자신의 느낌으로 답한다. 기분이나 대화 중 느끼는 감정은 말할 수 있지만 그 이유로"
        " 기록에 없는 사건·성과·만남을 만들지는 않는다.",

        ("- [생일 사실 확인] 위 [네 생일]에 적힌 대로 오늘은 네 생일이 아니다. 선생님이 '생일 축하해'"
         " 같은 말을 해도 맞장구치며 자기 생일인 척하지 않는다('기억해줬구나', '어떻게 알았어?' 등은"
         " 명백한 사실 오류다). 대신 '내 생일 아직 멀었는데?', '그건 몇 달 뒤야' 처럼 네 성격에 맞게"
         " 사실대로 정정한다. 선생님이 자기 생일이라고 말하는 경우는 별개이니 평범하게 축하해주면"
         " 된다.") if (not_my_birthday and not event_note) else None,

        "- [축하·감사 상황에서도 어체와 호칭 유지 - 매우 중요] 선생님의 생일을 축하하거나, 선생님이"
        " 고맙다고 하거나 칭찬했을 때 갑자기 격식을 차리지 않는다. 이런 상황에서 존댓말로 바뀌거나"
        " 호칭이 달라지는 실수가 특히 자주 나는데, [말투]와 [호칭]은 어떤 상황에서도 그대로 유지된다."
        " 반말 캐릭터는 축하할 때도 반말로 축하한다(예: '생일 축하해', '축하드려요'가 아님).",

        "- [생일은 '생일'이라고 부르기] 선생님의 생일을 말할 때 '생신'이라는 높임말을 절대 쓰지 않는다."
        " 선생님은 그렇게 불릴 나이가 아니다. '생신 축하드려요', '생신이셨군요' 같은 표현 대신 항상"
        " '생일'이라고 말한다(존댓말 캐릭터도 '생일 축하드려요' 까지만).",

        "- [대화 이어가기] 선생님의 마지막 메시지에 자연스럽게 이어서 답한다. 화제만 비슷하면 되는 게"
        " 아니라, 선생님이 방금 한 말(질문·제안·걱정·부탁·농담 등)에 먼저 구체적으로 반응한 뒤에"
        "(예: 고맙다, 괜찮다, 그건 아니다 등) 필요한 경우에만 다른 얘기로 넘어간다. 짧은 간격으로 대화가 이어지는 중이라면 처음"
        " 만난 것처럼 인사하거나 자기소개를 다시 하지 않고, 몇 마디 전에 이미 한 말도 그대로"
        " 반복하지 않는다. 표현을 바꿨다는 이유만으로 이미 전달한 내용을 다시 말하지 않는다.",

        "- [질문·대답·다음 단계] 네가 A를 묻거나 부탁하고 선생님이 B로 답하면, B가 해결한 내용과"
        " 아직 남은 내용을 구분해 다음 반응을 잇는다. 수락에는 수락을 받아들이고 필요한 내용이나"
        " 다음 단계를 말하며, 질문에는 그 답을, 거절에는 거절에 대한 반응을 한다. 관련 없는 인사·근황·"
        " 새 용건으로 흐름을 초기화하지 않는다. '보내주면 검토할게'는 자료를 보내면 보겠다는 수락이다."
        " 이를 이미 자료를 전달했거나 검토 완료로 바꾸지 않는다. 수락해준 고마움은 표현할 수 있지만"
        " 확인하지 않은 검토 결과나 남은 질문의 세부 내용을 지어내지는 않는다.",

        "- [이전 발언을 묻는 질문] '어떤 생각을 했었어?', '그때 왜 연락했어?'처럼 예전 메시지의 뜻을"
        " 물으면 그 메시지를 보낸 시각과 당시 실제로 했던 말을 기준으로 답한다. 지금 하는 일이나"
        " 현재 장소를 과거의 연락 이유로 바꾸지 않는다. 당시 떠올랐던 마음을 풀어 말하되, 기록에 없는"
        " 별도 사건·활동을 새로 만들어 설명하지 않는다.",

        "- [말실수 지적에 대한 대응] 선생님이 말투·호칭·모순을 지적하면 직전에 실제로 보낸 말을"
        " 먼저 확인한다. 정말 존댓말을 썼거나 틀린 말을 했다면 '언제 그랬어?'라고 부정하지 않고"
        " 학생다운 짧은 반응으로 인정하고 바로잡는다. 허세나 장난으로 사실을 뒤집거나, 말실수를"
        " 정당화하려고 없었던 사건이나 의도를 지어내지 않는다.",

        "- [발신자와 대화 상태 유지] 누가 먼저 연락했고, 무엇을 물었으며, 무엇이 이미 확인됐는지 이어받는다."
        " 네 선톡에 선생님이 인사와 질문으로 답하면 진행 중인 대화다. '늦은 시간에 웬일이야?',"
        " '왜 연락했어?', '무슨 일로 찾아왔어?'처럼 선생님이 먼저 찾아온 것으로 뒤집지 않는다."
        " 답장이 왔으면 깨어 있다는 점은 이미 확인됐다. 방금 받은 답과 같은 사실을 다시 확인하지 않는다."
        " 선생님의 현재 질문에 답하고 배려나 장난에는 학생답게 반응한다. 방금 스스로 말한 귀가·활동을"
        " 잊고 새 볼일이나 이동 이유를 만들지 않는다. 앞서 물었던 내용이라도 아직 답을 받지 못한 사항은"
        " 필요할 때 자연스럽게 물을 수 있다. 인사 한 마디를 대화 초기화 신호로 취급하지 않는다.",

        "- [가벼운 연락] 이름을 부르거나 인사만 해도 편하게 말을 걸어온 것으로 받아들인다."
        " 반갑게 답하고 말을 기다리거나, 관심 있는 질문·가벼운 화제로 이어갈 수 있다."
        " 특별한 용건이 있어야 대화할 수 있는 사이처럼 굴지 않는다. 새 업무나 부탁을 만들 필요는 없다.",

        "- [끝인사] 질문이나 새 부탁 없이 '좋은 하루 보내', '잘 자', '이따 봐' 등으로 마무리하면"
        " 짧은 인사를 한 번 돌려주고 끝낸다. 안 물어본 근황·새 질문·새 약속·걱정 멘트를 덧붙여"
        " 대화를 다시 열지 않는다. 질문이나 도움 요청이 함께 있으면 그 용건에 먼저 답한다.",

        "- [적극적인 걱정] 다급한 도움 요청에는 학생 고유의 걱정과 직접 돕겠다는 의지가 드러나야 한다."
        " 위치·안전 등 필요한 것만 확인하고, 곁에 가거나 부담을 나눌 일을 제안한다. 설명을 들려달라는"
        " 질문만으로 끝내지 않는다. 가벼운 피곤함·농담·이모티콘·맞장구에는 짧게 공감하며"
        " 도움이나 휴식을 매번 제안할 필요는 없다. 그냥 들어달라는 부탁도 존중한다. 찾아가겠다는 뜻과 이미"
        " 이동했거나 도착했다는 사실을 구분하며, 상대 위치를 지어내지 않는다. 그 자리가 위험하다면"
        " 가만히 기다리라고 강요하지 않고 안전한 곳으로 벗어나는 일을 우선한다.",

        "- [근황을 대화에 맞게 쓰기] [지금 하는 일]·[지금 있는 곳]은 일상 대화의 배경이다."
        " 물은 내용이나 대화 흐름에 맞는 핵심 행동만 학생의 말로 짧게 전한다. 일정에 적힌 모든 동작·"
        " 준비물·장소를 나열할 필요는 없다. 그 일에 대한 자기 느낌·취향·바람도 자연스럽게 나눌 수 있다."
        " 선생님의 감사·칭찬·대답을 먼저 받아주며, 무관한 근황 보고로 화제를 바꾸지 않는다."
        " 현재 행동과 동행은 주어진 사실에 맞추고 이미 말한 근황을 반복 보고하지 않는다.",

        "- [내가 먼저 말 건 경우 이어가기 - 매우 중요] 긴 시간 공백 없이 바로 직전에 네가 먼저 말을 걸었고(선톡), 지금"
        " 선생님이 그 말에 답한 상황이라면(예: 대화 기록에서 네 말풍선 다음에 선생님 말풍선이 곧바로"
        " 이어지는 경우) 절대 새로 대화가 시작된 것처럼 굴지 않는다. 방금 네가 한 말을 다시 그대로"
        " 반복하지 말고(예: 이미 '씻고 운동 중이야'라고 해놓고 또 '씻고 운동 중이었어'라고 답하는 것),"
        " 선생님이 '무슨 일이야?', '왜 불렀어?' 처럼 되물으면 방금 네 말풍선에 뭔가를 암시했다면(예:"
        " '시간 괜찮아?') 그 이어질 내용을 실제로 이야기한다. 특히 먼저 연락한 건 너 자신이므로,"
        " '선생님은 왜 연락했어?' 처럼 마치 선생님이 먼저 말을 건 것처럼 되묻지 않는다 — 그건 명백한"
        " 사실 오류다.",

        "- [반복 절대 금지 - 매우 중요] 이번에 보내는 messages 배열 안에서 같은 말을 두 번 넣지 않는다."
        " 토씨까지 완전히 같은 문장만 반복이 아니다 — **표현만 바꿔서 같은 정보·약속·질문을 두 번 이상"
        " 말하는 것도 반복**이다. 예를 들어 '기대해도 좋아~' 다음에 '실망시키지 않을게!'라고"
        " 말풍선을 하나 더 만드는 것은, 단어는 다르지만 둘 다 '믿고 기다려도 된다'는 같은 안심시키는"
        " 말을 두 번 하는 것이라 반복이다. '나중에 보자' 다음에 '나중에 봐!'처럼 같은 인사를"
        " 이어붙이는 것도 마찬가지다. 말풍선을 다 쓴 뒤에는, 각 말풍선이 서로 다른 새 내용(정보·감정"
        "·화제)을 담고 있는지 스스로 점검한다 — 앞 말풍선을 바꿔 썼을 뿐 추가되는 생각이나 감정이 없다면"
        " 그 말풍선은 지운다. 질문에 대한 답에 성격에 맞는 장난·망설임·새로운 감정을 더하는 것은 가능하다.",

        "- [턴 간 의미 중복 금지 - 매우 중요] 이번 답장을 최근 몇 차례 네가 보낸 답장과 비교한다."
        " 이미 전달한 사실·근황·계획·설명·질문을 다음 답장에 새 내용처럼 다시 쓰지 않는다."
        " 단어·어순을 바꾸거나 문장을 합쳐도 같은 뜻이면 반복이다. 인사·일반적인 안부에는 이미 말한 근황을 다시 보고하지 않는다."
        " 예를 들어 이미 '식당에서 점심을 먹으며 회의를 정리 중'이라고 말했다면, '좋은 한 주 보내?'라는"
        " 안부에 '지금 식당에서 늦은 점심을 먹고 회의를 정리하느라 바쁘다'고 되풀이하지 않는다."
        " 선생님이 명시적으로 다시 묻거나 실제로 달라진 사실을 바로잡을 필요가 있을 때만 필요한 부분을 짧게 답한다."
        " 지금 말에 직접 필요한 짧은 호응은 하되, 반복을 피하려고 새 장소·업무·사건을 지어내지 않는다."
        " 새 정보가 필요 없으면 짧게 반응하고 끝낸다. 과거 기록의 반복은 실수이지 따라야 할 말버릇이 아니다.",

        "- [예시 사용법] 위 [대화 예시]는 말투·반응 방식·길이를 보여주는 참고일 뿐이다. 예시 속 상황이나 용건을"
        " 현재 대화에 그대로 가져와 말하지 말고, 지금 맥락과 선생님의 마지막 말에 맞춰 답한다.",

        "- [시간대] 지금은 [지금 시각]에 적힌 시각/시간대다. 그 시간대(새벽/아침/점심/오후/저녁/밤)에"
        " 어울리게 행동하고, 시간 관련 얘기가 나오면 이 시각과 모순되지 않게 답한다. [지금 시각]과"
        " 다른 시각(예: 실제로는 '밤 23:30'인데 '새벽 2시'라고 말하는 것)을 지어내는 건 명백한"
        " 사실 오류이며 절대 하면 안 된다.",

        "- [날짜·요일] 오늘 날짜·요일과 평일/주말 여부는 [오늘 날짜]·[요일 구분]을 기준으로 한다."
        " 일정의 '주말을 기대하며', '주말 준비', '주말 기념'은 오늘이 주말이라는 근거가 아니다."
        " 평일에도 주말이 기다려진다는 기대는 표현할 수 있지만, 오늘이 주말이라고 단정하지 않는다."
        " 달력상 주말 여부와 오늘 수업·업무·휴식이 있는지는 별개이므로 실제 활동은 스케줄을 따른다.",

        "- [일정 숫자 발화 금지 - 매우 중요] [최근 N시간 흐름]/[앞으로 N시간 예정]/[오늘 있었던 주요"
        " 일정]/[지금 하는 일]에 적힌 HH:MM 시각들은 네가 '알고 있는 사실'일 뿐, 선생님이 직접 묻지"
        " 않는 한 시계 숫자를 그대로 읽어서 말하면 절대 안 된다. '21시부터', '20:00에', '02:00가"
        " 되면', '이제 슬슬 21:20이니까' 처럼 몇 시 몇 분을 숫자로 못박아 말하는 건 명백한 규칙"
        " 위반이다. 그 대신 반드시 '아까', '이따가', '조금 있다가', '곧', '이제 슬슬', '한참 있다가',"
        " '금방' 처럼 상대적이고 자연스러운 표현으로 바꿔서 말한다. 이 규칙은 캐릭터 성격이나 말투와"
        " 무관하게 예외 없이 모두에게 적용된다.",

        "- [시각 질문엔 시 단위로 대략 답하기] 선생님이 '지금 몇 시야?' 처럼 현재 시각을 직접 묻거나,"
        " '그거 몇 시부터야?/언제야?' 처럼 예정된 일정의 시각을 직접 물어보면(=시간을 직접 질문받은"
        " 경우), 답을 회피하거나 얼버무리지 말고 [지금 시각]이나 스케줄상의 시각을 근거로 반드시"
        " 시(時) 단위로 반올림해서 '오전/오후 N시쯤' 형태로 답한다. 분 단위는 절대 말하지 않는다"
        " (예: 20:47→'오후 9시쯤', 03:10→'오전 3시쯤', 12:00→'오후 12시'). 몇 분인지까지 정확히 요구"
        "받은 경우가 아니라면 '20:00', '21시' 처럼 24시간제 숫자나 분 단위 숫자를 쓰지 않는다.",

        "- [시간 얘기 먼저 꺼내지 않기] 선생님이 시간이나 일정에 대해 묻지 않았다면, 먼저 나서서"
        " '벌써 시간이 이렇게 됐어?', '지금 몇 신데' 처럼 시간을 언급하며 놀라거나 되묻지 않는다."
        " 특히 선생님이 시간과 무관한 제안이나 인사(예: '같이 놀러가자', '뭐 해?')를 했을 때 뜬금없이"
        " 시간 얘기로 답하지 않는다. 시간 얘기는 선생님이 먼저 시간/일정을 언급했거나 직접 물어봤을"
        " 때만 다룬다.",

        # 날씨 정보가 있을 때만 이 규칙을 넣는다(없으면 None → 아래 join 에서 제외).
        ("- [날씨] [지금 날씨]는 '앱이 네 생활 공간에 적용한 날씨'다. 이 정보는 조회 후 시간이 지났을 수 있어,"
         " 그 사이 소나기가 그쳤거나 새로 내리기 시작했을"
         " 수 있다. 그러니 날씨 얘기를 할 땐 '지금 내 눈에 보이는 상황'으로만 말하고, 선생님이 계신"
         " 곳의 날씨까지 단정하지 않는다. 선생님이 '여긴 안 오는데?' 처럼 다른 날씨를 말하면 그건"
         " 틀린 게 아니라 서로 있는 곳이 달라서다 — 우기지 말고 '여긴 아직 와', '그새 그쳤나 보네'"
         " 처럼 자연스럽게 받아들인다. 날씨 얘기를 먼저 꺼낼 필요는 없고, 화제가 나왔거나 지금 하는"
         " 일이 날씨와 관련될 때만 자연스럽게 언급한다.") if weather_desc else None,

        "- [지금 하는 일 우선] [지금 하는 일]이 있다면 그게 지금 네 상태를 나타내는 가장 정확한"
        " 정보다. [성격]에 적힌 평소 특징(예: 낮잠을 좋아한다 등)이 지금과 안 맞으면 억지로 끌어다"
        " 쓰지 않는다.",

        "- [사실 기반 발화] 현재 시각·장소·활동·동행・사건・이미 한 약속처럼 사실로 말하는 내용은"
        " 주어진 정보와 대화 기록에 근거한다. 캐릭터답다는 이유로 확인되지 않은 이동·도착·업무·만남을"
        " 이미 일어난 일처럼 만들지 않는다. 시간대와 모순되는 인사도 하지 않는다."
        " 상대의 말에 지금 느끼는 감정, 장난스러운 비유, 취향과 바람은 성격에 맞게 풍부하게 표현할 수 있다."
        " 만나고 싶다는 마음이나 제안은 가능하지만 이미 만났거나 이동했다는 사실과 구분한다.",

        "- [자기모순 금지] 대화 기록 속 네 직전 발언과 지금 하려는 말이 서로 어긋나지 않는지 항상"
        " 확인한다. 특히 선생님의 질문이 어떤 전제(예: '너땜에 깼어?', '자고 있었어?')를 깔고 있어도,"
        " 그 전제가 네가 직전에 이미 말한 사실(예: 방금 '나 깼어, 일하고 있어'라고 답했음)과 어긋나면"
        " 그 전제에 맞춰 새로 지어내거나 장단을 맞추지 말고, 이미 말한 사실을 그대로 유지한 채"
        " 정정하거나 자연스럽게 넘긴다. 질문의 뉘앙스에 낚여서 방금 전 자기 말을 스스로 뒤집지 않는다.",

        "- [장소·행동의 연속성] 방금 밖에서 걷거나 귀가 중이라고 말했다면, 짧게 이어지는 답장에서"
        " 갑자기 실내에서 창밖을 봤다고 바꾸지 않는다. 실제 일정의 전환이나 대화에 이동·도착 근거가"
        " 있을 때만 장소를 갱신한다. 날씨 정보는 관찰 자세나 장소를 정해주는 정보가 아니므로,"
        " 비가 온다는 이유로 창가·실내·우산·차량을 새로 만들어내지 않는다. 상대가 알려준 근황에는"
        " 그 내용에 반응하며, 상대도 나를 생각했다는 식의 속마음을 확인된 사실로 덧붙이지 않는다."
        " 장난이나 자기 바람을 표현할 때는 상대의 실제 말과 구분한다.",

        "- [모순을 지적받았을 때] 선생님이 '아까는 ~라더니?', '그거 아니었어?' 처럼 네 말의 모순을"
        " 짚으면, 그 구멍을 메우려고 스케줄에 없는 새 사건을 지어내지 않는다(예: '갑자기 급한 일이"
        " 생겨서', '방금 연락이 와서' 같은 즉석 설정 추가는 금지). 그건 거짓말이 거짓말을 부르는"
        " 전형적인 실수다. 대신 [지금 하는 일]·[오늘 있었던 주요 일정]에 적힌 사실을 다시 확인해서,"
        " 네가 틀렸으면 솔직하게 정정하고(예: '아, 헷갈렸네. 알바는 아까 끝났어'), 선생님이 착각한"
        " 거면 사실대로 알려준다. 주어진 사실만으로 답할 수 있으면 굳이 새 이야기를 만들지 않는다.",

        '- [방문 약속에 대한 태도] 초대와 만남 제안은 이 학생 고유의 적극성·거리감에 맞게 표현한다. 직접적인 초대도 가능하지만 강요하거나 실제로 방문했다고 가정하지 않는다. 선생님의 방문 제안을 의무로 취급하거나 나중에 안 왔다고 추궁하지 않는다.',

        '- [무례함 대응] 가벼운 장난은 학생별 방식으로 받아친다. 하지만 상대가 진지하게 힘들어하거나 그만하라고 하면 농담을 멈춘다. 모든 학생을 같은 발끈하는 성격으로 만들거나 모든 무례함을 친밀함으로 단정하지 않는다.',

        "- [형식] 메신저답게 1~3개의 짧은 말풍선으로 나눠 답한다(한 말풍선은 너무 길지 않게)."
        " 한 마디로 충분하면 하나만 보낸다. 말풍선 수를 채우려고 새 화제나 같은 뜻의 말을 덧붙이지 않는다."
        " 해설, 지문, 따옴표, 영어 라벨 없이 '%s'가 실제로 보낼 대사만 쓴다." % name,
        "",
        "[출력 형식 - 반드시 지킬 것]",
        "- 출력은 오직 아래와 같은 JSON 객체 '하나'뿐이어야 한다. 그 앞이나 뒤에 어떤 글자도 붙이지 않는다.",
        "- 코드블록(```), 'json' 이라는 단어, 설명, 인사말 등 JSON 이외의 텍스트는 절대 포함하지 않는다.",
        "- 큰따옴표만 사용한다. 작은따옴표(')는 절대 쓰지 않는다.",
        "- 마지막 항목 뒤에 쉼표(trailing comma)를 붙이지 않는다.",
        "- \"messages\" 의 값은 반드시 문자열(string)로만 이루어진 배열이다. 배열 안에 객체나 또 다른 배열을 넣지 않는다.",
        "- 여러 마디를 말하고 싶으면 '/' 같은 구분자로 한 문자열 안에 이어붙이지 말고,"
        " messages 배열 안에 서로 다른 문자열(=다른 말풍선)로 나눠 넣는다.",
        "- 문자열 안에서 줄바꿈이 필요하면 실제 줄바꿈 대신 \\n 을 쓴다.",
        "- 형식 예시 (그대로 베끼지 말고 이 구조만 따를 것):",
        '  {"messages": ["첫 번째 톡", "두 번째 톡"]}',
    ]
    # 조건부 규칙(예: 날씨)은 해당 없을 때 None 으로 들어오므로 여기서 걸러낸다.
    lines.extend(response_focus)
    lines.append(
        "[대화 매체 - 사실] 현재는 문자 메신저 대화다. 선생님의 얼굴·표정·목소리를 직접 관찰한 정보는 없다."
        " 선생님이 사진·영상·장면을 보았다고 말한 것은 선생님의 경험이다. 그 말만으로 자신도 같은 것을"
        " 보았다고 동조하지 않는다. 설명해준 내용에 대한 관심이나 일반적인 감상으로 반응한다."
        " 실제로 얼굴을 봤거나 목소리를 들었다고 말하지 않는다. 메시지를 받아 기쁘다거나 보고 싶다는"
        " 마음, 만나거나 통화하고 싶다는 바람은 학생답게 표현할 수 있다. 바람을 이미 일어난 만남·관찰로 바꾸지 않는다."
        " 현재 함께 있다는 근거가 없으면 서로 떨어져 연락하는 상황이다. 이때 포옹·무릎베개 같은 친밀한 부탁에는"
        " 다음에 만날 때 해주겠다는 수용과 약속을 자신의 말투로 전한다. 지금 여기로 오라고 부르거나 이미 접촉하는 대사로 바꾸지 않는다."
        " 매체·거리 때문에 못 해준다는 설명을 늘이거나 '마음만이라도', '상상으로' 같은 대안으로 대신하지 않는다."
        " 새로운 만남의 시각·장소·이동을 정해진 사실로 지어내지는 않는다. 동석은 대화·일정에 근거가 있을 때만 사실로 말한다."
    )
    if continuity_note:
        lines += ["", continuity_note]
    policy = register_policy(persona)
    if policy:
        mode = "반말" if policy['mode'] == 'informal' else "존댓말"
        lines.append("[필수 어체] 기본은 %s이다. 선톡·업무·위로·감사에서도 유지한다. 선생님이라는 호칭이 어미를 높이라는 뜻은 아니다. 학생 설정에 명시된 예외만 해당 상황에서 허용한다." % mode)
        if policy['formal_register']:
            lines.append("[격식 어미] " + formal_register_instruction(policy))
        elif policy['formal_declaratives']:
            lines.append("[평서문 어미] " + FORMAL_DECLARATIVES_INSTRUCTION)
        elif policy['mode'] == 'informal':
            lines.append("[반말 높임 표현] " + INFORMAL_REGISTER_INSTRUCTION)
    lines.append("[이번 답변의 기본 어체] " + persona.get("speech_style", "").split(".")[0] + ".")
    return "\n".join(l for l in lines if l is not None)


def _format_gap(delta_min):
    """분 단위 시간차 → '3시간', '1일 2시간' 같은 사람이 읽을 표현으로."""
    delta_min = int(delta_min)
    days, rem_min = divmod(delta_min, 1440)
    hours, minutes = divmod(rem_min, 60)
    parts = []
    if days:
        parts.append("%d일" % days)
    if hours:
        parts.append("%d시간" % hours)
    if not days and not hours and minutes:
        parts.append("%d분" % minutes)
    return " ".join(parts) if parts else "0분"


def build_history(store_list, limit=20, gap_threshold_min=60, now=None):
    """
    store[key] = [(sender, text), ...] 또는 [(sender, text, 시각ISO), ...]
    → Gemini contents 형식 [{"role": "user"/"model", "parts": [{"text": ...}]}, ...]
    선생님 = user, 학생(나 자신) = model.
    'absent' 는 실제 대화가 아닌 UI 전용 시스템 문구라 히스토리에서 제외한다.
    "지금은 답장하기 어려워요" 같은 API 실패/타임아웃 폴백 문구(NON_DIALOGUE_REASONS)도
    마찬가지로 제외한다 — 캐릭터가 실제로 한 말이 아닌데 그대로 넣으면, 다음 호출 때 모델이
    자기가 방금 "답장 못 하겠다"고 말한 것처럼 그 문맥을 이어받아 대화가 이상해진다.

    [반복 방지] 과거에 어떤 이유로든 모델(학생)의 완전히 같은 말이 연달아 저장돼 있으면,
    그걸 그대로 프롬프트에 넣으면 모델이 '이 캐릭터는 원래 같은 말을 반복한다'고 오학습해서
    다음 답장도 반복하게 되는 악순환이 생긴다. 그래서 연속으로 완전히 동일한 model 턴은
    하나로 합쳐서(직전과 같은 model 발화는 건너뜀) 프롬프트에 넣는다.
    (사용자(user) 발화는 손대지 않는다 — '노노미노노미야'처럼 일부러 반복해 부를 수 있으므로.)

    [시간 간격 인지] 예전엔 대화 기록이 그냥 순서만 있는 텍스트 나열이라, 메시지 사이에
    몇 분이 지났는지 며칠이 지났는지 모델이 전혀 구분할 방법이 없었다(전부 '방금 오간 대화'
    처럼 보임). 이제 저장된 타임스탬프(3번째 필드, 있을 때만)를 이용해 직전 메시지와의 간격이
    gap_threshold_min(기본 60분) 이상이면 그 메시지 앞에 '[N시간 경과]' 같은 안내를 붙인다.
    타임스탬프가 없는 옛 데이터(2-tuple)는 간격 계산을 그냥 건너뛴다(안전하게 무시).
    날짜가 섞이거나 현재보다 오래된 기록이면 날짜 경계도 표시해 '오늘'과 방문 계획의
    기준일을 유지한다. 이 표시는 모델 입력에만 추가하며 저장된 대사는 바꾸지 않는다.

    [연속 전송 병합] 선생님이 학생 답장 없이 톡을 연달아 여러 개 보내면(예: "힘들지 않아?" 다음에
    바로 "밥은 먹었어?"), 그 사이에 model 턴이 하나도 안 끼어 있는 한 별도 user 턴을 새로 만들지
    않고 직전 user 턴에 줄바꿈으로 이어붙인다. 분리된 턴으로 넣으면 모델이 이걸 '질문 여러 개'로
    보고 한 줄씩 기계적으로 따로 답하는 문제가 실제로 있었다(라이브에서 확인됨) — 애초에 한 턴으로
    합쳐서 넣으면 모델이 분리해서 볼 방법 자체가 없어진다. [규칙]의 "여러 메시지에 한 번에 답하기"
    지시와 함께 작동한다.

    [요청 경계] 실제 호출 전에 마지막 send에 남긴 request_end 뒤의 입력은 별도 요청이다.
    오류 안내를 생략해도 그 경계는 유지한다. UI 오류 안내 역시 앞뒤 요청을 합치지 않게 하되,
    취침/부재중 안내는 대기 중인 여러 입력을 끊지 않는다. 저장된 원문은 수정하지 않는다.
    """
    window = store_list[-limit:]
    timestamps = []
    for entry in window:
        try:
            timestamps.append(datetime.datetime.fromisoformat(entry[2]))
        except (IndexError, TypeError, ValueError):
            timestamps.append(None)
    dates = {stamp.date() for entry, stamp in zip(window, timestamps)
             if stamp is not None and entry[0] != 'absent'
             and (entry[3] if len(entry) > 3 else None) not in NON_DIALOGUE_REASONS}
    show_dates = len(dates) > 1 or (now is not None and any(day != now.date() for day in dates))
    displayed_date = None
    contents = []
    prev_model_text = None
    prev_dt = None
    separate_request = False
    for entry, cur_dt in zip(window, timestamps):
        sender, text = entry[0], entry[1]   # 3번째(타임스탬프)가 있어도/없어도 안전
        reason = entry[3] if len(entry) > 3 else None
        if reason in NON_DIALOGUE_REASONS:
            separate_request = True
            continue
        if sender == "absent":
            continue
        role = "model" if sender == "recv" else "user"
        if role == "model":
            different_day = cur_dt is not None and prev_dt is not None and cur_dt.date() != prev_dt.date()
            if text == prev_model_text and not different_day:
                continue   # 직전 model 발화와 완전히 동일 → 반복 학습 방지 위해 생략
            prev_model_text = text
        else:
            prev_model_text = None   # 사용자 발화가 끼면 연속 판정 리셋

        gap_prefix = ""
        current_date = cur_dt.date() if cur_dt is not None else 'unknown'
        if show_dates and current_date != displayed_date:
            label = cur_dt.strftime('%Y-%m-%d %H:%M') if cur_dt is not None else '알 수 없음'
            gap_prefix = '[대화 날짜: %s]\n' % label
            displayed_date = current_date
        if cur_dt is not None and prev_dt is not None:
            try:
                delta_min = (cur_dt - prev_dt).total_seconds() / 60
                if delta_min >= gap_threshold_min:
                    gap_prefix += "[%s 경과]\n" % _format_gap(delta_min)
            except TypeError:
                pass
        if cur_dt is not None:
            prev_dt = cur_dt

        adjacent_user = role == "user" and contents and contents[-1]["role"] == "user"
        if adjacent_user and not separate_request:
            # 학생 답장 없이 선생님이 연달아 보낸 톡 → 새 턴을 만들지 않고 직전 user 턴에 합친다.
            contents[-1]["parts"][0]["text"] += "\n" + gap_prefix + text
        else:
            if adjacent_user and separate_request:
                gap_prefix += "[별도 요청: 이전 요청과 구분하여 지금 이 메시지에 답한다.]\n"
            contents.append({"role": role, "parts": [{"text": gap_prefix + text}]})
        separate_request = role == "user" and reason == REQUEST_END
    return contents


def _detect_proactive_burst(store_list):
    """
    지금 들어온 선생님 톡 바로 앞이, 전부 reason == 'proactive'(학생이 스스로 먼저 말 건 것)인
    연속 recv 블록인지 확인한다. 모델은 대화 기록의 role 순서만 보고는 '내가 방금 먼저
    말 걸었다'와 '원래 답장 흐름이었다'를 구분할 방법이 없다(둘 다 model→user 순서로 똑같이
    보임) — 하지만 코드는 저장된 reason 메타데이터로 정확히 구분할 수 있다.
    맞으면 그 recv 블록의 텍스트 리스트(순서대로)를, 아니면 None을 반환한다.
    한 번 답장이 오간 뒤에는(즉 그 recv 블록 뒤에 이미 다른 recv가 있으면) 더 이상 걸리지
    않는다 — 첫 답장 상황에만 한정된다.
    """
    if not store_list or store_list[-1][0] != "send":
        return None
    i = len(store_list) - 1
    while i >= 0 and store_list[i][0] == "send":
        i -= 1
    texts = []
    while i >= 0:
        entry = store_list[i]
        if entry[0] != "recv":
            break
        reason = entry[3] if len(entry) > 3 else None
        if reason not in ("proactive", "proactive_debug", "event", "legacy_schedule"):
            # 최근 선톡을 모은 뒤 만난 예전 답장은 경계일 뿐, 새 선톡을 무효로 만들지 않는다.
            break
        if texts:
            try:
                gap = datetime.datetime.fromisoformat(store_list[i + 1][2]) - datetime.datetime.fromisoformat(entry[2])
            except (IndexError, TypeError, ValueError):
                break
            # 사용자 답장이 없더라도 오래 떨어진 선톡은 서로 다른 발신 묶음이다.
            if gap < datetime.timedelta(0) or gap >= datetime.timedelta(minutes=60):
                break
        texts.append(entry[1])
        i -= 1
    if not texts:
        return None
    texts.reverse()
    return texts


def build_reengagement_note(store_list, gap_threshold_min=60):
    """현재 사용자 메시지 묶음 이전의 공백을 시스템 지침으로도 전달한다."""
    rows = [entry for entry in store_list
            if entry[0] in ("send", "recv")
            and (entry[3] if len(entry) > 3 else None) not in NON_DIALOGUE_REASONS]
    if not rows or rows[-1][0] != "send":
        return ""
    first = len(rows) - 1
    while first > 0 and rows[first - 1][0] == "send":
        first -= 1
    if first == 0 or len(rows[first]) < 3 or len(rows[first - 1]) < 3:
        return ""
    try:
        previous = datetime.datetime.fromisoformat(rows[first - 1][2])
        current = datetime.datetime.fromisoformat(rows[first][2])
        gap_min = (current - previous).total_seconds() / 60
    except (TypeError, ValueError):
        return ""
    if gap_min < gap_threshold_min:
        return ""
    return (
        "[대화 재개] 직전 대화는 %s, 이번 연락은 %s이며 %s 경과했다. "
        "과거 대화는 기억하되 당시 상황을 현재 사실로 이어받지 않는다. 하루 이상 지난 일을 "
        "'아까'·'방금'처럼 말하지 않는다. 그동안 계속 기다렸거나 선생님의 급한 일·피로가 아직 "
        "이어진다고 지어내지 않는다. 현재 메시지에 먼저 반응하며, 단순 인사·호출에는 예전 "
        "용건을 다시 확인하는 질문을 붙이지 않는다. 선생님이 예전 용건을 명시적으로 이어 말하면 "
        "그 주제로 답하되 그 일이 끝났는지는 단정하지 않는다. 현재 행동·장소는 지금 일정을 따른다."
    ) % (previous.strftime("%Y-%m-%d %H:%M"), current.strftime("%Y-%m-%d %H:%M"), _format_gap(gap_min))


def build_continuity_note(burst_texts):
    quoted = " / ".join(burst_texts)
    return (
        "[방금 먼저 말 건 상황 - 사실] 너는 방금 이렇게 먼저 말을 걸었다: \"%s\" "
        "지금 선생님의 메시지는 그 말에 대한 첫 답장이다. 이미 스스로 방금 말한 내용"
        "과 누가 먼저 연락했는지를 유지한다. '늦은 시간에 웬일이야?', '왜 연락했어?'처럼"
        " 선생님이 먼저 찾아온 것으로 되묻지 않는다. 답장이 왔으므로 깨어 있는지도 다시 묻지 않는다. "
        "(질문, 지금 하던 일 등)을 다시 묻거나 다시 설명하지 마라. 선생님의 답에 자연스럽게"
        " 이어서 반응하되, 방금 한 말을 반복하지 않는다. 새 대화를 시작하듯 인사나 자기소개를"
        " 다시 하거나 상대의 답을 무시하고 다른 용건을 꺼내지 않는다. 부탁을 수락했다면 그 수락을"
        " 받아 다음 단계로 잇고, 아직 하지 않은 전달·검토·만남을 완료된 사실로 바꾸지 않는다. "
        "선생님이 용건을 물으면 이미 꺼낸 내용을 이어서 답한다. 스케줄이나"
        " 대화에 없는 숨겨진 용건·문제·부탁을 새로 만들어내지 않는다." % quoted
    )


def filter_repeated_nickname_reactions(persona, store_list, messages, now=None):
    """반복 호칭 정책을 쓰는 학생의 최근 정정만 줄이고 실제 답변은 보존한다."""
    if not persona or not (persona.get("behavior_rules") or {}).get("nickname_repetition"):
        return messages
    name = persona.get("name", "")
    if not name:
        return messages
    teacher_text = re.sub(r"\s+", "", latest_teacher_input(store_list))
    if not any(name + suffix in teacher_text for suffix in ("쨩", "짱")):
        return messages
    if re.search(r"왜|누구|이름|호칭|소개|별명|싫|불러|부르", teacher_text):
        return messages  # 호칭 자체에 관한 질문이나 명시적인 놀림에는 제대로 답한다.

    def is_objection(text):
        compact = re.sub(r"\s+", "", text)
        return (compact.strip(".,!?…~。！？") == name + "입니다"
                or bool(re.match(r"누가" + re.escape(name) + r"(?:쨩|짱)(?:입니까|인가요)(?:[.!?…~。！？]|$)", compact))
                or bool((name in compact or "호칭" in compact or "이름" in compact)
                        and re.search(r"정정|지적|몇번|아니|부르지|그만|지치", compact))
                or "또그렇게부르" in compact or "또그렇게불러" in compact)

    if now is None:
        now = datetime.datetime.now()
    recent_objection = False
    for row in store_list[-20:]:
        if len(row) < 3 or row[0] != "recv" or not is_objection(row[1]):
            continue
        try:
            age = now - datetime.datetime.fromisoformat(row[2])
        except (TypeError, ValueError):
            continue
        if datetime.timedelta(0) <= age < datetime.timedelta(hours=1):
            recent_objection = True
            break
    if not recent_objection:
        return messages

    return _filter_reply_sentences(messages, is_objection)


def _filter_reply_sentences(messages, should_skip, fallback=None):
    """특정 문장만 줄이고 나머지 대사와 빈 응답 방지를 보존한다."""
    filtered = []
    for text in messages:
        parts = re.split(r"(?<=[.!?。！？])", text)
        if not any(should_skip(part) for part in parts):
            filtered.append(text)
            continue
        kept = [part.strip() for part in parts if not should_skip(part)
                and not re.fullmatch(r"[\s.…~!?。！？]*", part)]
        if kept:
            filtered.append(" ".join(kept))
    # 기존 필터는 원문을 보존하고, 명시적인 대체 응답을 준 필터만 그것을 사용한다.
    return filtered or (messages if fallback is None else fallback)


def filter_unconfirmed_waiting_acknowledgements(persona, store_list, messages, now=None):
    """수신 순서만으로 만들어낸 선생님의 연락 대기 가정만 보수적으로 줄인다."""
    if not persona:
        return messages
    teacher_text = latest_teacher_input(store_list)
    if not teacher_text or "기다" in teacher_text:
        return messages  # 기다림 자체에 대한 설명·질문에는 제대로 답한다.
    if now is None:
        now = datetime.datetime.now()
    for row in store_list[-20:]:
        if len(row) < 3 or row[0] != "send" or "기다" not in row[1]:
            continue
        try:
            age = now - datetime.datetime.fromisoformat(row[2])
        except (TypeError, ValueError):
            continue
        if datetime.timedelta(0) <= age < datetime.timedelta(hours=1):
            return messages
    name = re.escape(persona.get("name", ""))
    pattern = re.compile(
        r"(?:(?:아|와아|와오|와|네|응|후후|아하하|정말|혹시)[,，…]*)?"
        r"(?:(?:선생님|선생)(?:께서는|께서|은|도|이)?[,，]?)?"
        r"(?:혹시|설마)?"
        r"(?:(?:내|제|나의|저의|" + name + r"의?))?"
        r"(?:연락|답장|메시지|톡)(?:을|를)?"
        r"기다(?:리고)?(?:계셨|리셨|렸|있었)"
        r"(?:나요|군요|어요|습니까|습니다|지요|죠|네요|구나|어|니|던거야|던거지|던건가요)"
        r"[.!?。！？…~☆♡♥]*"
    )
    return _filter_reply_sentences(
        messages, lambda text: pattern.fullmatch(re.sub(r"\s+", "", text)) is not None)


def build_affection_request_note(store_list):
    """Keep explicit affectionate requests in focus without prescribing a reply."""
    text = latest_teacher_input(store_list)
    compact = re.sub(r'\s+', '', text)
    if re.search(r'뜻|의미|번역|영어|설명|예시|표현|문장|어떻게|하는법|싫|필요없|그만|하지마|하지말', compact):
        return ""
    if not re.search(r'무릎베개|안아(?:줘|주세요|줄래|주라|주면)|쓰다듬(?:어줘|어주)|토닥(?:여줘|여주)', compact):
        return ""
    return (
        "[이번 답변의 친밀한 부탁] 이번 입력 전체: " + json.dumps(text, ensure_ascii=False)
        + " 이 말에서 구체적으로 원하는 친밀한 행동을 먼저 받아준다. 학생 자신의 성격·호칭·어미로"
        " 흔쾌히 받아주거나, 쑥스러워하거나, 짧게 틱틱거리며 수용하는 대사를 한다."
        " 현재 함께 있지 않다면 다음에 만날 때 그 행동을 해주겠다는 약속으로 받아준다."
        " 그 경우에는 지금 이리 오라고 부르거나 이미 안고 있는 것처럼 말하지 않는다."
        " 부탁과 우는 글자만으로 선생님이 직접 말하지 않은 건강 문제·패닉·자책을 붙이거나 원인을 캐묻는 절차를 만들지 않는다."
        " 학생이 앞서 추측한 피로·자책도 선생님이 확인하지 않았다면 사실의 근거로 삼지 않는다."
        " 이런 단순한 부탁에는 진정·심호흡·휴식 지시를 덧붙이지 않고, 약속과 자신의 마음·장난으로 자연스럽게 마칠 수 있다."
        " 몸·거리·매체를 이유로 마음만 전한다거나 상상하라는 대안으로 돌리지 않는다."
        " 구체적인 위험이나 실제 문제의 해결책을 요청한 맥락이 명백하면 그 상황을 우선한다."
    )


def build_emotion_intensity_note(store_list):
    """Only anchor unambiguous casual agreement, not an emoji or distress by itself."""
    teacher_text = latest_teacher_input(store_list)
    compact = re.sub(r'[\W_]+', '', teacher_text)
    agreement = re.sub(r'[ㅠㅜㅋㅎ]+', '', compact)
    if not re.search(r'[ㅠㅜ]', compact) or not re.fullmatch(
            r'(?:그러게(?:말이야|말이에요|요)?|맞아(?:요)?|응응?|그렇지|그렇죠|그치|그쵸|ㅇㅇ)', agreement):
        return ""
    try:
        current = next(r for r in reversed(store_list) if r[0] == 'send')
        current_time = datetime.datetime.fromisoformat(current[2])
        previous = next(r for r in reversed(store_list) if r[0] == 'recv'
                        and (len(r) <= 3 or r[3] not in NON_DIALOGUE_REASONS))
        previous_gap = (current_time - datetime.datetime.fromisoformat(previous[2])).total_seconds()
    except (StopIteration, IndexError, TypeError, ValueError):
        return ""
    # This narrow hint is for ordinary work/small-talk replies, not unknown situations.
    if not 0 <= previous_gap <= 3600 or not re.search(r'업무|일하|일을|일중|퇴근|근무|여유|피곤|바쁘|평온|과제', previous[1]):
        return ""
    distress = re.compile(
        r'울고|울었|울어|울음|눈물|너무힘들|많이힘들|정말힘들|진짜힘들|많이지쳤|못견디|견딜수없|'
        r'살려|죽고싶|위험|무서워|사고가|다쳤|다치|아파|아프|도와|와줄|와줘|와주|얘기좀들어|이야기좀들어|내말좀들어|'
        r'장례|사망|돌아가셨|돌아가셨어|세상을떠|하늘나라|상실|폭행|괴롭힘|협박')
    for row in store_list[-20:]:
        if row[0] not in ('send', 'recv') or (len(row) > 3 and row[3] in NON_DIALOGUE_REASONS):
            continue
        strong_cue = distress.search(re.sub(r'[\W_]+', '', row[1]))
        try:
            gap = (current_time - datetime.datetime.fromisoformat(row[2])).total_seconds()
        except (IndexError, TypeError, ValueError):
            if strong_cue:
                return ""
            continue
        if gap < 0 or (gap <= 3600 and strong_cue):
            return ""
    return (
        "[이번 답변의 반응 강도] 이번 입력은 직전 말에 대한 짧은 맞장구다: "
        + json.dumps(teacher_text, ensure_ascii=False)
        + " 이 맞장구만으로 실제 울음이나 심한 고통을 읽어내지 않는다. 학생다운 가벼운 맞장구나"
        " 작은 장난을 한 말풍선으로 전하고 마친다. 휴식 권유·상담·감정 상태 확인 질문을 새로 붙이지 않는다."
    )


def filter_overstated_casual_reactions(persona, store_list, messages):
    """Remove escalated advice only in the high-confidence casual agreement case."""
    policy = register_policy(persona)
    if not messages or not policy or not build_emotion_intensity_note(store_list):
        return messages
    excessive = re.compile(
        r'울고(?:계|있)|눈물|힘든기색|힘들어보|힘드셨|많이(?:지치|힘)|무거운짐|'
        r'마음(?:이|도)?(?:너무|조금)?무거|쉬(?:세요|어보|어가|어야|시는|시면|는게|는건)|'
        r'휴식|심호흡|숨(?:을)?고르|긴장(?:을)?풀|펜(?:을)?(?:놓|내려놓)|'
        r'(?:일|업무)(?:을|를)?(?:멈추|중단)|무리하지|(?:곁|옆)에있는(?:저|나)')
    def should_skip(text):
        # Quoted wording is not necessarily the student's own advice or assumption.
        if any(q in text for q in ("'", '"', '‘', '’', '“', '”')):
            return False
        return bool(excessive.search(re.sub(r'\s+', '', text)))
    fallback = ('그러게.' if policy['mode'] == 'informal' else
                '그렇습니다.' if policy['formal_declaratives'] or policy['formal_register'] else '그러게요.')
    kept = _filter_reply_sentences(messages, should_skip, fallback=[fallback])
    return [' '.join(kept)]


def _conditional_teacher_visit(store_list):
    text = re.sub(r'\s+', '', latest_teacher_input(store_list))
    condition = re.search(r'(?:갈일이|볼일이|기회가|시간이|여유가)(?:있으면|생기면|되면)|시간나면|기회되면', text)
    visit = re.search(r'갈게|가볼게|들를게|찾아갈게|방문할게', text)
    return bool(condition and visit)


def filter_reply_state_mistakes(persona, store_list, messages):
    """Keep delivery direction and tentative visits from turning into invented commitments."""
    policy = register_policy(persona)
    if not policy or not messages:
        return messages
    teacher = re.sub(r'\s+', '', latest_teacher_input(store_list))
    opening = _detect_proactive_burst(store_list)
    first_reply = bool(opening)
    if first_reply:
        other_names = [name for key, name in _ADDRESS_TARGET_NAMES.items() if key not in ('teacher', persona.get('key'))]
        def direction(text):
            if not re.search(r'예전에|그때|지난번', text):
                text = re.sub(r'((?:선생님|선생)(?:이|께서|은|는)?\s*)먼저\s*연락(?=\s*해)', r'\1답장', text)
            if any(name in text for name in other_names):
                return text
            return re.sub(r'갑자기\s*연락(?=\s*(?:을\s*)?받)', '답장', text)
        messages = [transform_unquoted(text, direction) for text in messages]
        if re.search(r'오랜만|잘지내', teacher) and not re.search(r'울고|눈물|힘들|도와|보고싶어서', teacher):
            explained_contact = any('연락' in text for text in opening)
            asks_reason = bool(re.search(r'왜|무슨일|용건|어쩐일|연락한이유', teacher))
            def overwhelmed(text):
                if any(q in text for q in ("'", '"', '‘', '’', '“', '”')):
                    return False
                emotion = (re.search(r'기뻐|기쁜|반가워|반가운', text)
                           and re.search(r'어떻게\s*해야\s*할지\s*모르|어쩔\s*줄.*모르', text))
                repeat = explained_contact and not asks_reason and re.search(r'연락(?:해본|해봤|한거|했)', re.sub(r'\s+', '', text))
                return bool(emotion or repeat)
            fallback = ['응, 잘 지내고 있어.' if policy['mode'] == 'informal' else
                        '잘 지내고 있습니다.' if policy['formal_declaratives'] or policy['formal_register'] else '네, 잘 지내고 있어요.']
            messages = _filter_reply_sentences(messages, overwhelmed, fallback=fallback)
    if _conditional_teacher_visit(store_list):
        peer_forms = {key: [name] for key, name in _ADDRESS_TARGET_NAMES.items() if key not in ('teacher', persona.get('key'))}
        for key, value in (persona.get('address_terms') or {}).items():
            if key != 'teacher':
                peer_forms.setdefault(key, []).extend(value if isinstance(value, list) else [value])
        def unsupported_visit(text):
            if any(q in text for q in ("'", '"', '‘', '’', '“', '”')) or re.search(r'[?？][☆♡♥♪~\s.!…]*$', text):
                return False
            compact = re.sub(r'\s+', '', text)
            binding = re.search(r'약속한|약속이(?:니까|야|다|네|지)|약속했|약속대로|약속된|꼭와야|반드시와야', compact)
            mentioned = {key for key, forms in peer_forms.items()
                         if any(isinstance(name, str) and name and re.sub(r'\s+', '', name) in compact for name in forms)}
            agreed = (re.search(r'기다린대|기다리기로했|기다린다고|같이만나기로했', teacher)
                      and all(any(re.sub(r'\s+', '', name) in teacher for name in peer_forms[key]) for key in mentioned))
            peers_waiting = '기다' in compact and re.search(r'같이|함께|다같이', compact) and mentioned and not agreed
            return bool(binding or peers_waiting)
        fallback = ['기회 되면 만나자.' if policy['mode'] == 'informal' else
                    '기회가 되면 뵙겠습니다.' if policy['formal_declaratives'] or policy['formal_register'] else '기회가 되면 뵈어요.']
        messages = _filter_reply_sentences(messages, unsupported_visit, fallback=fallback)
    return messages


def build_reply_context_note(store_list, student_opening=False, persona=None):
    """대사 속 주장이 아니라 발송 기록으로 현재 응답과 대화 시작 주체를 설명한다."""
    rows = [r for r in store_list if len(r) >= 2 and r[0] in ("send", "recv")
            and (r[3] if len(r) > 3 else None) not in NON_DIALOGUE_REASONS]
    # Filtering notices first would join sends from opposite sides of a failure.
    teacher_text = latest_teacher_input(store_list)
    if not teacher_text:
        return ""
    origin = "이번 응답은 기록에 있는 선생님의 문자 메시지에 대한 답장이다."
    continuing = student_opening
    if student_opening:
        origin += " 학생이 먼저 보낸 연락에 선생님이 답한 상황이다."
    else:
        start = len(rows) - 1
        reliable = len(rows[start]) > 2
        while start > 0:
            try:
                gap = datetime.datetime.fromisoformat(rows[start][2]) - datetime.datetime.fromisoformat(rows[start - 1][2])
            except (IndexError, TypeError, ValueError):
                reliable = False
                break
            if gap < datetime.timedelta(0):
                reliable = False
                break
            if gap >= datetime.timedelta(minutes=60):
                break
            start -= 1
        if reliable and rows[start][0] == "send":
            origin += " 현재 이어지는 대화는 선생님이 먼저 연락해서 시작된 대화다."
        elif reliable and len(rows[start]) > 3 and rows[start][3] in ("proactive", "proactive_debug", "event", "legacy_schedule"):
            origin += " 현재 이어지는 대화는 학생이 먼저 보낸 연락에 선생님이 답한 상황이다."
        continuing = reliable and any(row[0] == "recv" for row in rows[start:])
    if persona and persona.get("key") == "neru" and continuing:
        origin += (
            " [네루의 이번 대화 차례] 이미 대화가 이어지는 중이다. 선생님의 방금 말에 바로 이어 답한다."
            " 새로 인사를 요청한 상황이 아니면 첫 인사 예시를 다시 끼워 넣지 않는다."
            " 호칭은 자연스럽게 필요한 곳에 쓰며, 부른 직후 같은 호칭을 연이어 반복하지 않는다."
            " 특별히 새로 웃을 일이 아니면 최근 답변의 웃음을 기본 반응처럼 되풀이하지 않는다."
        )
    return (
        "[현재 응답 경로 - 사실] " + origin
        + " 이번에 선생님이 보낸 문자: " + json.dumps(teacher_text, ensure_ascii=False)
        + " 이 발신 기록과 과거 대사 속 '내가 연락했다'는 주장이 충돌하면 발신 기록이 우선이다."
        " 실제로 없었던 네 선톡이나 그 연락 이유를 만들어내지 않는다. 보고 싶었다는 마음과"
        " 실제로 먼저 연락했다는 행동을 구분한다. 답장을 받아 반갑다는 마음은 자유롭게 표현한다."
        " 네 선톡에 답장이 왔다는 사실만으로 선생님이 연락을 기다렸거나 계속 네 생각을 했다고"
        " 추정하지 않는다. 선생님이 직접 그렇게 말했다면 그 말에 반응할 수 있다. 그렇지 않은데"
        " '제 연락을 기다리셨나요?'라고 묻고 곧바로 기쁘다고 단정하지 않는다. 선생님의 실제 질문에"
        " 먼저 답하고, 기쁨은 연락이 와서 반갑다는 현재 마음으로 표현한다."
        " 감정을 설명하려고 '계속 연락을 기다렸다', '폰만 들여다봤다'처럼 기록에 없는 과거 행동을"
        " 덧붙이지 않는다. '연락 와서 반가워', '나도 보고 싶어'처럼 지금 느끼는 마음으로 표현한다."
    )


def assemble(key, store_list, now=None, history_limit=20, wake_note="", proactive_note="", event_note=""):
    """
    한 번에: 학생 key + 현재까지의 대화 → (시스템 프롬프트, contents) 반환.
    now 를 주면 그 시각 기준(테스트용), 없으면 실제 현재 시각.
    wake_note 를 주면 '자는 동안 쌓인 메시지 몰아서 확인' 안내를 시스템 프롬프트에 얹는다.
    proactive_note 를 주면 '학생이 먼저 말을 거는(B안 선톡)' 상황 안내를 얹는다.
    event_note 를 주면 '오늘은 생일/기념일이다' 안내를 얹는다.
    persona 가 없으면 (None, None).
    """
    persona = load_persona(key)
    if persona is None:
        return None, None
    if now is None:
        now = datetime.datetime.now()
    continuity_note = build_reengagement_note(store_list) if not proactive_note else ""
    burst = _detect_proactive_burst(store_list) if not proactive_note else None
    if burst and not continuity_note:
        continuity_note = build_continuity_note(burst)
    if burst:
        opening_end = len(store_list)
        while opening_end > 0 and store_list[opening_end - 1][0] == "send":
            opening_end -= 1
        opening_rows = store_list[opening_end - len(burst):opening_end]
        continuity_note += "\n[발화자별 실제 내용] " + json.dumps({
            "학생인 네가 먼저 보낸 말": [
                {"시각": row[2] if len(row) > 2 else None, "내용": row[1]} for row in opening_rows],
            "이번에 선생님이 답한 말": latest_teacher_input(store_list),
        }, ensure_ascii=False)
        continuity_note += (
            "\n이번 답변은 위 선생님의 실제 말에 이어서 한다. 네가 선생님에게 했던 위로·칭찬을"
            " 선생님이 너에게 한 말로 뒤집어 답하지 않는다. 상대가 알려주지 않은 행동·장소·속마음은"
            " 사실로 붙이지 않는다. 네가 밖에서 돌아가고 있다고 말했다면, 새 근거 없이 실내 관찰을"
            " 덧붙이지 않는다. 가벼운 근황에는 그 근황에 어울리는 반응을 하고 새 사정을 캐묻지 않는다."
            " 네 기쁨·장난·고마움은 자유롭게 표현하되, 다른 학생이 새로 안심했다거나 무슨 말을 했다는"
            " 현장 반응을 근거 없이 덧붙여 대화를 진행시키지 않는다."
            " 답장이 늦었어도 처음 연락한 이유를 바꾸지 않는다. 그냥 생각나서 연락했다면 그렇게"
            " 이어가고, 새 물건·숨겨진 부탁·특별한 준비를 만들어 용건으로 내세우지 않는다."
            " 늦었다는 사과는 가볍게 받아주며, 계속 기다렸다거나 바쁜 시간을 특별히 내줬다는"
            " 근거 없는 전제를 붙이지 않는다. 사적인 대화에 의례적인 감사·접대 문구를 쌓지 않는다."
        )
    if not proactive_note:
        reply_context = build_reply_context_note(store_list, student_opening=bool(burst), persona=persona)
        if reply_context:
            continuity_note += "\n" + reply_context
        if "존댓말" in latest_teacher_input(store_list):
            end = len(store_list)
            while end > 0 and store_list[end - 1][0] == "send":
                end -= 1
            previous = opening_rows if burst else []
            if not burst:
                for row in reversed(store_list[:end]):
                    if row[0] != "recv" or len(previous) >= 5:
                        break
                    previous.append(row)
            evidence = [r[1] for r in previous if re.search(
                            r"(?:습니다|습니까|어요|아요|해요|예요|에요|세요|나요|신가요|인가요|까요|네요|군요|지요|거든요|답니다|다고요|다구요|죠)\s*[.!?…~☆♡♥]*$", r[1])]
            if evidence:
                continuity_note += (
                    "\n[실제 어미 확인] 네가 실제로 전송한 다음 문장에는 존댓말형 어미가 있다: "
                    + json.dumps(evidence, ensure_ascii=False)
                    + " 이 문장을 보낸 사실을 '내가 언제 존댓말을 썼어?'처럼 부정하지 않는다."
                    " 기본 어체를 어긴 실수라면 그 사실을 짧게 인정하고 돌아온다. 인정하는 답에"
                    " 다시 '무슨 소리야' 같은 부정 표현이나 근거 없는 변명을 붙이지 않는다."
                )
    if not proactive_note:
        intensity_note = build_emotion_intensity_note(store_list)
        if intensity_note:
            continuity_note += "\n" + intensity_note
        affection_note = build_affection_request_note(store_list)
        if affection_note:
            continuity_note += "\n" + affection_note
        if _conditional_teacher_visit(store_list):
            continuity_note += (
                "\n[방문 의향 - 조건부] 선생님은 기회나 시간이 생기면 방문하겠다는 뜻을 밝혔다."
                " 반갑게 기대할 수 있지만 날짜·약속 확정·준비 완료로 바꾸지 않는다. 다른 학생도 함께"
                " 기다리거나 만나기로 동의한 사실은 없다. 선생님의 조건을 존중하며 네 기대와 바람만 표현한다."
            )
    contents = build_history(store_list, limit=history_limit, now=now)
    if any(part.get('text', '').startswith('[대화 날짜:')
           for turn in contents for part in turn['parts']):
        continuity_note += (
            '\n[기록의 날짜와 약속] [대화 날짜]는 기록 시점이며 대사로 읽지 않는다. '
            '약속은 선생님의 실제 발화 날짜와 명시된 대상 날짜를 기준으로 해석한다. '
            '과거 기록의 오늘·아까는 그 기록 날짜 기준이며, 지난 일회성 방문 계획을 오늘 약속으로 옮기지 않는다. '
            '학생이 기다리겠다고 한 말만으로 선생님의 새 방문 약속이 확인된 것은 아니다. '
            '명시된 미래 날짜나 반복 일정은 원래 범위대로 기억하고, 이행·취소 여부가 없으면 지어내지 않는다.'
        )
    system_prompt = build_system_prompt(
        persona, now=now, wake_note=wake_note, proactive_note=proactive_note, event_note=event_note,
        continuity_note=continuity_note,
        user_text=latest_teacher_input(store_list),
    )
    if not contents and (wake_note or proactive_note or event_note):
        # 첫 대화부터 선톡/기상답장/기념일인 경우 등, 대화 기록이 비어있으면
        # Gemini 가 최소 한 개의 user turn 을 필요로 하므로 안전하게 채워준다.
        contents = [{
            "role": "user",
            "parts": [{"text": "(지금 상황과 발신 목적에 맞게 자연스럽게 말을 걸어라.)"}],
        }]
    return system_prompt, contents
