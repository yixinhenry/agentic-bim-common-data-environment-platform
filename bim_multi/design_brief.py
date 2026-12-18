"""Resolve the user's design brief. Never turn a drawing label into a storey count."""

import re
from dataclasses import dataclass

from .coordination import STOREY
from .live_design import DesignError


@dataclass(frozen=True)
class Brief:
    mode: str
    storeys: int | None
    height: float = STOREY


@dataclass(frozen=True)
class View:
    dimension: str
    layer: str
    level: int | None


def _numbers(text):
    text = re.sub(r"(?i)(?:[A-Z_]+[-_]?\d+|[23]\s*D)", " ", text)
    digits = {v: i for i, v in enumerate("零一二三四五六七八九")}
    digits["两"] = 2
    found = set(re.findall(r"(?<![\d.])\d+(?!\d|\.\d)", text))
    for token in re.findall("[零一二三四五六七八九两十]+", text):
        if "十" in token:
            a, _, b = token.partition("十")
            found.add(str(10 * digits.get(a, 1) + digits.get(b, 0)))
        elif len(token) == 1:
            found.add(str(digits[token]))
    words = "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split()
    values = {word: i for i, word in enumerate(words)}
    values["single"] = 1
    values["one hundred"] = 100
    if "一百" in text:
        found.add("100")
    for i, word in enumerate(
        "first second third fourth fifth sixth seventh eighth ninth tenth".split(), 1
    ):
        values[word] = i
    values["a dozen"] = 12
    for n, word in enumerate(
        "twenty thirty forty fifty sixty seventy eighty ninety".split(), 2
    ):
        values[word] = n * 10
        for i in range(1, 10):
            values[word + " " + words[i]] = n * 10 + i
    normalized = text.lower().replace("-", " ")
    for word, value in values.items():
        if re.search(r"\b" + word + r"\b", normalized):
            found.add(str(value))
    return sorted(found)


def interpret(prompt, previous, choose):
    text = prompt.strip()
    # The model may select only numbers present in this request, or explicitly
    # retain the last specification for a follow-up about the same drawing.
    floors = ["unspecified", *_numbers(text)]
    heights = ["unspecified", *dict.fromkeys(re.findall(r"(?<!\d)\d+(?:\.\d+)?", text))]
    if previous and previous.storeys:
        floors.append("unchanged")
    views = (
        [
            f"show_{d}_{layer}"
            for d in ("2d", "3d", "current")
            for layer in ("arc", "mep", "both", "current")
        ]
        if previous and previous.storeys
        else []
    )
    options = {
        "action": ["arc", "mep", "layout", "continue", "stop", "status", "other", *views],
        "storeys": floors,
        "height_m": heights,
    }
    args = choose(
        "Planner",
        "interpret_design",
        "Understand the user's request in any language. arc = turn a floor plan into a "
        "3D building. mep = design services then build the 3D model. layout = edit the "
        "current 2D plan, including qualitative requests about room sizes, area distribution, "
        "partitions, doors or corridor widths. For layout use unspecified for both numbers. "
        "continue = answer a "
        "clarification or revise this study. stop/status apply to this live design. "
        "To only switch views, use a show action if available, with storeys set to "
        "the requested level number or unspecified. 'both' means federated. "
        "Use other for unrelated chat, project actions or questions. Only use a storey "
        "count explicitly requested by the user. Never use drawing names, room counts, "
        "a level identifier, heights or 2D/3D as the number of storeys. Use unspecified "
        "if absent, unchanged only for revisions. Set height_m only for an explicit "
        "floor-to-floor height in metres. Do not guess.",
        {"request": text, "prior": vars(previous) if previous else None},
        options,
    )
    action = args["action"]
    if action in views:
        _, dimension, layer = action.split("_")
        level = args["storeys"]
        return View(dimension, layer, int(level) if level.isdigit() else None)
    if action in ("other", "status", "stop", "layout"):
        return action
    if action == "continue":
        if not previous:
            return "other"
        action = previous.mode
    raw = args["storeys"]
    count = (
        previous.storeys
        if raw == "unchanged"
        else (None if raw == "unspecified" else int(raw))
    )
    height = (
        (previous.height if previous else STOREY)
        if args["height_m"] == "unspecified"
        else float(args["height_m"])
    )
    if count is not None and not 1 <= count <= 100:
        raise DesignError(
            "The live viewer supports 1 to 100 storeys. Please specify a count in that range."
        )
    if not 2.8 <= height <= 12:
        raise DesignError("Specify a floor-to-floor height between 2.8 and 12 metres.")
    return Brief(action, count, height)
