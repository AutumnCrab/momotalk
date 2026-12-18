"""Literal persona spellings and address forms, without another model request."""
import re
from .student_registry import display_names

_QUOTES = re.compile(r"('[^'\n]*'|\"[^\"\n]*\"|‘[^’\n]*’|“[^”\n]*”)")
_PARTICLE_PAIRS = [('은', '는'), ('이', '가'), ('을', '를'), ('과', '와'),
                   ('이랑', '랑'), ('이나', '나'), ('으로', '로')]
_PARTICLES = sorted({x for pair in _PARTICLE_PAIRS for x in pair}
                    | {'에게서', '한테서', '에게', '한테', '의', '도', '만', '부터', '까지', '처럼', '보다', '하고'},
                    key=len, reverse=True)
_TITLES = ('쨩', '짱', '씨', '양', '님', '선배', '부장님', '부장', '회장', '사장', '실장', '과장', '사원', '언니')
ADDRESS_CONTEXT_CUES = {
    'first_meeting': r'처음만|처음대면|첫대면|초면',
    'historical': r'과거|예전|그시절|1학년때|당시',
    'maid': r'메이드|주인님',
    'school_uniform': r'교복',
    'formal': r'공식자리|공적인자리|공개석상|동료들앞에서|여럿앞에서|공식적인자리',
    'crisis': r'위험|다쳤|다치|조종당|고통|죽|부상|위기|비명',
    'naming': r'이름|호칭|명칭|표기|어떻게불러|뭐라고불러',
    'teasing': r'놀리|놀려|놀릴|장난|안경',
    'sarcasm': r'비꼬|빈정|말다툼|싸우는장면',
}


def last_request_text(contents):
    for row in reversed(contents or []):
        if row.get('role') == 'user':
            return '\n'.join(p.get('text', '') for p in row.get('parts', []) if isinstance(p.get('text'), str))[-1000:]
    return ''


def active_address_contexts(persona, context_text):
    text = re.sub(r'\s+', '', context_text or '')
    try:
        names = display_names()
    except (OSError, ValueError, TypeError, AttributeError):
        names = {}
    active = {}
    contexts = persona.get('address_contexts') or {}
    if not isinstance(contexts, dict):
        return active
    for target, variants in contexts.items():
        if not isinstance(target, str) or not isinstance(variants, dict):
            continue
        if target != 'teacher' and names.get(target, target) not in text:
            continue
        for mode, aliases in variants.items():
            if mode in ADDRESS_CONTEXT_CUES and re.search(ADDRESS_CONTEXT_CUES[mode], text):
                values = aliases if isinstance(aliases, list) else [aliases]
                if values and all(isinstance(x, str) and x for x in values):
                    active.setdefault(target, {})[mode] = values
    return active


def transform_unquoted(text, transform):
    return ''.join(part if _QUOTES.fullmatch(part) else transform(part)
                   for part in _QUOTES.split(text))


def _particle(name, particle):
    last = name[-1:]
    final = (ord(last) - 0xAC00) % 28 if last and '가' <= last <= '힣' else 0
    for consonant, vowel in _PARTICLE_PAIRS:
        if particle in (consonant, vowel):
            return consonant if final and not (consonant == '으로' and final == 8) else vowel
    return particle


def normalize_persona_messages(persona, messages, context_text=''):
    if not isinstance(persona, dict):
        return messages
    context_text = context_text or ''
    terms = persona.get('address_terms') or {}
    if not isinstance(terms, dict):
        terms = {}
    try:
        names = {'teacher': '선생', **display_names()}
    except (OSError, ValueError, TypeError, AttributeError):
        names = {'teacher': '선생'}
    replacements, allowed = {}, {}
    for target, value in terms.items():
        aliases = value if isinstance(value, list) else [value]
        aliases = [x for x in aliases if isinstance(x, str) and x]
        if not aliases:
            continue
        for alias in aliases:
            allowed[re.sub(r'\s+', '', alias)] = alias
        name = names.get(target)
        if name:
            for candidate in [name] + [name + suffix for suffix in _TITLES]:
                replacements[re.sub(r'\s+', '', candidate)] = aliases[0]
        for alias in aliases:
            if alias.endswith(('쨩', '짱')):
                replacements[re.sub(r'\s+', '', alias[:-1] + '짱')] = alias
    replacements.update(allowed)
    # Only explicitly requested/identified scenes admit their non-default forms.
    for variants in active_address_contexts(persona, context_text).values():
        for aliases in variants.values():
            for alias in aliases:
                replacements[re.sub(r'\s+', '', alias)] = alias
    # Longest aliases are matched together so '큰 시로코쨩' is not rewritten as '시로코'.
    pattern = None
    if replacements:
        alternatives = ['\\s*'.join(map(re.escape, name)) for name in sorted(replacements, key=len, reverse=True)]
        pattern = re.compile(r'(?<!\w)(?P<name>' + '|'.join(alternatives) + r')'
                             r'(?P<particle>' + '|'.join(_PARTICLES) + r')?(?P<tail>은|는|도|만)?(?!\w)')
    constraints = persona.get('speech_constraints') or {}
    fixed = constraints.get('fixed_expressions', {}) if isinstance(constraints, dict) else {}

    def normalize(text):
        # A spelling/name discussion is not an act of addressing that person.
        naming = bool(re.search(r'이름|호칭|명칭|표기|<Key>', context_text + text))
        if pattern and not naming:
            def address(match):
                raw_name = re.sub(r'\s+', '', match['name'])
                rest = re.sub(r'\s+', '', text[match.start():])
                # An unfamiliar ending must not make a valid spaced title match only its name.
                if any(alias != raw_name and alias.startswith(raw_name) and rest.startswith(alias)
                       for alias in allowed):
                    return match.group(0)
                new = replacements[raw_name]
                return new + _particle(new, match['particle'] or '') + (match['tail'] or '')
            text = pattern.sub(address, text)
        if isinstance(fixed, dict):
            for old, new in fixed.items():
                if not isinstance(old, str) or not old or not isinstance(new, str) or not new:
                    continue
                if new.endswith('~'):
                    expression = re.compile(r'(?<!\w)' + re.escape(old)
                                            + r'(?!\w)(?P<waves>[~～〜]*)(?P<punct>[,.!?，。！？]*)(?P<space>\s*)')
                    def stretch(match):
                        waves = '~' * max(1, len(match['waves']))
                        space = match['space'] or (' ' if match['punct'] and match.end() < len(text) else '')
                        return new[:-1] + waves + space
                    text = expression.sub(stretch, text)
                else:
                    text = re.sub(r'(?<!\w)' + re.escape(old) + r'(?!\w)', lambda _: new, text)
        if persona.get('key') == 'neru' and not naming:
            text = re.sub(r'(?<!\w)야[,，!！\s]*(?=선생(?:은|이|도)?(?:[^\w]|$))', '', text)
            text = re.sub(r'(?<!\w)(선생(?:[,.!?，。！？…~]+\s*|\s+))선생은\s+', r'\1', text)
        return text
    return [transform_unquoted(text, normalize) for text in messages]
