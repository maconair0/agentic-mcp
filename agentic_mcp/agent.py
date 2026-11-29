"""
Asked in words: the agentic MCP's own small model, and what it is trusted with.

A request such as "which lightpaths does the optical controller hold" has to become a
controller, a verb of the contract and its arguments. Most requests say all
three plainly and are read by rule, with no model at all. The model is asked
only for the rest, and then only to choose: from the controllers that are
onboarded and from the verbs of the contract, as JSON. Whatever it answers is
checked against those two lists before it is used, so a wrong answer is a
request not understood and never a call nobody asked for.

The model is small on purpose (models.py: `model`, by default qwen2.5:3b on
Ollama): it has to answer in about a second on a CPU, and
choosing one of twenty is a task a small model does well. It never decides a
write. A write asked for in words is answered with a dry run, and is sent only
when the request says confirm, names who approved it, and was read by rule: a
write the model chose is always a dry run, since a confirm given before seeing
that dry run cannot have approved the model's choice.
"""
from __future__ import annotations

import json
import re
import time
from typing import Any, Dict, List, Optional, Tuple

from .session import rows as find_rows
from .verbs import VERBS

OWN = ("controllers", "describe")

# The words a request uses for each verb, most telling first. A verb's words
# are the contract's ("words", tried in "words_rank" order); the agentic
# MCP's own actions (onboarding, describing, listing) are named here.
WORDS: List[Tuple[str, str]] = (
    [("onboard", r"\bonboard\b")]
    + [(verb, rule["words"]) for verb, rule in sorted(
        ((v, r) for v, r in VERBS.items() if r.get("words")), key=lambda vr: vr[1].get("words_rank", 999))]
    + [("describe", r"\b(manifest|contract|conformance|learn\w*|capabilit\w+|what can)\b"),
       ("controllers", r"\b(which|what|list|show)\b.*\bcontrollers\b")])


def model_info() -> Dict[str, Any]:
    from . import models
    return models.get("model").info()


def _plain(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def controllers_named(text: str, known: Dict[str, Dict[str, str]]) -> List[str]:
    """The onboarded controllers a request names, by key, label or kind."""
    flat = _plain(text)
    out = []
    for key, names in known.items():
        if any(n and _plain(n) in flat for n in (key, names.get("label", ""), names.get("family", ""))):
            out.append(key)
    return out


def arguments(text: str) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for name, value in re.findall(r"([\w\-]+)\s*=\s*(\"[^\"]*\"|'[^']*'|[^\s,]+)", text):
        value = value.strip("\"'")
        out[name] = int(value) if re.fullmatch(r"-?\d+", value) else value
    return out


def by_rule(text: str, known: Dict[str, Dict[str, str]]) -> Optional[Dict[str, Any]]:
    """What a request asks, when it says so plainly. None when it does not."""
    t = text.lower()
    hits = [verb for verb, pattern in WORDS if re.search(pattern, t)]
    if not hits:
        return None
    # A write word outranks the noun beside it ("delete the service" reads
    # services too); between two reads the request is not plain.
    writes = [v for v in hits if v == "onboard" or (VERBS.get(v) or {}).get("writes")]
    special = [v for v in hits if v in ("compute_path", "check_feasibility", "describe", "controllers")]
    reads = [v for v in hits if v not in writes and v not in special]
    if writes:
        action = writes[0]
    elif special:
        action = special[0]
    elif len(reads) == 1:
        action = reads[0]
    else:
        return None
    named = controllers_named(text, known)
    everywhere = bool(re.search(r"\b(all|every|each|any)\b.*\bcontrollers?\b|\bcontrollers\b|\beverywhere\b", t))
    if len(named) > 1:
        return None
    if not named and action != "controllers":
        # No controller named: "the edge switches", "the optical core". Which
        # controller that is takes knowing what each one runs, so it is not
        # plain, unless the request is about all of them.
        if not everywhere or (VERBS.get(action) or {}).get("writes"):
            return None
    return {"controller": named[0] if named else "all", "action": action, "arguments": arguments(text)}


# What each action is, in the words a request would use. For the model only.
# What each verb means, for the small model choosing one: the contract's "help".
HELP = {verb: rule["help"] for verb, rule in VERBS.items() if rule.get("help")}

# Requests in words and what they mean: the contract's examples per verb, and
# one for the agentic MCP's own "describe".
EXAMPLES = tuple((q, verb) for verb, rule in VERBS.items() for q in rule.get("examples") or ()) + (
    ("tell me about that controller", "describe"),)


def _say(prompt: str, timeout: float) -> Any:
    # Imported here, when a model is asked: everything else in this file reads by rule.
    from . import models
    return models.get("model").chat_json(prompt, timeout)


def by_model(text: str, known: Dict[str, Dict[str, str]], timeout: float = 60.0) -> Optional[Dict[str, Any]]:
    """What a request asks, chosen by the small model from closed lists.

    Two small questions and not one large one: which action, then which
    controller. A model of this size answers each well and both at once badly.
    """
    actions = list(VERBS) + list(OWN)
    listed = "\n".join(f"- {v}: {HELP.get(v) or (VERBS.get(v) or {}).get('why') or v}" for v in VERBS)
    shots = "\n".join(f'Request: {q}\n{{"action": "{a}"}}' for q, a in EXAMPLES)
    try:
        said = _say(f"Pick the ONE action a request about a network controller asks for.\nActions:\n{listed}\n"
                    f"- controllers: list which controllers there are\n"
                    f"- describe: everything known about one controller, what it can do\n\n"
                    f"{shots}\nRequest: {text}\n", timeout)
        action = str(said.get("action") or "").strip().lower().replace(" ", "_")
        if action not in actions:
            return None
        named = controllers_named(text, known)
        if len(named) == 1:
            controller = named[0]
        else:
            roster = "\n".join(f"- {k}: {n.get('label', k)}, {n.get('about') or n.get('domain') or 'a controller'}"
                               for k, n in known.items())
            said = _say(f"Pick the ONE controller a request is about, or all when it names none.\n"
                        f"Controllers:\n{roster}\n- all: every controller\n\nRequest: {text}\n"
                        f'Answer with JSON only: {{"controller": "<key>"}}', timeout)
            controller = str(said.get("controller") or "all").strip().lower()
            if controller not in known:
                match = controllers_named(controller, known)
                controller = match[0] if len(match) == 1 else "all"
    except Exception:  # noqa: BLE001 - no model is a normal state
        return None
    return {"controller": controller, "action": action, "arguments": arguments(text)}


def understand(text: str, known: Dict[str, Dict[str, str]]) -> Dict[str, Any]:
    started = time.time()
    got = by_rule(text, known)
    how = "rule"
    if got is None:
        got = by_model(text, known)
        from . import models
        how = f"model {models.get('model').name}"
    out = dict(got or {"controller": "", "action": "", "arguments": {}})
    out.update(by=how if got else "nobody", ms=round((time.time() - started) * 1000))
    return out


def _lines(items: List[Any], limit: int = 30) -> List[str]:
    out = []
    for item in items[:limit]:
        if isinstance(item, dict):
            head = [str(item[k]) for k in ("name", "id", "src", "dst", "status", "type", "state") if item.get(k) not in (None, "")]
            out.append("  " + ("  ".join(head) if head else json.dumps(item)[:160]))
        else:
            out.append(f"  {item}")
    if len(items) > limit:
        out.append(f"  ... and {len(items) - limit} more")
    return out


def ask(desk: Any, text: str, confirm: bool = False, approved_by: str = "") -> Dict[str, Any]:
    """Do what a request in words asks of the controllers held here."""
    known = {}
    said = {k["kind"]: k for k in desk.kinds()}
    for key in desk.keys():
        m = desk.manifest(key) or {}
        kind = said.get(m.get("family", ""), {})
        known[key] = {"label": m.get("label", key), "family": m.get("family", ""),
                      "domain": (m.get("domain") or {}).get("kind", ""),
                      "about": (f"{(m.get('domain') or {}).get('kind', '')} domain. "
                                + str(kind.get("about") or "")).strip()[:200]}
    got = understand(text, known)
    action, controller, args = got["action"], got["controller"], got["arguments"]
    read_by_rule = got.get("by") == "rule"
    out: Dict[str, Any] = {"understood": got, "ok": True}
    if not action:
        out.update(ok=False, answer="I could not tell what that asks of a controller. Name a controller and "
                                    "what you want of it, for example: list the devices on metro.")
        return out
    if action == "controllers" or (action == "describe" and controller == "all"):
        rows = []
        for key in known:
            d = desk.describe(key)
            rows.append(f"  {d['label']}  {d['base_url']}  {d['domain']}  {d['conformance']['verdict']}")
        out["answer"] = f"{len(rows)} controller(s) onboarded:\n" + "\n".join(rows)
        return out
    if action == "describe":
        out["answer"] = desk.summary(controller)
        return out
    if action == "onboard":
        out.update(ok=False, answer="Onboarding is asked for with a name and an address: POST /controllers "
                                    "{key, url}, or 'python -m agentic_mcp onboard <key> --url <address>'.")
        return out
    targets = list(known) if controller == "all" else [controller]
    writes = bool((VERBS.get(action) or {}).get("writes"))
    if writes and len(targets) != 1:
        out.update(ok=False, answer="A change names the one controller it is for.")
        return out
    def one(key):
        parts, data, flag = [], {}, [True]
        for key in [key]:
            label = known[key]["label"]
            entry = ((desk.manifest(key) or {}).get("verbs") or {}).get(action) or {}
            if not entry.get("operation"):
                parts.append(f"{label}: has nothing for {action.replace('_', ' ')}.")
                continue
            try:
                if writes:
                    dry = desk.dry_run(key, action, **args)
                    data[key] = dry
                    shown = [f"{label}, dry run of {action.replace('_', ' ')}:"] + [
                        f"  {r['method']} {r['url']}" + (f"  {json.dumps(r['body'])[:300]}" if r.get("body") is not None else "")
                        for r in dry.get("requests") or []]
                    problems = list(dry.get("problems") or []) + ([dry["error"]] if dry.get("error") else [])
                    if problems:
                        shown.append("  It cannot be sent: " + "; ".join(problems))
                    elif not dry.get("confirmed"):
                        shown.append("  Its mapping has not been confirmed, so it cannot be sent yet.")
                    elif confirm and approved_by.strip() and not read_by_rule:
                        shown.append(f"  Nothing was sent: the model chose {action.replace('_', ' ')} from the "
                                     f"words, and a change the model chose is only shown. If this is the change "
                                     f"meant, ask for it plainly (the action, the controller and name=value "
                                     f"arguments) with confirm.")
                    elif confirm and approved_by.strip():
                        sent = desk.write(key, action, approved_by=approved_by, **args)
                        data[key] = sent
                        shown.append(f"  Sent, approved by {approved_by}: " + (f"answered {sent.get('status')}"
                                     if sent.get("ok") else f"refused: {sent.get('error')}"))
                        flag[0] = bool(sent.get("ok"))
                    else:
                        shown.append("  Nothing was sent. Ask again with confirm and who approved it to send it.")
                    parts.append("\n".join(shown))
                    continue
                read = desk.read(key, action, **args)
                data[key] = read.get("rows", read.get("data"))
                if not read.get("ok"):
                    parts.append(f"{label}: {read.get('error')}")
                    continue
                items = read["rows"] if "rows" in read else find_rows(read.get("data"))
                if action == "health":
                    parts.append(f"{label}: answering.")
                elif "rows" in read and not items:
                    parts.append(f"{label}: none.")
                elif items:
                    parts.append(f"{label}: {len(items)} {action.split('_', 1)[-1]}\n" + "\n".join(_lines(items)))
                else:
                    parts.append(f"{label}: " + (json.dumps(read.get("data"))[:400] if read.get("data") else "nothing"))
            except Exception as exc:  # noqa: BLE001
                parts.append(f"{label}: {exc}")
        return parts, data, flag[0]

    # Each controller is asked on a thread of its own: one that is slow or
    # down is its own line in the answer and does not keep the others waiting.
    from .sessions import each
    parts, data = [], {}
    for key, got in each(targets, one, wait_s=25.0).items():
        if not got["ok"]:
            parts.append(f"{known[key]['label']}: {got['error']}")
            continue
        p, d, fine = got["value"]
        parts += p
        data.update(d)
        if not fine:
            out["ok"] = False
    out.update(answer="\n\n".join(parts), data=data)
    return out
