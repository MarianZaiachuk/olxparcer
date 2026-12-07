"""
Deterministic canonical model classifier and title normalizer for OLX Deal Sniper.
Separates exact product versions/generations so market medians never mix tiers.
"""

from __future__ import annotations

import re

HOMOGLYPH_MAP = str.maketrans(
    {
        "а": "a",
        "е": "e",
        "і": "i",
        "о": "o",
        "р": "p",
        "с": "c",
        "х": "x",
        "у": "y",
        "к": "k",
        "т": "t",
        "н": "h",
        "м": "m",
        "в": "b",
    }
)

_LATIN_RE = re.compile(r"[a-z]")
_CYRILLIC_RE = re.compile(r"[а-яіїєґ]")

_CYRILLIC_ALIASES: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\bайфон\w*"), "iphone"),
    (re.compile(r"\bмакбук\w*"), "macbook"),
    (re.compile(r"\bайп[ае]д\w*"), "ipad"),
    (re.compile(r"\b(?:а[иі]рподс|е[иій]рподс)\w*"), "airpods"),
    (re.compile(r"\b(?:епл|эпл)\s*(?:вотч|воч)\w*|\bepple\s*watch\b"), "apple watch"),
    (re.compile(r"\b[еэ]кофлоу?\w*"), "ecoflow"),
    (re.compile(r"\bр[іи]вер\b"), "river"),
    (re.compile(r"\bдельта\b"), "delta"),
    (re.compile(r"\bбл[юу][еэ]тт?[іи]\b"), "bluetti"),
    (re.compile(r"\bплейстейш[еэ]?н\w*"), "playstation"),
    (re.compile(r"\bпс\s*5\b"), "ps5"),
    (re.compile(r"\bпс\s*4\b"), "ps4"),
    (re.compile(r"\bст[іи]м\s*дек\w*"), "steam deck"),
    (re.compile(r"\bн[іи]нтендо\b"), "nintendo"),
    (re.compile(r"\bсв[іи]т?ч\b"), "switch"),
    (re.compile(r"\bпро\b"), "pro"),
    (re.compile(r"\bмакс\b"), "max"),
    (re.compile(r"\bплюс\b"), "plus"),
    (re.compile(r"\bм[іи]н[іи]\b"), "mini"),
    (re.compile(r"\bультра\b"), "ultra"),
    (re.compile(r"\bсл[іи]м\b"), "slim"),
    (re.compile(r"\bклас[іи]к\b"), "classic"),
    (re.compile(r"\b(?:ейр|еір|эир|эйр)\b"), "air"),
]

_FALLBACK_NOISE_WORDS = {
    "продам",
    "продаю",
    "продаж",
    "новий",
    "нова",
    "нове",
    "б",
    "в",
    "бу",
    "б/в",
    "стан",
    "ідеал",
    "ідеальний",
    "ідеальному",
    "гарний",
    "терміново",
    "торг",
    "чохол",
    "apple",
    "sony",
    "приставка",
    "телефон",
    "смартфон",
    "ноутбук",
    "оригінал",
    "гарантія",
    "ігрова",
    "консоль",
    "портативна",
    "зарядна",
    "станція",
    "зарядная",
    "станция",
    "gb",
    "tb",
    "neverlock",
    "esim",
    "sim",
    "black",
    "white",
    "blue",
    "red",
    "gold",
    "pink",
    "green",
    "yellow",
    "graphite",
    "silver",
    "midnight",
    "starlight",
    "space",
    "gray",
    "grey",
    "desert",
    "natural",
    "titanium",
    "purple",
    "deep",
}

_STORAGE_TOKEN_RE = re.compile(r"^\d+(?:gb|tb|гб|тб)?/\d+(?:gb|tb|гб|тб)$|^\d+(?:gb|tb|гб|тб)$")

_COMPETITOR_STATION_BRANDS_RE = re.compile(
    r"\b(?:oukitel|aferiy|anker|allpowers|fossibot|jackery|pecron|zendure|flashfish|choetech|ctechi|dabbsson|growatt|marsriva)\b"
)
_ECOFLOW_NON_STATION_RE = re.compile(
    r"\b(?:blade|wave|glacier|alternator|powerstream|газонокосар\w*|сонячн\w*\s+панел\w*|солнечн\w*\s+панел\w*|solar\s+panel)\b"
)
_EXTRA_BATTERY_RE = re.compile(
    r"\b(?:extra\s+battery|smart\s+battery|додатков\w*\s+батаре\w*|доп\w*\s+батаре\w*|дополнительн\w*\s+батаре\w*)\b"
)

_RIVER_MOD_ORDER = ("mini", "max", "pro", "plus")
_DELTA_MOD_ORDER = ("mini", "classic", "max", "pro", "ultra", "plus")


def _fix_mixed_script_word(word: str) -> str:
    if _LATIN_RE.search(word) and _CYRILLIC_RE.search(word):
        return word.translate(HOMOGLYPH_MAP)
    return word


def normalize_title_text(title: str) -> str:
    """
    Normalizes an OLX title across Cyrillic aliases, Turkish dotted-I,
    anti-moderation homoglyphs, and joined model suffixes.
    """
    if not title:
        return ""

    text = title.replace("İ", "i").replace("ı", "i").lower().replace("\u0307", "")
    # Replace punctuation/quotes/slashes with spaces, keeping dots inside decimals (e.g. 12.9, 13.3)
    text = re.sub(r"(?<!\d)\.(?!\d)", " ", text)
    text = re.sub(r"[^\w\s.]", " ", text)

    words = [_fix_mixed_script_word(w) for w in text.split()]
    text = " ".join(words)

    for pattern, replacement in _CYRILLIC_ALIASES:
        text = pattern.sub(replacement, text)

    # Split joined model tokens safely without breaking m1..m5, a16, ps5, eb3a, 256gb, 600w
    text = re.sub(r"\b(\d{1,2})(pro|max|plus|mini|ultra|air|slim|classic)\b", r"\1 \2", text)
    text = re.sub(r"\b(pro)(max)\b", r"\1 \2", text)
    text = re.sub(r"\b(max)(plus)\b", r"\1 \2", text)
    text = re.sub(r"\b(pro|se|ultra|river|delta|series)(\d{1,2})\b", r"\1 \2", text)

    return re.sub(r"\s+", " ", text).strip()


def _extract_ecoflow(text: str) -> str | None:
    has_ecoflow_line = bool(re.search(r"\becoflow\s+(?:river|delta)\b", text))
    if _COMPETITOR_STATION_BRANDS_RE.search(text) and not has_ecoflow_line:
        return None
    if _ECOFLOW_NON_STATION_RE.search(text):
        return None

    has_ecoflow = bool(re.search(r"\becoflow\b", text))
    extra_battery = bool(_EXTRA_BATTERY_RE.search(text))

    river_match = re.search(r"\briver\b(?:\s+(260|288|370|600|2|3)\b)?", text)
    if river_match and (
        has_ecoflow
        or river_match.group(1) is not None
        or re.search(r"\briver\s+(?:mini|max|pro|plus)\b", text)
    ):
        gen = river_match.group(1)
        tail_tokens = text[river_match.end() :].split()[:4]
        mods_found: set[str] = set()
        for tok in tail_tokens:
            if tok in _RIVER_MOD_ORDER:
                mods_found.add(tok)
            elif re.match(r"^\d+(?:wh|w|вт|ah)$", tok) or tok in {"gen4", "lifepo4"}:
                break
        parts = ["ecoflow", "river"]
        if gen:
            parts.append(gen)
        for mod in _RIVER_MOD_ORDER:
            if mod in mods_found:
                parts.append(mod)
        if extra_battery:
            parts.extend(["extra", "battery"])
        return " ".join(parts)

    delta_match = re.search(r"\bdelta\b", text)
    if delta_match and (
        has_ecoflow or re.search(r"\bdelta\s+(?:2|3|mini|classic|max|pro|ultra|plus)\b", text)
    ):
        tail_tokens = text[delta_match.end() :].split()[:5]
        gen: str | None = None
        mods_found: set[str] = set()
        for tok in tail_tokens:
            if tok in {"2", "3"} and gen is None:
                gen = tok
            elif tok in _DELTA_MOD_ORDER:
                mods_found.add(tok)
            elif (
                tok in {"extra", "battery", "lifepo4"}
                or re.match(r"^\d+(?:wh|w|вт|ah)$", tok)
            ):
                break
        parts = ["ecoflow", "delta"]
        if gen:
            parts.append(gen)
        for mod in _DELTA_MOD_ORDER:
            if mod in mods_found:
                parts.append(mod)
        if extra_battery:
            parts.extend(["extra", "battery"])
        return " ".join(parts)

    return None


def _extract_bluetti(text: str) -> str | None:
    if not re.search(r"\bbluetti\b", text):
        return None
    if re.search(r"\b(?:панел\w*|panel\w*)\b", text):
        return None

    m = re.search(
        r"\bbluetti\b.*?\b(eb\d+[a-z]*|ac\d+[a-z]*|ep\d+[a-z]*|elite\s*\d+(?:\s*v\d+)?|apex\s*\d+|handsfree\s*\d+|b\d+[a-z]*)\b",
        text,
    )
    if not m:
        return None
    model = re.sub(r"\s+", " ", m.group(1)).strip()
    return f"bluetti {model}"


def _extract_iphone(text: str) -> str | None:
    if not re.search(r"\biphone\b", text):
        return None
    if re.search(r"\b(?:android|андроид|андроїд)\b", text):
        return None

    # Handle "iphone 16 e" -> "iphone 16e"
    normalized_iphone = re.sub(r"\biphone\s+(1[5-8])\s+e\b", r"iphone \1e", text)

    m = re.search(
        r"\biphone\s+(1[1-8]e?)\b(?:\s+(pro\s+max|pro|plus|mini|air))?",
        normalized_iphone,
    )
    if m:
        gen = m.group(1)
        mod = m.group(2)
        if mod:
            mod = re.sub(r"\s+", " ", mod).strip()
            return f"iphone {gen} {mod}"
        return f"iphone {gen}"

    se_m = re.search(r"\biphone\s+(se(?:\s*(?:2020|2022|2|3))?|xs\s*max|xs|xr|x)\b", normalized_iphone)
    if se_m:
        variant = re.sub(r"\s+", " ", se_m.group(1)).strip()
        return f"iphone {variant}"

    return None


def _extract_macbook(text: str) -> str | None:
    if not re.search(r"\bmacbook\b", text):
        return None

    line_m = re.search(r"\bmacbook(?:\s+\d+(?:\.\d+)?)?\s+(air|pro)\b", text)
    line: str | None = line_m.group(1) if line_m else None
    if line is None:
        if re.search(r"\bair\b", text):
            line = "air"
        elif re.search(r"\bpro\b", text) and not re.search(r"\bm[1-5]\s+pro\b", text):
            line = "pro"

    chip_m = re.search(r"\b(m[1-5])(?:\s+(pro|max|ultra))?\b", text)
    chip: str | None = None
    if chip_m:
        chip = chip_m.group(1)
        if chip_m.group(2):
            chip = f"{chip} {chip_m.group(2)}"
    elif re.search(r"\b(?:intel|i[3579]|201[5-9])\b", text):
        chip = "intel"

    if not line and not chip:
        return None

    size: str | None = None
    if line == "pro":
        size_m = re.search(r"\b(13|14|15|16)(?:\.\d+)?\b(?!\s*(?:gb|tb|гб|тб|ram|ssd))", text)
        if size_m:
            size = size_m.group(1)
    elif line == "air" and re.search(r"\b15(?:\.\d+)?\b(?!\s*(?:gb|tb|гб|тб|ram|ssd))", text):
        size = "15"

    parts = ["macbook"]
    if line:
        parts.append(line)
    if size:
        parts.append(size)
    if chip:
        parts.append(chip)
    return " ".join(parts)


def _extract_ipad(text: str) -> str | None:
    if not re.search(r"\bipad\b", text):
        return None

    if re.search(r"\bipad\s+pro\b", text):
        size_m = re.search(r"\b(11|12\.9|13)\b", text)
        chip_m = re.search(r"\b(m[1-5])\b", text)
        parts = ["ipad", "pro"]
        if size_m:
            parts.append(size_m.group(1))
        if chip_m:
            parts.append(chip_m.group(1))
        elif re.search(r"\b(?:a1[0-9]{3}|201[5-9])\b", text):
            parts.append("legacy")
        return " ".join(parts)

    if re.search(r"\bipad\s+air\b", text):
        parts = ["ipad", "air"]
        if re.search(r"\b13(?:\.\d+)?\b", text):
            parts.append("13")
        chip_m = re.search(r"\b(m[1-4])\b", text)
        if chip_m:
            parts.append(chip_m.group(1))
        else:
            gen_m = re.search(r"\bipad\s+air\s+(?:11|13\s+)?([3-7])(?:th)?\b", text)
            if gen_m:
                gen_num = gen_m.group(1)
                gen_to_chip = {"5": "m1", "6": "m2", "7": "m3"}
                parts.append(gen_to_chip.get(gen_num, gen_num))
        return " ".join(parts)

    if re.search(r"\bipad\s+mini\b", text):
        if re.search(r"\ba17\b", text):
            return "ipad mini 7"
        gen_m = re.search(r"\bipad\s+mini\s+([4-7])(?:th)?\b", text)
        if gen_m:
            return f"ipad mini {gen_m.group(1)}"
        return "ipad mini"

    if re.search(r"\ba16\b", text):
        return "ipad 11"

    gen_m = re.search(r"\bipad\s+(?:gen\s*)?(\d{1,2})(?:th)?\b", text)
    if gen_m:
        gen = gen_m.group(1)
        if gen in {"8", "9", "10", "11", "12"}:
            return f"ipad {gen}"

    return None


def _extract_apple_watch(text: str) -> str | None:
    if not re.search(r"\bapple\s+watch\b", text):
        return None

    ultra_m = re.search(r"\bultra(?:\s+(2|3))?\b", text)
    if ultra_m:
        return f"apple watch ultra {ultra_m.group(1)}" if ultra_m.group(1) else "apple watch ultra"

    se_m = re.search(r"\bse(?:\s+(2|3))?\b", text)
    if se_m:
        return f"apple watch se {se_m.group(1)}" if se_m.group(1) else "apple watch se"

    series_m = re.search(
        r"\bapple\s+watch\s+(?:series\s+|s)?(4|5|6|7|8|9|10|11)\b(?!\s*mm)",
        text,
    )
    if series_m:
        return f"apple watch {series_m.group(1)}"

    return None


def _extract_airpods(text: str) -> str | None:
    if not re.search(r"\bairpods\b", text):
        return None

    if re.search(r"\bairpods\s+max\b", text):
        if re.search(r"\b(?:max\s+2|usb\s*c|usbc|2024)\b", text):
            return "airpods max 2"
        return "airpods max"

    pro_m = re.search(r"\bairpods\s+pro(?:\s+(2|3))?\b", text)
    if pro_m:
        return f"airpods pro {pro_m.group(1)}" if pro_m.group(1) else "airpods pro"

    gen_m = re.search(r"\bairpods\s+(2|3|4|5)\b", text)
    if gen_m:
        gen = gen_m.group(1)
        if gen == "4" and re.search(r"\banc\b", text):
            return "airpods 4 anc"
        return f"airpods {gen}"

    return None


def _extract_playstation(text: str) -> str | None:
    if re.search(r"\b(?:playstation|ps)\s*5\b|\bps5\b", text):
        if re.search(r"\bpro\b", text):
            return "ps5 pro"
        is_slim = bool(re.search(r"\bslim\b", text))
        is_digital = bool(re.search(r"\bdigital\b", text))
        if is_slim and is_digital:
            return "ps5 slim digital"
        if is_slim:
            return "ps5 slim"
        if is_digital:
            return "ps5 digital"
        return "ps5"

    if re.search(r"\b(?:playstation|ps)\s*4\b|\bps4\b", text):
        if re.search(r"\bpro\b", text):
            return "ps4 pro"
        if re.search(r"\bslim\b", text):
            return "ps4 slim"
        return "ps4"

    return None


def _extract_handheld(text: str) -> str | None:
    if re.search(r"\bsteam\s+deck\b", text):
        if re.search(r"\boled\b", text):
            return "steam deck oled"
        return "steam deck"

    if re.search(r"\bnintendo\s+switch\b|\bswitch\s+(?:oled|lite|2)\b", text):
        if re.search(r"\bswitch\s+2\b", text):
            return "nintendo switch 2"
        if re.search(r"\boled\b", text):
            return "nintendo switch oled"
        if re.search(r"\blite\b", text):
            return "nintendo switch lite"
        return "nintendo switch"

    return None


def extract_model_key(title: str) -> str | None:
    """
    Extracts a strict canonical model key from a listing title or search query.
    Returns None when the title is too ambiguous, accessory-only, or competitor spam.
    """
    text = normalize_title_text(title)
    if not text:
        return None

    for extractor in (
        _extract_ecoflow,
        _extract_bluetti,
        _extract_iphone,
        _extract_macbook,
        _extract_ipad,
        _extract_apple_watch,
        _extract_airpods,
        _extract_playstation,
        _extract_handheld,
    ):
        key = extractor(text)
        if key:
            return key

    return None


def clean_title_for_stats(title: str) -> str:
    """
    Returns the canonical model key when recognized, otherwise falls back to
    normalized non-noise tokens preserving version numbers.
    """
    canonical = extract_model_key(title)
    if canonical:
        return canonical

    text = normalize_title_text(title)
    tokens: list[str] = []
    for raw_word in text.split():
        word = raw_word.strip("/")
        if not word or word in _FALLBACK_NOISE_WORDS:
            continue
        if _STORAGE_TOKEN_RE.match(word):
            continue
        tokens.append(word)
        if len(tokens) == 4:
            break

    return " ".join(tokens) if tokens else title[:20].lower().strip()


_DISPLAY_TOKENS = {
    "ecoflow": "EcoFlow",
    "bluetti": "Bluetti",
    "iphone": "iPhone",
    "macbook": "MacBook",
    "ipad": "iPad",
    "airpods": "AirPods",
    "apple": "Apple",
    "watch": "Watch",
    "ps5": "PS5",
    "ps4": "PS4",
    "steam": "Steam",
    "deck": "Deck",
    "nintendo": "Nintendo",
    "switch": "Switch",
    "river": "River",
    "delta": "Delta",
    "pro": "Pro",
    "max": "Max",
    "plus": "Plus",
    "mini": "Mini",
    "ultra": "Ultra",
    "slim": "Slim",
    "digital": "Digital",
    "classic": "Classic",
    "air": "Air",
    "se": "SE",
    "oled": "OLED",
    "lite": "Lite",
    "anc": "ANC",
    "intel": "Intel",
    "legacy": "Legacy",
    "extra": "Extra",
    "battery": "Battery",
    "m1": "M1",
    "m2": "M2",
    "m3": "M3",
    "m4": "M4",
    "m5": "M5",
    "xs": "XS",
    "xr": "XR",
    "x": "X",
}


def format_model_label(model_key: str | None) -> str | None:
    """Formats a canonical lowercase model key into a clean display label."""
    if not model_key:
        return None
    formatted: list[str] = []
    for tok in model_key.split():
        if tok in _DISPLAY_TOKENS:
            formatted.append(_DISPLAY_TOKENS[tok])
        elif re.match(r"^(eb|ac|ep|b)\d+[a-z]*$", tok):
            formatted.append(tok.upper())
        else:
            formatted.append(tok)
    return " ".join(formatted)
