"""Menu identity and eligibility rules for recommendation rounds."""

from .catalog import normalize

FILTERS = ("required_tags", "preferred_tags", "excluded_tags", "excluded_names")


class Menu:
    def __init__(self, foods):
        self.by_ref = {"id:" + food["id"]: food for food in foods}
        self.by_name = {
            normalize(name): ref
            for ref, food in self.by_ref.items()
            for name in [food["name"], *food["aliases"]]
        }

    def reference(self, name):
        key = normalize(name)
        return self.by_name.get(key, "name:" + key)

    def canonical(self, ref):
        return self.reference(ref[5:]) if ref.startswith("name:") else ref

    def item(self, ref, labels):
        if ref in self.by_ref:
            return self.by_ref[ref]
        return {
            "id": None,
            "name": labels.get(ref, ref[5:]),
            "tags": [],
            "enabled": True,
        }


def new_round(menu: Menu, candidates: list[str] | None) -> dict:
    """Keep the first spelling for each distinct temporary candidate."""
    labels = {}
    if candidates is not None:
        for name in candidates:
            if normalize(name):
                labels.setdefault(menu.reference(name), name.strip())
    return {
        "candidates": None if candidates is None else list(labels),
        "labels": labels,
        "seen": [],
        **{key: [] for key in FILTERS},
    }


def add_filters(menu: Menu, state: dict, params: dict) -> None:
    """Rerolls inherit all restrictions from the current round."""
    for key in FILTERS:
        canonicalize = menu.reference if key == "excluded_names" else normalize
        extra = [
            canonicalize(value) for value in params.get(key, []) if normalize(value)
        ]
        state[key] = list(dict.fromkeys([*state[key], *extra]))


def _empty_reason(action: str, all_blocked: bool, blocked_by_tag: bool) -> str:
    if all_blocked:
        if blocked_by_tag:
            return "这些候选都被你的菜品或标签禁选排除了，要换几个选项吗？"
        return "这几样你都设成了不吃，要换几个选项吗？"
    if action == "reroll":
        return "这一轮没有其他符合条件的菜了，可以重新选菜或放宽条件。"
    return "没有符合条件的菜，请补充候选或放宽条件。"


def best_candidates(
    menu: Menu, prefs: dict, state: dict, action: str
) -> tuple[list[tuple[str, int]], str | None]:
    """Apply constraints and vetoes before ranking by preferred-tag overlap."""
    candidates = state["candidates"]
    pool = (
        menu.by_ref
        if candidates is None
        else dict.fromkeys(map(menu.canonical, candidates))
    )
    excluded = set(map(menu.canonical, state["excluded_names"] + state["seen"]))
    required = set(state["required_tags"])
    preferred = set(state["preferred_tags"])
    forbidden = set(state["excluded_tags"])
    options = []
    best_score = -1
    blocked = 0
    blocked_by_tag = False
    for ref in pool:
        food = menu.item(ref, state["labels"])
        tags = {normalize(tag) for tag in food["tags"]}
        if (
            not food["enabled"]
            or ref in excluded
            or not required <= tags
            or forbidden & tags
        ):
            continue
        weight = prefs.get(ref, (3, ""))[0]
        tag_weights = [prefs["tag:" + tag][0] for tag in tags if "tag:" + tag in prefs]
        if not weight or 0 in tag_weights:
            blocked += 1
            blocked_by_tag |= 0 in tag_weights
            continue
        score = len(preferred & tags)
        if score > best_score:
            best_score = score
            options.clear()
        if score == best_score:
            adjusted_weight = weight + sum(value - 3 for value in tag_weights)
            options.append((ref, max(1, min(6, adjusted_weight))))
    if options:
        return options, None
    return [], _empty_reason(action, 0 < blocked == len(pool), blocked_by_tag)
