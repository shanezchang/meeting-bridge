"""Zero-latency local verification of business-critical facts on finalized captions.

Checks numbers/magnitudes, currencies, percentages, and strong negation polarity
between source and translated text without calling any external model or delaying
outgoing speech. Designed for high precision (minimal false alarms on idiomatic
translations) and high recall on costly business mistakes (500 vs 5000, $ vs RMB,
dropped percentages, flipped negations).
"""
import re

# --- Strip non-quantitative idioms/dates before numeric extraction ---
_ZH_NON_QTY = re.compile(
    r'(?:星期|礼拜|周)[一二三四五六日天]|'
    r'(?:1[0-2]|0?[1-9]|十[一二]|[一二三四五六七八九十])月|'
    r'第[一二三四五六七八九十百\d]+|'
    r'一下|一点|一般|一定|一起|一样|一直|一会儿?|一些|一次|一方面|一步|一度|一贯|一再|一并|一致|'
    r'万一|万分|千千万万|百忙|半天|两下'
)
_EN_NON_QTY = re.compile(
    r'\b(?:first|second|third|fourth|fifth|1st|2nd|3rd|once|twice|one another|one more|one moment)\b',
    re.IGNORECASE,
)
# Skip digits embedded inside alphanumeric brand/code tokens like B2B, Q3, v1.2, 24/7.
_CODE_TOKEN = re.compile(r'\b(?:[A-Za-z]+\d+[A-Za-z0-9.\-]*|\d+/\d+|v\d+(?:\.\d+)+)\b', re.IGNORECASE)

# --- Arabic numbers with optional magnitude suffix (EN k/m/b or ZH 万/亿/千/百) ---
_ARABIC_NUM = re.compile(
    r'(?<![A-Za-z0-9.])(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d+))?'
    r'\s*(billion|million|thousand|hundred|千万|百万|十万|[万亿千百]|[kmb](?![a-z]))?',
    re.IGNORECASE,
)
_SCALE_MAP = {
    'hundred': 100.0, '百': 100.0,
    'thousand': 1_000.0, '千': 1_000.0, 'k': 1_000.0,
    '万': 10_000.0,
    '十万': 100_000.0,
    'million': 1_000_000.0, '百万': 1_000_000.0, 'm': 1_000_000.0,
    '千万': 10_000_000.0,
    'billion': 1_000_000_000.0, '亿': 100_000_000.0, 'b': 1_000_000_000.0,
}

# --- Pure Chinese numeral sequences ---
_ZH_DIGIT = {'零': 0, '〇': 0, '一': 1, '二': 2, '两': 2, '三': 3, '四': 4, '五': 5, '六': 6, '七': 7, '八': 8, '九': 9}
_ZH_UNIT = {'十': 10, '百': 100, '千': 1000}
_ZH_BIG = {'万': 10_000, '亿': 100_000_000}
_ZH_NUM_RE = re.compile(r'[一二两三四五六七八九十百千万亿零〇]+(?:点[零〇一二三四五六七八九]+)?')

# --- Pure English number words ---
_EN_SMALL = {
    'zero': 0, 'one': 1, 'two': 2, 'three': 3, 'four': 4, 'five': 5,
    'six': 6, 'seven': 7, 'eight': 8, 'nine': 9, 'ten': 10,
    'eleven': 11, 'twelve': 12, 'thirteen': 13, 'fourteen': 14, 'fifteen': 15,
    'sixteen': 16, 'seventeen': 17, 'eighteen': 18, 'nineteen': 19,
    'twenty': 20, 'thirty': 30, 'forty': 40, 'fifty': 50,
    'sixty': 60, 'seventy': 70, 'eighty': 80, 'ninety': 90,
}
_EN_SCALE = {'hundred': 100, 'thousand': 1_000, 'million': 1_000_000, 'billion': 1_000_000_000}
_EN_NUM_WORD = (
    r'(?:zero|one|two|three|four|five|six|seven|eight|nine|ten|'
    r'eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|'
    r'twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|hundred|thousand|million|billion)'
)
_EN_NUM_RE = re.compile(
    rf'\b{_EN_NUM_WORD}(?:[\s\-]+(?:and[\s\-]+)?{_EN_NUM_WORD})*(?:\s+point(?:\s+{_EN_NUM_WORD})+)?\b',
    re.IGNORECASE,
)

# --- Percentages ---
_PCT_ARABIC = re.compile(r'(\d+(?:\.\d+)?)\s*(?:%|percent\b|per\s+cent\b)', re.IGNORECASE)
_PCT_ZH = re.compile(r'百分之\s*([一二两三四五六七八九十百零〇.\d]+)')
_PCT_EN_WORD = re.compile(rf'\b({_EN_NUM_WORD}(?:[\s\-]+{_EN_NUM_WORD})*)\s+(?:percent|per\s+cent)\b', re.IGNORECASE)
_ZH_DISCOUNT = re.compile(r'[一二三四五六七八九\d](?:\.\d)?折')

# --- Currencies ---
_CURRENCY_RULES = (
    ('HKD', re.compile(r'HK\$|\bHKD\b|港币|港元', re.IGNORECASE)),
    ('EUR', re.compile(r'€|\bEUR\b|\beuros?\b|欧元', re.IGNORECASE)),
    ('GBP', re.compile(r'£|\bGBP\b|\bpounds?\b|英镑', re.IGNORECASE)),
    ('JPY', re.compile(r'\bJPY\b|\byen\b|日元', re.IGNORECASE)),
    ('USD', re.compile(r'US\$|(?<![A-Z])\$(?=\s*\d)|\bUSD\b|\bdollars?\b|美元|美金|美刀', re.IGNORECASE)),
    ('CNY', re.compile(r'[¥￥]|\b(?:RMB|CNY|yuan)\b|人民币|(?<![美欧港日台新加澳])元(?![素旦气帅宵])', re.IGNORECASE)),
)

# --- Strong business negations (phatic idioms stripped first) ---
_PHATIC_IGNORE = re.compile(
    r'没问题|不要客气|不客气|不用谢|不好意思|没事儿?|没关系|不错|差不多|不得不|不仅|不只|不光|不但|无所谓|不要紧|'
    r"\b(?:no problem|not bad|no worries|don't worry|don't mention it|not only|never mind|can't wait|no doubt)\b",
    re.IGNORECASE,
)
_ZH_NEG = re.compile(
    r'不是|不能|不行|不可以|不要|不需要|没有|无法|没法|不接受|不同意|不支持|'
    r'不含|不包括|不包含|不提供|不会|绝不|拒绝|禁止|并未|尚未|还没有|不再'
)
_EN_NEG = re.compile(
    r"\b(?:not|no|never|none|neither|nor|without|excluding|exclude|excludes|excluded|"
    r"cannot|unable|unavailable|impossible|refuse|refuses|refused|decline|declines|declined|"
    r"reject|rejects|rejected|disagree|discontinue|prohibit|prohibited|ban|banned|"
    r"cancel|canceled|cancelled|forbid|forbidden|non-\w+|"
    r"don't|doesn't|didn't|won't|wouldn't|can't|couldn't|shouldn't|isn't|aren't|wasn't|weren't|"
    r"haven't|hasn't|hadn't|ain't)\b",
    re.IGNORECASE,
)


def _parse_zh_number(token: str) -> float | None:
    if not token:
        return None
    if '点' in token:
        int_part, frac_part = token.split('点', 1)
        base = _parse_zh_number(int_part) if int_part else 0.0
        if base is None:
            return None
        frac_digits = []
        for ch in frac_part:
            if ch not in _ZH_DIGIT:
                return None
            frac_digits.append(str(_ZH_DIGIT[ch]))
        return float(f'{int(base)}.{"".join(frac_digits)}') if frac_digits else base

    # Guard bare unit words like "十" or "百" or "万" without digits only if meaningless.
    if token in ('百', '千', '万', '亿'):
        return None

    total = 0
    section = 0
    num = 0
    last_unit = 1
    has_digit = False
    for ch in token:
        if ch in _ZH_DIGIT:
            num = _ZH_DIGIT[ch]
            has_digit = True
        elif ch in _ZH_UNIT:
            unit = _ZH_UNIT[ch]
            if num == 0 and unit == 10 and not has_digit:
                num = 1
            section += num * unit
            num = 0
            last_unit = unit
            has_digit = True
        elif ch in _ZH_BIG:
            big = _ZH_BIG[ch]
            section += num
            if section == 0:
                section = 1
            total += section * big
            section = 0
            num = 0
            last_unit = big
            has_digit = True
    # Handle colloquial trailing digit like "一万五" (= 15000) or "三百五" (= 350).
    if num and last_unit >= 100 and '零' not in token and '〇' not in token:
        section += num * (last_unit // 10)
    else:
        section += num
    val = total + section
    return float(val) if has_digit and val > 0 else None


def _parse_en_number(phrase: str) -> float | None:
    words = [w for w in re.split(r'[\s\-]+', phrase.lower().strip()) if w and w != 'and']
    if not words:
        return None
    if 'point' in words:
        idx = words.index('point')
        int_val = _parse_en_number(' '.join(words[:idx])) if idx > 0 else 0.0
        if int_val is None:
            return None
        frac = []
        for w in words[idx + 1:]:
            if w in _EN_SMALL and _EN_SMALL[w] < 10:
                frac.append(str(_EN_SMALL[w]))
            else:
                return None
        return float(f'{int(int_val)}.{"".join(frac)}') if frac else int_val

    total = 0
    current = 0
    seen = False
    for w in words:
        if w in _EN_SMALL:
            current += _EN_SMALL[w]
            seen = True
        elif w == 'hundred':
            current = (current or 1) * 100
            seen = True
        elif w in _EN_SCALE:
            total += (current or 1) * _EN_SCALE[w]
            current = 0
            seen = True
    val = total + current
    return float(val) if seen and val > 0 else None


def _is_significant(val: float) -> bool:
    """Keep business-significant numbers (>= 3 or any non-integer decimal) to avoid 'a/one/two' noise."""
    return val >= 3.0 or (val > 0.0 and abs(val - round(val)) > 1e-6)


def _extract_percentages(text: str) -> list[float]:
    vals = []
    for m in _PCT_ARABIC.finditer(text):
        vals.append(float(m.group(1)))
    for m in _PCT_ZH.finditer(text):
        raw = m.group(1)
        try:
            vals.append(float(raw))
        except ValueError:
            parsed = _parse_zh_number(raw)
            if parsed is not None:
                vals.append(parsed)
    for m in _PCT_EN_WORD.finditer(text):
        parsed = _parse_en_number(m.group(1))
        if parsed is not None:
            vals.append(parsed)
    return vals


def _extract_numbers(text: str) -> list[float]:
    cleaned = _CODE_TOKEN.sub(' ', text)
    cleaned = _ZH_NON_QTY.sub(' ', cleaned)
    cleaned = _EN_NON_QTY.sub(' ', cleaned)
    # Remove percentage expressions from plain number check so they aren't double-reported.
    cleaned = _PCT_ARABIC.sub(' ', cleaned)
    cleaned = _PCT_ZH.sub(' ', cleaned)
    cleaned = _PCT_EN_WORD.sub(' ', cleaned)
    # Normalize "X点半" -> "X 30" and "HH:MM" -> "HH MM" for clean time comparison.
    cleaned = re.sub(r'(\d{1,2}):(\d{2})', r'\1 \2', cleaned)
    cleaned = re.sub(r'([一二两三四五六七八九十]+)点半', r'\1 30', cleaned)

    values = []
    # 1. Arabic numbers (with optional scale suffix).
    for m in _ARABIC_NUM.finditer(cleaned):
        num_str = m.group(1).replace(',', '')
        if m.group(2):
            num_str += '.' + m.group(2)
        val = float(num_str)
        suffix = (m.group(3) or '').lower()
        if suffix in _SCALE_MAP:
            val *= _SCALE_MAP[suffix]
        if _is_significant(val):
            values.append(val)
    cleaned = _ARABIC_NUM.sub(' ', cleaned)

    # 2. Chinese numeral sequences.
    for m in _ZH_NUM_RE.finditer(cleaned):
        val = _parse_zh_number(m.group(0))
        if val is not None and _is_significant(val):
            values.append(val)

    # 3. English number words.
    for m in _EN_NUM_RE.finditer(cleaned):
        val = _parse_en_number(m.group(0))
        if val is not None and _is_significant(val):
            values.append(val)

    return values


def _numbers_match(a: list[float], b: list[float]) -> bool:
    if len(a) != len(b):
        return False
    sa = sorted(a)
    sb = sorted(b)
    for x, y in zip(sa, sb):
        tol = max(1e-6, 1e-4 * max(abs(x), abs(y)))
        if abs(x - y) > tol:
            return False
    return True


def _extract_currencies(text: str) -> set[str]:
    found = set()
    # Mask matched currencies in priority order so HK$ isn't also counted as USD, and 美元 not as 元.
    masked = text
    for code, pattern in _CURRENCY_RULES:
        if pattern.search(masked):
            found.add(code)
            masked = pattern.sub(' ', masked)
    return found


def _has_strong_negation(text: str, is_zh: bool) -> bool:
    stripped = _PHATIC_IGNORE.sub(' ', text)
    return bool(_ZH_NEG.search(stripped) if is_zh else _EN_NEG.search(stripped))


def check_critical_mismatch(leg: str, source: str, translation: str) -> list[str]:
    """Return short Chinese warning labels for high-confidence critical fact mismatches.

    Returns an empty list when facts align or when either side is empty.
    """
    src = (source or '').strip()
    dst = (translation or '').strip()
    if not src or not dst:
        return []

    src_is_zh = leg == 'me'
    dst_is_zh = not src_is_zh
    issues: list[str] = []

    # 1. Percentages (skip Chinese "打八折" -> "20% off" idiomatic conversion).
    src_pct = _extract_percentages(src)
    dst_pct = _extract_percentages(dst)
    has_zh_discount = bool(_ZH_DISCOUNT.search(src if src_is_zh else dst))
    if (src_pct or dst_pct) and not has_zh_discount and not _numbers_match(src_pct, dst_pct):
        issues.append('百分比')

    # 2. Numbers / magnitudes (skip if Chinese discount idiom shifted numbers like 8折 -> 20%).
    src_nums = _extract_numbers(src)
    dst_nums = _extract_numbers(dst)
    if (src_nums or dst_nums) and not has_zh_discount and not _numbers_match(src_nums, dst_nums):
        issues.append('数字')

    # 3. Currencies.
    src_cur = _extract_currencies(src)
    dst_cur = _extract_currencies(dst)
    if (src_cur or dst_cur) and src_cur != dst_cur:
        issues.append('币种')

    # 4. Strong negation polarity flip.
    if _has_strong_negation(src, src_is_zh) != _has_strong_negation(dst, dst_is_zh):
        issues.append('否定')

    return issues


def format_mismatch_badge(issues: list[str], lang: str = 'zh') -> str:
    """Format mismatch labels for inline transcript display and status banner."""
    if not issues:
        return ''
    if lang == 'en':
        from duologue.i18n import ISSUE_LABELS_EN
        labels = [ISSUE_LABELS_EN.get(i, i) for i in issues]
        return f'Check: {" / ".join(labels)}'
    return f'核对：{"/".join(issues)}'
