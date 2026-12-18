"""Bilingual dimensional commands with a bounded model fallback for paraphrases."""

import re
from unicodedata import normalize

from .layout import Edit

_ROOM = re.compile(r"(?<![a-z0-9])(?:([nesw])[-_ ]?(\d{1,3})(?!\d)|\[([a-z0-9]+)\])", re.I)
_LOCK = r"固定构件|fixed elements|承重墙|柱网|柱子|承重柱|核心筒|电梯井|楼梯间|柱位|(?:column|grid|core|lift shaft)s?\b"
_HALL = r"走道|走廊|过道|通道|corridor|aisle|hallway"
_WALL = r"隔墙|分隔墙|共墙|墙体|分户墙|partition|shared wall"
_DOOR = r"门|door|entrance|entry"
_BALANCE = r"平均|均衡|平衡|均匀|差距|差异|差不多|一样大|大小一致|匀一匀|equal|even|balance|disparit|similar size|same size"
_SMALL = r"缩小|缩窄|变小|减小|小一|调小|减少|收窄|窄一|压缩|smaller|shrink|narrow|decrease|reduce"
_BIG = r"增大|加大|改大|调大|扩大|扩充|大点|大一|变大|宽敞|增(?:加|宽)|拓宽|加宽|放大|宽一|more space|roomier|larger|bigger|wider|widen|enlarge|expand|grow|increase"
_MOVE = r"移|调|挪|改|放|shift|move|slide|adjust|relocate|set|make|resize"
_UNIT = r"平方(?:米)?|平米|㎡|m\s*2|sq\.?\s*m|%|毫米|厘米|公分|公尺|mm|cm|米|met(?:er|re)s?|m"
_METRIC = re.compile(r"(?<![a-z\d])([+-]?(?:\d+(?:\.\d+)?|\.\d+))\s*(" + _UNIT + r")?(?!\d)")
_DIR = {
    "北": "N",
    "上": "N",
    "南": "S",
    "下": "S",
    "东": "E",
    "右": "E",
    "西": "W",
    "左": "W",
    "north": "N",
    "south": "S",
    "east": "E",
    "west": "W",
    "up": "N",
    "down": "S",
    "left": "W",
    "right": "E",
}


def _direction(text):
    match = re.search(
        r"(?:向|往|朝|偏|侧移|移到|移至)\s*([东西南北左右上下])|([东西南北左右上下])(?:移|挪)|\b(north|south|east|west|left|right|up|down)(?:wards?)?\b",
        text,
    )
    return _DIR[next(x for x in match.groups() if x)] if match else ""


def _metric(text):
    cleaned = _ROOM.sub(" ", text).replace("半米", "0.5米").replace("half a meter", "0.5m")
    cleaned = re.sub(
        r"([一二两三四五六七八九])(?=米|平方|平米)",
        lambda m: str("零一二三四五六七八九".index(m[1].replace("两", "二"))),
        cleaned,
    )
    match = _METRIC.search(cleaned)
    if not match:
        return None, ""
    number = float(match[1])
    unit = match[2] or ""
    return number / (
        {"毫米": 1000, "mm": 1000, "厘米": 100, "公分": 100, "cm": 100}.get(unit, 1)
    ), unit


def _fallback(text, keys, choose):
    if not choose:
        raise ValueError(
            "Try ‘Balance flat areas’, ‘Enlarge E05 by 3 m²’ or ‘Move the N01 door north by 0.3 m’."
        )
    options = ["other", "balance", "grow", "shrink", "door", "widen", "narrow"]
    result = choose(
        "Layout",
        "layout_intent",
        "Classify the requested floor layout edit. Use balance to reduce differences in flat areas. "
        "Use grow or shrink only for a named flat, door for relocating a flat entry, widen or narrow for corridors. "
        "Use other for questions or unsupported edits. Never alter structural constraints.",
        {"request": text, "flat_ids": keys},
        {"action": options},
    )
    action = result.get("action")
    if action not in options or action == "other":
        raise ValueError("Specify an area, entrance or corridor change.")
    return action


def parse_layout(prompt, choose=None, *, editing=False, aliases=None):
    text = normalize("NFKC", prompt).strip(" .!。！")
    if aliases:

        def room_token(match):
            raw = match[1] or match[2]
            if (
                raw.upper() not in aliases.values()
                and raw not in aliases
                and len(raw) > 1
                and len(set(raw)) > 1
            ):
                return match[0]
            return "[" + aliases.get(raw.upper(), raw.upper()) + "]"

        text = re.sub(
            r"(?i:房间|room\s+)([A-Za-z]+|\d+)(?![A-Za-z\d])|(?<![a-zA-Z])([A-Z]{1,8})(?![a-zA-Z0-9])(?=房|的|和|与|之间|扩大|缩小|\s|$)",
            room_token,
            text,
        )
    text = text.lower()
    if (
        re.fullmatch(
            r"(?:撤销|回退|退回|undo)(?:上一步|上一[次步](?:修改)?|最近一次修改| last(?: edit)?| layout)?",
            text,
        )
        and editing
    ):
        return "undo"
    if re.search(
        r"重置(?:户型|布局|平面)|恢复(?:原始|初始|原来|原图)|reset (?:the )?(?:plan|layout)|restore (?:the )?original",
        text,
    ):
        return "reset"
    if re.search(_LOCK, text):
        if re.search(
            r"(?:拆|删|改动|调整|移动|挪动|remove|move|shift|relocate|delete|change)\s*(?:所有|这些|the |a )?(?:"
            + _LOCK
            + r")|(?:"
            + _LOCK
            + r")\s*(?:向|往|移|挪|拆|删除)",
            text,
        ) and not re.search(r"不要|不许|禁止|do not|don't", text):
            raise ValueError(
                "Columns, the grid and the core are locked. Choose a partition, flat entrance or corridor."
            )
        if re.search(r"识别|哪些|查看|显示|identify|show|detect|what", text) and not re.search(
            _BIG + "|" + _SMALL + "|" + _BALANCE, text
        ):
            return "structure"
    hint = _ROOM.search(text) or re.search(
        _HALL
        + "|"
        + _WALL
        + r"|面积|户型|房间|平面布局|布局优化|优化布局|layout|rooms?|flats?|apartments?",
        text,
    )
    if not hint:
        return None
    if re.search(r"3d|建模|三维|mep|布管|建[造设].*层|storeys?|stories", text) and not re.search(
        _BALANCE + "|" + _SMALL + "|" + _BIG, text
    ):
        return None
    if re.search(
        r"撤销|重置|取消|不(?:要|用)(?:调整|改|移动|扩)|do not|don't|\?", text
    ) and not re.search(r"保持|固定|不动|不变", text):
        return None
    if not re.search(
        _BIG
        + "|"
        + _SMALL
        + "|"
        + _BALANCE
        + "|"
        + _MOVE
        + r"|优化|改善|重新|平米|平方|调配|给|宽度|m2|optim|reorganize|redistribute|room for|rearrange",
        text,
    ):
        if not _ROOM.search(text) or not re.search(_DOOR + "|" + _WALL, text):
            return None

    commands = []
    prior = ()
    for phrase in re.split(
        r"[,;。\n]|然后|同时|并且|再把|并(?=将|把|调|扩|缩|移|挪|加|让)|\band (?=(?:move|shift|make|enlarge|widen|increase|reduce|adjust|narrow|balance|expand)\b)",
        text,
    ):
        phrase = phrase.strip()
        if not phrase:
            continue
        if re.search(r"保持|保留|不动|不变|keep |preserve ", phrase) and not re.search(
            _BIG + "|" + _SMALL + "|" + _BALANCE, phrase
        ):
            continue
        keys = tuple(
            dict.fromkeys(
                name.upper() if name else f"{a.upper()}{int(n):02d}"
                for a, n, name in _ROOM.findall(phrase)
                if not name or name.upper() not in ("IFC", "ARC", "MEP")
            )
        )
        hall = re.search(_HALL, phrase)
        wing = re.search(
            r"([东西南北])(?:侧|翼|区|边|向)|\b(north|south|east|west)(?:ern)?\s+(?:wing|corridor|hall)",
            phrase,
        )
        w = _DIR[wing[1] or wing[2]] if wing else ""
        if not keys and not hall and re.search(_DOOR + "|" + _WALL, phrase):
            keys = prior
        if keys:
            prior = keys
        number, unit = _metric(phrase)
        direction = _direction(phrase)
        smaller = re.search(_SMALL, phrase)
        bigger = re.search(_BIG, phrase)
        if re.search(_BALANCE, phrase) or re.search(
            r"优化.*(?:布局|户型)|optim[izs]+e.*layout", phrase
        ):
            commands.append(Edit("balance", keys, w))
        elif hall:
            if keys and not w and not aliases:
                w = keys[0][0]
            absolute = re.search(r"到|至|宽度为|净宽为?|设为|\bto\b|\bwide\b", phrase) or (
                number is not None and number >= 1.5 and not re.search(r"\bby\b", phrase)
            )
            if absolute and number is not None:
                commands.append(Edit("corridor", wing=w, value=number))
            else:
                commands.append(
                    Edit(
                        "widen",
                        wing=w,
                        value=(0.3 if number is None else number) * (-1 if smaller else 1),
                    )
                )
        elif re.search(_DOOR, phrase):
            commands.append(
                Edit("door", keys, value=0.35 if number is None else number, direction=direction)
            )
        elif re.search(_WALL, phrase):
            if not direction and re.search(_BALANCE, text):
                continue
            if not direction:
                raise ValueError("Specify the direction to move the shared wall.")
            commands.append(
                Edit("wall", keys, value=0.35 if number is None else number, direction=direction)
            )
        elif keys and (smaller or bigger or number is not None):
            sign = -1 if smaller else 1
            if len(keys) > 2:
                raise ValueError("Resize one flat at a time or ask to balance adjoining flats.")
            absolute = number is not None and (
                re.search(r"到|至|设为|面积为|\bto\b", phrase)
                or (not smaller and not bigger and unit != "%")
            )
            action = "percent" if unit == "%" or number is None else "area" if absolute else "add"
            commands.append(
                Edit(
                    action,
                    keys,
                    value=(5 if number is None else number) * (1 if action == "area" else sign),
                )
            )
        elif re.search(_LOCK + r"|固定|结构|保持|不变|不动|keep|preserve|without", phrase):
            continue
        elif keys or re.search(r"面积|户型|房间|layout|rooms?|flats?|apartments?", phrase):
            action = _fallback(phrase, keys, choose)
            commands.append(
                {
                    "balance": Edit("balance", keys, w),
                    "grow": Edit("percent", keys, value=5),
                    "shrink": Edit("percent", keys, value=-5),
                    "door": Edit("door", keys, value=0.35, direction=direction),
                    "widen": Edit("widen", wing=w, value=0.3),
                    "narrow": Edit("widen", wing=w, value=-0.3),
                }[action]
            )
    return commands or None
