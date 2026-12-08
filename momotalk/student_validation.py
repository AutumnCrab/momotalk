"""Offline schema/schedule validation. Existing simulation warnings never rewrite data."""
import datetime as dt
import json
import re
from pathlib import Path
from momotalk.student_registry import valid_key
from momotalk.persona_features import BLOCKS, MAX_FIELD_CHARS
from momotalk.register_guard import register_policy
from momotalk.persona_text_rules import normalize_persona_messages, ADDRESS_CONTEXT_CUES

DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
TAGS = {None, "O", "X", "S", "W"}


def minute(value, end=False):
    if not isinstance(value, str) or not re.fullmatch(r"\d{2}:\d{2}", value):
        raise ValueError("expected HH:MM")
    h, m = map(int, value.split(":"))
    if end and h == 24 and m == 0:
        return 1440
    if not 0 <= h <= 23 or not 0 <= m <= 59:
        raise ValueError("time outside 00:00..23:59")
    return h * 60 + m


def _tag(entry):
    explicit = entry.get("tag") if isinstance(entry, dict) else None
    text = entry.get("text", "") if isinstance(entry, dict) else entry
    if explicit in ("S", "W"):
        return explicit
    if isinstance(text, str):
        marker = next((x for x in ("S", "W") if "(%s)" % x in text), None)
        if marker:
            return marker
    if explicit in ("O", "X"):
        return explicit
    if isinstance(text, str):
        return next((x for x in ("O", "X") if "(%s)" % x in text), None)
    return None


def _day_segments(activity, day):
    items = sorted((minute(k), v) for k, v in activity[DAYS[day]].items())
    if not items or items[0][0] != 0:
        yesterday = sorted((minute(k), v) for k, v in activity[DAYS[(day-1) % 7]].items())
        if yesterday:
            items.insert(0, (0, yesterday[-1][1]))
    return [(start, items[i+1][0] if i+1 < len(items) else 1440, entry)
            for i, (start, entry) in enumerate(items)]


def derive_awake(activity):
    """Derive explicit per-calendar-day awake ranges from S slots, including naps.

    Midnight continuations are split at 24:00 rather than guessing sleep hours.
    Input must explicitly mark sleep; validation rejects unrealistic all-awake weeks.
    """
    result = {}
    for d, key in enumerate(DAYS):
        spans = []
        for start, end, entry in _day_segments(activity, d):
            if _tag(entry) == "S":
                continue
            if spans and spans[-1][1] == start:
                spans[-1][1] = end
            else:
                spans.append([start, end])
        def fmt(m):
            return "%02d:%02d" % divmod(m, 60)
        result[key] = [fmt(a)+"-"+fmt(b) for a, b in spans if a < b]
    return result


def _awake_minutes(awake, day):
    result = [False] * 1440
    for offset in (-1, 0):
        key = DAYS[(day + offset) % 7]
        for part in awake[key]:
            a, b = part.split("-")
            start, end = minute(a), minute(b, end=True)
            if offset == 0:
                stop = 1440 if end < start else end
                for m in range(start, stop): result[m] = True
            elif end < start:
                for m in range(end): result[m] = True
    return result


def validate_persona(persona, registered=None, places=None, strict=False):
    errors, warnings = [], []
    def err(path, why): errors.append(path+": "+why)
    def warn(path, why): warnings.append(path+": "+why)
    if not isinstance(persona, dict):
        return {"ok": False, "errors": ["persona must be an object"], "warnings": []}
    for key in ("key", "name", "persona", "speech_style"):
        if not isinstance(persona.get(key), str) or not persona[key].strip(): err(key, "nonempty string required")
    if register_policy(persona) is None:
        (err if strict else warn)("speech_style", "basic register is unclear; declare 반말/존댓말 or speech_register")
    if not valid_key(persona.get("key")): err("key", "lowercase ASCII identifier required")
    birthday = persona.get("birthday")
    if birthday is not None:
        try:
            if isinstance(birthday, dict): month, day = int(birthday["month"]), int(birthday["day"])
            elif isinstance(birthday, str): month, day = map(int, birthday.split("-"))
            else: raise ValueError()
            dt.date(2000, month, day)
        except (ValueError, KeyError, TypeError): err("birthday", "expected real month/day")
    if strict and not birthday: err("birthday", "identity review required")
    terms = persona.get("address_terms")
    if not isinstance(terms, dict) or not terms.get("teacher"): err("address_terms.teacher", "teacher address required")
    contexts = persona.get('address_contexts', {})
    if not isinstance(contexts, dict):
        err('address_contexts', 'object required')
    else:
        for target, modes in contexts.items():
            if not isinstance(target, str) or not isinstance(terms, dict) or target not in terms:
                err('address_contexts.'+str(target), 'ordinary target address must be declared'); continue
            if not isinstance(modes, dict):
                err('address_contexts.'+target, 'context object required'); continue
            for mode, values in modes.items():
                if isinstance(values, str): values = [values]
                if mode not in ADDRESS_CONTEXT_CUES or not isinstance(values, list) or not values or not all(isinstance(x,str) and x for x in values):
                    err('address_contexts.'+target+'.'+mode, 'known context and nonempty address forms required')
    constraints = persona.get('speech_constraints') or {}
    fixed = constraints.get('fixed_expressions', {}) if isinstance(constraints, dict) else {}
    if not isinstance(fixed, dict) or not all(isinstance(k,str) and k and isinstance(v,str) and v for k,v in fixed.items()):
        err('speech_constraints.fixed_expressions', 'nonempty spelling-to-canonical-form map required')
    for field, _ in BLOCKS:
        value = persona.get(field)
        if value is not None and not isinstance(value, dict): err(field, "object required")
        if isinstance(value, dict) and len(json.dumps(value, ensure_ascii=False, separators=(",", ":"))) > MAX_FIELD_CHARS:
            err(field, "too long for runtime prompt budget")
    voice_reference = persona.get("few_shot_selection") == "voice_reference"
    if voice_reference and not persona.get("few_shot"):
        err("few_shot", "voice_reference requires expression examples")
    if strict:
        for field in ("speech_patterns", "speech_constraints", "teacher_relationship", "behavior_rules"):
            if not isinstance(persona.get(field), dict) or not persona[field]: err(field, "reviewed rules required")
        if not (persona.get("speech_constraints") or {}).get("avoid_overuse"): err("speech_constraints", "avoid_overuse rules required")
        if not persona.get("teacher_few_shot") and not (
                voice_reference and persona.get("few_shot")):
            err("teacher_few_shot", "representative teacher conversations or voice references required")
    for field in ("few_shot", "teacher_few_shot"):
        value = persona.get(field, [])
        if not isinstance(value, list): err(field, "array required"); continue
        seen = set()
        for i, ex in enumerate(value):
            at = "%s[%s]" % (field, i)
            if not isinstance(ex, dict): err(at, "object required"); continue
            if voice_reference and field == "few_shot" and ex.get("context"):
                err(at, "voice references must not contain story context")
            reply = ex.get("reply")
            if isinstance(reply, str): reply = [reply]
            if not isinstance(ex.get("user"), str) or not ex.get("user", "").strip(): err(at, "user text required")
            if not isinstance(reply, list) or not reply or not all(isinstance(x, str) and x.strip() for x in reply): err(at, "reply must contain nonempty strings"); continue
            context_text = (ex.get('user') if isinstance(ex.get('user'), str) else '') + ' ' + json.dumps(ex.get('context', ''), ensure_ascii=False)
            if normalize_persona_messages(persona, reply, context_text=context_text) != reply:
                warn(at, 'spoken example differs from configured address/spelling rules')
            sig = (ex.get("user"), tuple(reply))
            if sig in seen: warn(at, "duplicate conversation example")
            seen.add(sig)
            if field == "teacher_few_shot" and not ex.get("basis"): warn(at, "quote/inference provenance missing")
    activity, awake = persona.get("activity"), persona.get("awake")
    if not isinstance(activity, dict) or not isinstance(awake, dict):
        err("activity/awake", "weekly objects required")
        return {"ok": not errors, "errors": errors, "warnings": warnings}
    schedule_bad = False
    known = set(registered or []) | {persona.get("key")}
    for day in DAYS:
        slots = activity.get(day)
        if not isinstance(slots, dict) or not slots:
            err("activity."+day, "nonempty day required"); schedule_bad = True; continue
        for time, entry in slots.items():
            path = "activity.%s.%s" % (day, time)
            try: minute(time)
            except ValueError: err(path, "bad time"); schedule_bad = True
            if isinstance(entry, str):
                if strict: err(path, "new schedules require structured entries")
                continue
            if not isinstance(entry, dict): err(path, "object or legacy string required"); schedule_bad = True; continue
            if not isinstance(entry.get("text"), str) or not entry["text"].strip(): err(path, "text required")
            if entry.get("tag") not in TAGS: err(path, "unknown tag")
            if entry.get("place") is not None and not isinstance(entry["place"], str): err(path, "place must be string or null")
            elif places is not None and entry.get("place") is not None and entry["place"] not in places:
                (err if strict else warn)(path, "unreviewed place: "+entry["place"])
            companions = entry.get("with", [])
            if not isinstance(companions, list) or not all(isinstance(x, str) for x in companions): err(path, "with must be a list of keys")
            elif registered is not None:
                for peer in companions:
                    if peer not in known: (err if strict else warn)(path, "unregistered companion: "+peer)
                    if peer == persona.get("key"): err(path, "with cannot include self")
            remote = entry.get("remote_with", [])
            if not isinstance(remote, list) or not all(isinstance(x, str) for x in remote):
                err(path, "remote_with must be a list of keys")
            else:
                if len(set(remote)) != len(remote): err(path, "duplicate remote participant")
                for peer in remote:
                    if registered is not None and peer not in known:
                        (err if strict else warn)(path, "unregistered remote participant: "+peer)
                    if peer == persona.get("key"): err(path, "remote_with cannot include self")
                    if isinstance(companions, list) and peer in companions:
                        err(path, "a participant cannot be both physical and remote")
            fb = entry.get("weather_fallback")
            if fb is not None:
                if not isinstance(fb, dict) or not isinstance(fb.get("text"), str): err(path, "invalid weather_fallback")
                else:
                    if fb.get("tag") not in TAGS: err(path, "unknown weather fallback tag")
                    if places is not None and fb.get("place") is not None and fb["place"] not in places:
                        (err if strict else warn)(path, "unreviewed fallback place")
        windows = awake.get(day)
        if not isinstance(windows, list): err("awake."+day, "array required"); schedule_bad = True; continue
        for part in windows:
            try:
                a, b = part.split("-"); minute(a); minute(b, end=True)
            except (ValueError, AttributeError): err("awake."+day, "bad range"); schedule_bad = True
    if not schedule_bad:
        shapes = []
        for d, day in enumerate(DAYS):
            awake_mask = _awake_minutes(awake, d)
            sleep = 1440 - sum(awake_mask)
            if sleep < 240 or sleep > 840:
                (err if strict else warn)("awake."+day, "sleep outside broad 4..14h safety range (%d min)" % sleep)
            for a, b, entry in _day_segments(activity, d):
                if _tag(entry) == "S" and any(awake_mask[a:b]):
                    (err if strict else warn)("activity."+day, "S-tag overlaps awake (%02d:%02d)" % divmod(a, 60))
                elif strict and _tag(entry) != "S" and not all(awake_mask[a:b]):
                    err("activity."+day, "awake disagrees with non-sleep slot")
            shapes.append(json.dumps(activity[day], ensure_ascii=False, sort_keys=True))
        if len(set(shapes)) < 3:
            (err if strict else warn)("activity", "too little weekly variation; need at least 3 distinct days")
    return {"ok": not errors, "errors": errors, "warnings": warnings}
