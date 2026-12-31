"""Model calls shared by the agents: one call + checked corrections, French style, no long dash.

Used by agent006, agent007, agent010. Moved out of agent006 on 2026-11-23 (modularity: an agent never imports another agent)."""
from __future__ import annotations

import json
import re

from app.agent import RunContext
from app.agent import supervision as sv
from app.agent.common_untrusted import DATA_RULE


FRENCH_STYLE = (" Write natural French typography: never use the long dash (—, –) nor English punctuation habits; "
                "use commas, colons or parentheses instead.")
ENGLISH_STYLE = " Write natural professional English; never use the long dash (—, –)."


# FRENCH_LIGATURE_OE (real case 2026-12-01, letter for Epsyl: "au coeur des enjeux"): the program writes the œ itself
OE_WORDS = {"coeur": "cœur", "coeurs": "cœurs", "oeuvre": "œuvre", "oeuvres": "œuvres", "oeuvrer": "œuvrer",
            "soeur": "sœur", "voeu": "vœu", "voeux": "vœux", "noeud": "nœud", "noeuds": "nœuds", "oeil": "œil",
            "manoeuvre": "manœuvre", "manoeuvres": "manœuvres", "boeuf": "bœuf"}


def french_typo(value):
    """Model texts: œ where French writes it (cœur, œuvre, nœud...), case kept for a capital first letter."""
    if isinstance(value, str):
        def fix(m):
            w = m.group(0)
            rep = OE_WORDS.get(w.lower())
            if not rep:
                return w
            return rep[0].upper() + rep[1:] if w[0].isupper() else rep
        return re.sub(r"[A-Za-z]*oe[a-z]*", fix, value)
    if isinstance(value, list):
        return [french_typo(v) for v in value]
    if isinstance(value, dict):
        return {k: french_typo(v) for k, v in value.items()}
    return value


def no_em_dash(value):
    """NO_EM_DASH (user request 2026-11-21: no English-style long dashes): the program fixes model texts itself."""
    if isinstance(value, str):
        v = value.replace(" — ", ", ").replace(" – ", ", ").replace("—", ", ").replace("–", "-")
        return v.replace(", ,", ",").replace(" ,", ",")
    if isinstance(value, list):
        return [no_em_dash(v) for v in value]
    if isinstance(value, dict):
        return {k: no_em_dash(v) for k, v in value.items()}
    return value


def ask_with_corrections(client, system: str, payload: dict, check, *, purpose: str, ctx: RunContext,
                         max_corrections: int, repair=None, lang: str = "fr") -> tuple[dict | None, list[str], int]:
    """One call + at most `max_corrections` re-sends naming the defect and the expected correction. Returns
    (answer or None, last problems, number of corrections). REPAIR_BY_PROGRAM (rule: a defect the model does not
    correct is corrected by the program): `repair(answer)` is tried on the last answer; when the repaired answer passes
    `check`, it is returned with the problems it had, prefixed "repaired: "."""
    messages = [{"role": "system", "content": system + (FRENCH_STYLE if lang == "fr" else ENGLISH_STYLE) + DATA_RULE},
                {"role": "user", "content": json.dumps(payload, ensure_ascii=False)}]
    problems: list[str] = []
    for attempt in range(max_corrections + 1):
        try:
            ans = client.chat_json(messages, purpose=purpose, run_id=ctx.run_id, task_id=ctx.task_id)
        except sv.LLMError as exc:
            return None, [f"model unavailable: {exc.category}"], attempt
        ans = french_typo(no_em_dash(ans)) if lang == "fr" else no_em_dash(ans)
        problems = check(ans)
        if not problems:
            return ans, [], attempt
        messages += [{"role": "assistant", "content": json.dumps(ans, ensure_ascii=False)},
                     {"role": "user", "content": "Defects: " + "; ".join(problems) + ". Correct them: remove anything "
                      "absent from the candidate data and keep only the allowed values. Answer the full JSON again."}]
    if repair is not None and isinstance(ans, dict):
        try:
            fixed = repair(ans)
        except (KeyError, TypeError, AttributeError):     # INCOMPLETE_ANSWER (test case 2026-12-23: a missing key made
            fixed = None                                  # the whole application fail instead of using your wordings)
        if fixed is not None and not check(fixed):
            return fixed, ["repaired: " + p for p in problems], max_corrections
    return None, problems, max_corrections
