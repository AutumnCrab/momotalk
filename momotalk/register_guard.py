"""Profile-based speech-register checks and one bounded, content-preserving repair."""
import json
import re

_QUOTES = re.compile(r"'[^'\n]*'|\"[^\"\n]*\"|‘[^’\n]*’|“[^”\n]*”")
_WORDS = re.compile(r"[가-힣]+")
_NOUNS_WITH_YO = {'필요', '중요', '수요', '개요', '주요', '풍요', '동요', '민요', '가요', '요요'}
_INNER_HONORIFIC = re.compile(
    r'말씀|여쭙|여쭤|뵙|뵈(?:러|면|니|고|어)|뵐(?:게|까)|뵀'
    r'|(?:계|하|되|주|오|보|드|으|주무|잡수)(?:시(?:면|니|고|는|던|겠|지|기)'
    r'|셔(?:서|도|야|$)|셨(?:어|으|다|던|겠|지)|실(?:래|지|까|거|때|수|분|$)'
    r'|신(?:데|지|다|게|걸|건|거|것|가|$))'
    r'|드리(?:고|는|면|겠|지)|드려(?:서|도|$)|드릴(?:게|까|$)|드린|드렸')
_DEFERENTIAL = re.compile(r'드리|드려|드릴|드린|드렸|뵙|뵈|뵐|뵀|여쭙|여쭤')
_REFERENT = re.compile(r'(?<![가-힣])([가-힣]+?)(께서|한테|에게|께|이|가|을|를)(?=\s|[,，]|$)')
INFORMAL_REGISTER_INSTRUCTION = (
    '반말에서는 문장 끝뿐 아니라 선생님을 높이는 문장 중간의 존경·겸양 표현도 편한 말로 바꾼다. '
    '말씀해주시니까 → 말해주니까, 챙겨주셔서 → 챙겨줘서, 계시면 → 있으면, 드릴게 → 줄게처럼 쓴다. '
    '선생님 호칭과 감정은 유지한다. 직접 인용문과 제삼자를 높여 말하는 부분은 유지한다.'
)
_CASUAL = re.compile(
    r"(?:했어|았어|었어|였어|됐어|겠어|있어|없어|할게|줄게|볼게|할까|볼까|줄까|할래|볼래|"
    r"싶어|겠지|잖아|거든|거야|거지|구나|그랬네|좋네|맞네|하네|하겠네|일세|하게나|"
    r"고마워|미안|안녕|괜찮아|좋아|싫어|몰라|알아|먹어|쉬어|뭐해|생각해|바빠|졸려|피곤해|어디야|"
    r"맞아|그래|아냐|아니야|해줘|알려줘|도와줘|잘자|다녀와|먹자|쉬자|가자|보자|하자|만나자|놀자|"
    r"겠다|한다|된다|같다|아니다|괜찮다|좋다|없다|있다|힘들어|귀찮아|아파|무서워|걱정돼|"
    r"기뻐|행복해|감사해|반가워|기다려|않아|그렇네|야지|겠네|돼|인가|지내|어때|뭐야|어딨어|"
    r"실래|을래|줄래|갈래|올래|을게|올게|갈게|쉴게|했니|먹었니|잤니|어땠니|"
    r"걱정마|하지마|다치지마|조심해|싶다|미안하다|고맙다)$")


FORMAL_DECLARATIVES_INSTRUCTION = (
    '평서문은 ~입니다/~습니다/~ㅂ니다로 끝낸다. '
    '평서문의 ~군요/~네요/~어요/~죠도 이 설정에서는 합니다체로 바꾼다. '
    '예: "선생님도 식사 중이시군요." → "선생님도 식사 중이십니다." '
    '질문의 어떠셨나요/인가요와 인사의 보내세요/주무세요는 유지한다. '
    '짧은 감탄사와 단답은 그대로 가능하다.'
)


class RegisterCorrectionError(RuntimeError):
    pass


def register_policy(persona):
    if not isinstance(persona, dict) or not isinstance(persona.get('speech_style'), str):
        return None
    style = persona['speech_style']
    head = '.'.join(style.split('.')[:2])
    informal, polite = head.find('반말'), head.find('존댓말')
    if persona.get('speech_register') in ('informal', 'polite'):
        mode = persona['speech_register']
    elif re.search(r'존댓말(?:을|은)?\s*(?:하지|쓰지|사용하지)\s*않', style):
        mode = 'informal'
    elif re.search(r'반말(?:을|은)?\s*(?:하지|쓰지|사용하지)\s*않', style):
        mode = 'polite'
    elif informal >= 0 and (polite < 0 or informal < polite):
        mode = 'informal'
    elif polite >= 0:
        mode = 'polite'
    else:
        return None
    constraints = persona.get('speech_constraints') or {}
    exceptions = constraints.get('register_exceptions', []) if isinstance(constraints, dict) else []
    terms = persona.get('address_terms') or {}
    teacher_terms = {'선생님', '선생', '주인님'}
    third_party_terms = {'할머니', '할아버지', '어머니', '아버지', '엄마', '아빠', '부모님', '교장선생님'}
    fragments = {persona.get('name', ''), '아', '앗', '어', '음', '저', '그', '네', '후후', '와아', '니하하', '그런데', '누구나'}
    if persona.get('key') == 'neru':
        fragments.add('요')  # The greeting "Yo", not the ending of a polite verb.
    if isinstance(terms, dict):
        for target, value in terms.items():
            values = {x for x in (value if isinstance(value, list) else [value]) if isinstance(x, str)}
            fragments.update(values)
            (teacher_terms if target == 'teacher' else third_party_terms).update(values)
    return {
        'mode': mode, 'style': head, 'fragments': fragments,
        'name': persona.get('name', ''), 'teacher_terms': teacher_terms, 'third_party_terms': third_party_terms,
        'exceptions': [x for x in exceptions if isinstance(x, str) and x] if isinstance(exceptions, list) else [],
        'formal_declaratives': mode == 'polite' and '평서문' in style and '합니다체' in style,
        'formal_register': mode == 'polite' and isinstance(constraints, dict) and constraints.get('formal_register') is True,
        'emotion_switch': mode == 'polite' and '극도로 격해지면' in style and '반말' in style,
    }


def _polite_ending(word):
    if word.endswith('요') and word not in _NOUNS_WITH_YO:
        return True
    if word.endswith(('습니다', '습니까', '십시오', '죠')):
        return True
    # 갑니다/합니까 등의 종성 ㅂ을 확인한다. '비키니다' 같은 명사+다는 제외한다.
    match = re.search(r'([가-힣])(?:니다|니까)$', word)
    return bool(match and (ord(match.group(1)) - 0xAC00) % 28 == 17)


def _recipient_honorific(policy, sentence):
    """Catch clear recipient honorifics, retaining explicitly attributed third-party respect."""
    own_names = {'나', '내', '저', '제', '본인', policy.get('name', '')}
    for word_match in _WORDS.finditer(sentence):
        word = word_match.group()
        match = _INNER_HONORIFIC.search(word)
        if not match:
            continue
        prefix = sentence[:word_match.start() + match.start()]
        prefix_words = _WORDS.findall(prefix)
        if prefix_words:
            person = prefix_words[-1]
            if ((person in policy['third_party_terms'] or person.endswith(('님', '선배')))
                    and person not in policy['teacher_terms'] | own_names):
                continue
        deferential = bool(_DEFERENTIAL.search(word) or re.fullmatch(r'말씀(?:을|이|은|도|대로)?', word))
        referents = []
        for ref in _REFERENT.finditer(prefix):
            name, particle = ref.groups()
            if (particle in ('이', '가', '께서')
                    or (deferential and particle in ('께', '에게', '한테'))
                    or (deferential and particle in ('을', '를')
                        and (name in policy['third_party_terms'] or name.endswith(('님', '선배'))))):
                referents.append(name)
        if referents and referents[-1] not in policy['teacher_terms'] | own_names:
            continue
        return True
    return False


def register_violations(policy, messages):
    if not policy:
        return []
    violations = []
    for text in messages:
        clean = _QUOTES.sub('', text)
        for allowed in policy['exceptions']:
            clean = re.sub(re.escape(allowed) + r'(?=[\s,，.!?…~☆♡♥]|$)', '', clean)
        for sentence in re.findall(r'[^.!?。！？\n]+[.!?。！？]*', clean):
            if policy['mode'] == 'informal' and _recipient_honorific(policy, sentence):
                violations.append(sentence.strip())
                continue
            words = _WORDS.findall(sentence)
            if not words:
                continue
            while len(words) > 1 and words[-1] in policy['teacher_terms']:
                words.pop()
            word = words[-1]
            if word in policy['fragments'] or word in _NOUNS_WITH_YO:
                continue
            polite = _polite_ending(word)
            if policy['mode'] == 'informal':
                wrong = polite
            else:
                emotional = policy['emotion_switch'] and re.search(r'[!?？！]{2,}', text)
                wrong = not polite and not emotional and bool(_CASUAL.search(word) or word == '응')
                if policy['formal_declaratives'] and polite and word.endswith('요'):
                    question = bool(re.search(r'[?？]', sentence)) or word.endswith(('나요', '까요', '가요'))
                    wrong = not question and not word.endswith(('세요', '봬요', '뵈어요', '잘자요'))
                if policy['formal_register'] and polite and word.endswith(('요', '죠')):
                    wrong = True
            if wrong:
                violations.append(sentence.strip())
    return violations


def formal_register_instruction(policy):
    """Keep generation and repair consistent with the configured ending exceptions."""
    exceptions = policy.get('exceptions', [])
    forbidden = [x for x in ('세요', '해요', '네요', '군요', '나요', '죠') if x not in exceptions]
    text = '평서문 ~입니다/~습니다, 질문 ~입니까/~십니까, 요청 ~주십시오를 쓴다.'
    if forbidden:
        text += ' ' + '/'.join('~' + x for x in forbidden) + '는 질문과 끝인사에서도 쓰지 않는다.'
    if exceptions:
        text += ' 허용 예외 표현·어미 ' + json.dumps(exceptions, ensure_ascii=False) + '는 교정하지 않고 그대로 유지한다.'
    return text + ' 짧은 감탄사·단답은 그대로 가능하다.'


def enforce_register(policy, messages, rewrite):
    """Use no repair for valid output, and exactly one repair for a detected mismatch."""
    indices = [i for i, text in enumerate(messages) if register_violations(policy, [text])]
    if not indices:
        return messages
    selected = [messages[i] for i in indices]
    target = ('격식 존댓말(~입니다/~습니다/~습니까/~십시오)' if policy['formal_register'] else
              '합니다체 평서문과 존댓말 질문·인사' if policy['formal_declaratives'] else
              '친근한 반말' if policy['mode'] == 'informal' else '자연스러운 존댓말')
    instruction = (
        '대화를 이어가는 작업이 아니라 한국어 문장 편집이다. 입력 대사에 답하지 않는다. '
        '어체만 교정하며 대상 어체는 ' + target + '이다. '
        '사실·장소·인물·시제·감정·의도·말풍선 수를 유지하고 새 사건·설명·약속을 추가하지 않는다. '
        '원문의 이름·호칭·수치는 그대로 둔다. 선생님이라는 호칭 때문에 존댓말 어미를 붙이지 않는다. '
        '원문의 단어와 문장 구조를 가능한 한 그대로 복사하고 필요한 말끝과 동사만 고친다. '
        '원문에 없는 장난·여운·웃음·수식어·새 문장을 덧붙이지 않는다. '
        '직접 인용문과 짧은 감탄사는 유지한다. '
        '허용되는 예외 표현: ' + json.dumps(policy['exceptions'], ensure_ascii=False) + '. '
        '출력은 {"messages":["..."]} JSON 객체 하나다.'
    )
    if policy['formal_register']:
        instruction += (' ' + formal_register_instruction(policy)
                        + ' 원문 복사보다 격식 어미로의 변환을 우선하며 동사 활용도 필요한 만큼 고친다.'
                        ' 편집 예: "갑자기 왜 그러세요?" → "갑자기 왜 그러십니까?"')
    elif policy['formal_declaratives']:
        instruction += ' ' + FORMAL_DECLARATIVES_INSTRUCTION
    elif policy['mode'] == 'informal':
        instruction += ' ' + INFORMAL_REGISTER_INSTRUCTION
    instruction += ' 검출된 위반 문장: ' + json.dumps(register_violations(policy, selected), ensure_ascii=False) + '. 이 문장의 위반 어미를 실제로 바꾼다.'
    contents = [{'role': 'user', 'parts': [{'text': json.dumps({'messages': selected}, ensure_ascii=False)}]}]
    try:
        corrected = rewrite(instruction, contents)
    except Exception:
        raise RegisterCorrectionError('Register correction request failed') from None
    if (not isinstance(corrected, list) or len(corrected) != len(selected)
            or not all(isinstance(s, str) and s.strip() for s in corrected)):
        raise RegisterCorrectionError('Register correction failed validation')
    corrected = [_keep_punctuation(old, new) for old, new in zip(selected, corrected)]
    if (any(_sentence_count(new) > _sentence_count(old)
            or _QUOTES.findall(new) != _QUOTES.findall(old) for old, new in zip(selected, corrected))
            or register_violations(policy, corrected)):
        raise RegisterCorrectionError('Register correction failed validation')
    result = list(messages)
    for i, text in zip(indices, corrected):
        result[i] = text
    return result


def _sentence_count(text):
    pieces = re.split(r'[.!?。！？…]+', _QUOTES.sub('', text))
    return sum(bool(re.search(r'[\w가-힣]', piece)) for piece in pieces)


def _keep_punctuation(original, corrected):
    tail = re.search(r'[.!?。！？…~☆♡♥]+\s*$', original)
    if tail:
        return corrected.rstrip().rstrip('.!?。！？…~☆♡♥') + tail.group().rstrip()
    return corrected
