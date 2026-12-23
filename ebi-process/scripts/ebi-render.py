#!/usr/bin/env python3
"""ebi-render.py: render EBI rounds so every round is visible and steerable.

Subcommands:
  card        --data ROUND.json --format widget|markdown [--compact]
  form        --data ROUND.json [--format widget|askuser|markdown]
  scoreboard  --data RUN.json --format widget|markdown [--chart]
  should-ask  --data ROUND.json [--steering autopilot|checkpoints|co-pilot]
  examples    --fixtures DIR --out DIR

Widget output is a static HTML fragment for a show_widget style tool: no
DOCTYPE, html, head, or body. The card carries sendPrompt buttons, the form is
a pure Elicitation form (no script, no onclick). Nothing is loaded from the
network unless you pass --chart to scoreboard, which adds a Chart.js line chart
loaded from cdnjs.

Steering styles, ratings and round limits are defined in references/rounds.md;
the JSON contract is in references/round-display.md (both in this skill folder).
Python stdlib only. Reads the data file, writes to stdout, keeps no state. Only
the examples subcommand writes files, into the --out folder you name.

Exit codes: 0 ok, 2 invalid input, 3 output over its size budget.
"""
import argparse
import html
import json
import os
import re
import sys

CARD_BUDGET = 12 * 1024
FORM_BUDGET = 12 * 1024
SCOREBOARD_BUDGET = 24 * 1024

EXIT_INVALID = 2
EXIT_BUDGET = 3

LADDER = ["Surface", "Structure", "Craft", "Resonance", "Innovation",
          "Synthesis", "Provocation", "Transformation"]
FORK_RUNGS = {"Provocation", "Transformation"}
STATUSES = ["proposed", "picked", "applied", "cut", "wildcard"]
# Ratings, defined in references/rounds.md. Listed best first: the rank is
# impact, then evidence. Effort is shown and never changes the rank.
IMPACTS = ["high", "medium", "low"]
EVIDENCE = ["checked", "argued", "hunch"]
EFFORTS = ["quick", "moderate", "large"]
RESULTS = ["pass", "fail", "partial", "not_run"]
STEERING = ["autopilot", "checkpoints", "co-pilot"]
OPTION_KINDS = ["deeper", "wider", "wildcard", "polish", "stop"]

CHART_JS = "https://cdnjs.cloudflare.com/ajax/libs/Chart.js/4.4.1/chart.umd.js"

# Canonical File anthropicon for the Elicitation header. Fixed chrome, emitted
# byte-for-byte as the visualize read_me guide requires. Do not edit.
ELICIT_HEADER_SVG = '<svg viewBox="0 0 20 20" fill="currentColor"><path d="M11.586 2a1.5 1.5 0 0 1 1.06.44l2.914 2.914a1.5 1.5 0 0 1 .44 1.06V16.5a1.5 1.5 0 0 1-1.5 1.5h-9a1.5 1.5 0 0 1-1.492-1.347L4 16.5v-13A1.5 1.5 0 0 1 5.5 2zM5.5 3a.5.5 0 0 0-.5.5v13a.5.5 0 0 0 .5.5h9a.5.5 0 0 0 .5-.5V7h-2.5A1.5 1.5 0 0 1 11 5.5V3zm7.04 10.304a.5.5 0 0 1 .92.392c-.295.69-.871 1.304-1.66 1.304-.487 0-.892-.234-1.2-.574-.309.34-.713.574-1.2.574-.486 0-.892-.233-1.2-.574-.31.34-.714.574-1.2.574a.5.5 0 0 1 0-1c.212 0 .52-.18.74-.696l.034-.067a.5.5 0 0 1 .886.067c.221.516.528.696.74.696.213 0 .52-.18.74-.696l.035-.067a.5.5 0 0 1 .885.067c.22.516.527.696.74.696s.519-.18.74-.696m0-4a.5.5 0 0 1 .92.392c-.295.69-.871 1.304-1.66 1.304-.487 0-.892-.234-1.2-.574-.309.34-.713.574-1.2.574-.486 0-.892-.233-1.2-.574-.31.34-.714.574-1.2.574a.5.5 0 0 1 0-1c.212 0 .52-.18.74-.696l.034-.067a.5.5 0 0 1 .886.067c.221.516.528.696.74.696.213 0 .52-.18.74-.696l.035-.067a.5.5 0 0 1 .885.067c.22.516.527.696.74.696s.519-.18.74-.696M12 5.5a.5.5 0 0 0 .5.5h2.293L12 3.207z"/></svg>'


class InvalidInput(Exception):
    pass


# ---------------------------------------------------------------------------
# Text hygiene
# ---------------------------------------------------------------------------

_EM = re.compile("\\s*[\u2014\u2015]\\s*")
_EN = re.compile("[\u2012\u2013]")


def clean(value):
    """House style: no em or en dash reaches the output."""
    s = "" if value is None else str(value)
    s = _EM.sub(", ", s)
    return _EN.sub("-", s)


def esc(value):
    return html.escape(clean(value), quote=True)


def js_arg(value):
    """A JS string literal, safe inside a double-quoted HTML attribute."""
    return html.escape(json.dumps(clean(value)), quote=True)


_MD_SPECIAL = re.compile(r"([\\`|<>\[\]])")


def md(value):
    s = clean(value).replace("\r", " ").replace("\n", " ")
    return _MD_SPECIAL.sub(r"\\\1", s)


def join_ids(ids):
    ids = [clean(i) for i in ids]
    if len(ids) <= 1:
        return "".join(ids)
    return ", ".join(ids[:-1]) + " and " + ids[-1]


def fmt_num(n):
    n = float(n)
    return str(int(round(n))) if abs(n - round(n)) < 1e-9 else f"{n:.1f}"


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------

def _req(d, key, where):
    if not isinstance(d, dict) or key not in d:
        raise InvalidInput(f"{where}: missing required field '{key}'")
    return d[key]


def _str(d, key, where, allow_empty=False, optional=False):
    if optional and (not isinstance(d, dict) or d.get(key) is None):
        return None
    v = _req(d, key, where)
    if not isinstance(v, str) or (not allow_empty and not v.strip()):
        raise InvalidInput(f"{where}.{key}: expected a non-empty string")
    return v


def _int(d, key, where, lo=None, hi=None):
    v = _req(d, key, where)
    if isinstance(v, bool) or not isinstance(v, int):
        raise InvalidInput(f"{where}.{key}: expected an integer")
    if (lo is not None and v < lo) or (hi is not None and v > hi):
        raise InvalidInput(f"{where}.{key}: {v} outside {lo} to {hi}")
    return v


def _num(d, key, where, lo=0, hi=100):
    v = _req(d, key, where)
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise InvalidInput(f"{where}.{key}: expected a number")
    if v < lo or v > hi:
        raise InvalidInput(f"{where}.{key}: {v} outside {lo} to {hi}")
    return v


def _enum(d, key, where, allowed, optional=False):
    if optional and (not isinstance(d, dict) or d.get(key) is None):
        return None
    v = _req(d, key, where)
    if v not in allowed:
        raise InvalidInput(f"{where}.{key}: '{v}' not one of {', '.join(allowed)}")
    return v


def _list(d, key, where):
    v = _req(d, key, where)
    if not isinstance(v, list):
        raise InvalidInput(f"{where}.{key}: expected a list")
    return v


def _id(d, where):
    v = _req(d, "id", where)
    if isinstance(v, bool) or not isinstance(v, (str, int)) or not str(v).strip():
        raise InvalidInput(f"{where}.id: expected a non-empty string or integer")
    if len(str(v)) > 12:
        raise InvalidInput(f"{where}.id: keep ids short (12 characters or fewer)")
    return str(v)


def validate_round(r, where="round"):
    if not isinstance(r, dict):
        raise InvalidInput(f"{where}: expected a JSON object")
    _str(r, "run_id", where)
    n = _int(r, "round", where, lo=1)
    if r.get("rounds_planned") is not None:
        _int(r, "rounds_planned", where, lo=n)
    _str(r, "theme", where)
    rung = r.get("depth_rung")
    if rung is not None and rung not in LADDER:
        raise InvalidInput(f"{where}.depth_rung: '{rung}' not one of {', '.join(LADDER)} (or null)")
    if r.get("lens") is not None and not isinstance(r["lens"], str):
        raise InvalidInput(f"{where}.lens: expected a string or null")
    _enum(r, "steering", where, STEERING, optional=True)
    if r.get("irreversible") is not None and not isinstance(r["irreversible"], bool):
        raise InvalidInput(f"{where}.irreversible: expected true or false")
    if r.get("fork") is not None:
        _str(r, "fork", where)
    for i, w in enumerate(_list(r, "working", where)):
        if not isinstance(w, str) or not w.strip():
            raise InvalidInput(f"{where}.working[{i}]: expected a non-empty string")

    cands = _list(r, "candidates", where)
    seen = set()
    for i, c in enumerate(cands):
        cw = f"{where}.candidates[{i}]"
        if not isinstance(c, dict):
            raise InvalidInput(f"{cw}: expected an object")
        cid = _id(c, cw)
        if cid in seen:
            raise InvalidInput(f"{cw}.id: duplicate id '{cid}'")
        seen.add(cid)
        c["id"] = cid
        _str(c, "title", cw)
        _str(c, "why", cw)
        _enum(c, "impact", cw, IMPACTS)
        _enum(c, "evidence", cw, EVIDENCE)
        _enum(c, "effort", cw, EFFORTS)
        status = _enum(c, "status", cw, STATUSES)
        if is_big_hunch(c) and status in ("proposed", "picked", "wildcard"):
            _str(c, "test", cw)
        if status == "cut":
            _str(c, "cut_reason", cw)
        elif c.get("cut_reason"):
            raise InvalidInput(f"{cw}.cut_reason: only a cut candidate carries a cut_reason")
    for i, c in enumerate(cands):
        cw = f"{where}.candidates[{i}]"
        conf = c.get("conflicts_with")
        if conf is not None:
            if not isinstance(conf, list):
                raise InvalidInput(f"{cw}.conflicts_with: expected a list of ids")
            c["conflicts_with"] = [str(x) for x in conf]
            for x in c["conflicts_with"]:
                if x not in seen:
                    raise InvalidInput(f"{cw}.conflicts_with: unknown id '{x}'")

    sbr = r.get("scores_by_round") or []
    if not isinstance(sbr, list):
        raise InvalidInput(f"{where}.scores_by_round: expected a list")
    last = 0
    for i, s in enumerate(sbr):
        sw = f"{where}.scores_by_round[{i}]"
        sr = _int(s, "round", sw, lo=1, hi=n)
        if sr <= last:
            raise InvalidInput(f"{sw}.round: rounds must be unique and ascending")
        last = sr
        _num(s, "baseline", sw)
        _num(s, "best", sw)
    if sbr:
        _str(r, "score_rubric", where)

    ver = _req(r, "verification", where)
    vw = f"{where}.verification"
    _str(ver, "check", vw)
    _enum(ver, "result", vw, RESULTS)
    if ver.get("detail") is not None and not isinstance(ver["detail"], str):
        raise InvalidInput(f"{vw}.detail: expected a string")
    _str(r, "decision", where)

    seen_opt = set()
    for i, o in enumerate(_list(r, "next_options", where)):
        ow = f"{where}.next_options[{i}]"
        if not isinstance(o, dict):
            raise InvalidInput(f"{ow}: expected an object")
        oid = _id(o, ow)
        if oid in seen_opt:
            raise InvalidInput(f"{ow}.id: duplicate id '{oid}'")
        seen_opt.add(oid)
        o["id"] = oid
        _str(o, "title", ow)
        _str(o, "why", ow)
        _enum(o, "kind", ow, OPTION_KINDS, optional=True)
        orung = o.get("depth_rung")
        if orung is not None and orung not in LADDER:
            raise InvalidInput(f"{ow}.depth_rung: '{orung}' not one of {', '.join(LADDER)}")
    return r


def validate_run(run):
    if not isinstance(run, dict):
        raise InvalidInput("run: expected a JSON object")
    rid = _str(run, "run_id", "run")
    _str(run, "artifact", "run")
    _str(run, "mode", "run")
    rounds = _list(run, "rounds", "run")
    if not rounds:
        raise InvalidInput("run.rounds: expected at least 1 round")
    for i, r in enumerate(rounds):
        validate_round(r, f"run.rounds[{i}]")
        if r["run_id"] != rid:
            raise InvalidInput(f"run.rounds[{i}].run_id: '{r['run_id']}' differs from run.run_id '{rid}'")
        if r["round"] != i + 1:
            raise InvalidInput(f"run.rounds[{i}].round: expected {i + 1}, rounds run 1 to N in order")
    out = run.get("outcome")
    if out is not None:
        _str(out, "summary", "run.outcome")
        _str(out, "stop_reason", "run.outcome", optional=True)
    if run.get("scores_by_round") is not None:
        probe = {"round": len(rounds), "scores_by_round": run["scores_by_round"]}
        last = 0
        for i, s in enumerate(run["scores_by_round"]):
            sw = f"run.scores_by_round[{i}]"
            sr = _int(s, "round", sw, lo=1, hi=probe["round"])
            if sr <= last:
                raise InvalidInput(f"{sw}.round: rounds must be unique and ascending")
            last = sr
            _num(s, "baseline", sw)
            _num(s, "best", sw)
        if run["scores_by_round"]:
            _str(run, "score_rubric", "run")
    return run


def load_json(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except FileNotFoundError:
        raise InvalidInput(f"{path}: file not found")
    except json.JSONDecodeError as e:
        raise InvalidInput(f"{path}: invalid JSON ({e.msg} at line {e.lineno})")


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

def rank_key(c):
    return (IMPACTS.index(c["impact"]), EVIDENCE.index(c["evidence"]))


def is_big_hunch(c):
    return c.get("impact") == "high" and c.get("evidence") == "hunch"


def open_candidates(r):
    """Candidates still in play, ranked by impact, then evidence."""
    return sorted((c for c in r["candidates"] if c["status"] != "cut"), key=rank_key)


def counts(r):
    """1 count, used everywhere: every idea is listed, as kept or cut."""
    cut = sum(1 for c in r["candidates"] if c["status"] == "cut")
    return {"ideas": len(r["candidates"]), "cut": cut, "kept": len(r["candidates"]) - cut}


def recommended_ids(r):
    """What the Apply button offers: ideas marked picked, and never a hunch."""
    return [c["id"] for c in open_candidates(r) if c["status"] == "picked" and c["evidence"] != "hunch"]


def apply_choices(r):
    """What a form offers to apply: nothing already done, and no untested big hunch."""
    return [c for c in open_candidates(r) if c["status"] != "applied" and not is_big_hunch(c)]


def call_line(r):
    """The marked fork or irreversible step, or None."""
    if r.get("fork"):
        return clean(r["fork"])
    return "This round includes a step that can't be undone." if r.get("irreversible") else None


def is_last_planned(r):
    return bool(r.get("rounds_planned")) and r["round"] >= r["rounds_planned"]


def next_options(r):
    """Empty after the last planned round: there is no next round to pick."""
    return [] if is_last_planned(r) else r["next_options"]


def tests_offered(r):
    """High-impact hunches, each offered as a cheap test."""
    return [c for c in open_candidates(r) if is_big_hunch(c) and c["status"] != "applied"]


def rating(c):
    return f'impact {c["impact"]}, evidence {c["evidence"]}, effort {c["effort"]}'


def apply_prompt(ids):
    return f"Apply {join_ids(ids)}"


def option_prompt(r, o):
    return f"{clean(o['title'])}: round {r['round'] + 1}"


STOP_PROMPT = "Stop here and show the EBI scoreboard"


def round_label(r):
    total = r.get("rounds_planned")
    return f"Round {r['round']} of {total}" if total else f"Round {r['round']}"


def round_scores(r):
    if "scores_by_round" in r:
        _list(r, "scores_by_round", "round")
    for s in r.get("scores_by_round") or []:
        if s["round"] == r["round"]:
            return s
    return None


def check_budget(out, budget, what):
    size = len(out.encode("utf-8"))
    if size > budget:
        raise BudgetError(f"{what} is {size} bytes, over its {budget} byte budget. "
                          "Shorten the why text or use --compact "
                          "(card) or --format markdown.")
    return out


class BudgetError(Exception):
    pass


# ---------------------------------------------------------------------------
# Card
# ---------------------------------------------------------------------------

CARD_STYLE = (
    "<style>"
    ".ebi-row{display:grid;grid-template-columns:32px minmax(0,1fr) 128px;gap:12px;padding:12px 0;border-top:0.5px solid var(--border)}"
    ".ebi-id{width:26px;height:26px;border-radius:50%;background:var(--surface-1);display:flex;align-items:center;justify-content:center;font-size:12px;font-weight:500}"
    ".ebi-t{font-size:14px;font-weight:500;margin:0}"
    ".ebi-w{font-size:13px;color:var(--text-secondary);margin:2px 0 0;line-height:1.5}"
    ".ebi-m{font-size:12px;color:var(--text-secondary)}"
    ".ebi-b{display:inline-block;font-size:12px;padding:2px 8px;border-radius:var(--radius);margin:0 4px 4px 0}"
    ".ebi-k{background:var(--surface-1);border-radius:var(--radius);padding:10px 12px}"
    ".ebi-k span{display:block;font-size:12px;color:var(--text-secondary)}"
    ".ebi-k b{font-size:20px;font-weight:500}"
    "</style>"
)

STATUS_STYLE = {
    "picked": ("Picked", "background:var(--bg-accent);color:var(--text-accent)"),
    "applied": ("Applied", "background:var(--bg-success);color:var(--text-success)"),
    "wildcard": ("Wildcard", "background:var(--bg-pro);color:var(--text-pro)"),
    "proposed": ("Proposed", "background:var(--surface-1);color:var(--text-secondary)"),
    "cut": ("Cut", "background:var(--surface-1);color:var(--text-muted)"),
}

RESULT_STYLE = {
    "pass": ("ti-circle-check", "var(--text-success)", "Passed"),
    "fail": ("ti-circle-x", "var(--text-danger)", "Failed"),
    "partial": ("ti-alert-triangle", "var(--text-warning)", "Partly passed"),
    "not_run": ("ti-circle-dashed", "var(--text-muted)", "Not run yet"),
}


RANK_NOTE = "Ranked by impact, then evidence. Effort is shown and does not change the order."


def _badge(label, style):
    return f'<span class="ebi-b" style="{style}">{esc(label)}</span>'


def _candidate_row(c):
    label, style = STATUS_STYLE[c["status"]]
    muted = c["status"] == "cut"
    why = f'Cut: {c["cut_reason"]}' if muted else c["why"]
    test = f'<p class="ebi-w">Test first: {esc(c["test"])}</p>' if c.get("test") and not muted else ""
    tstyle = ' style="color:var(--text-muted)"' if muted else ""
    return (
        f'<div class="ebi-row"><div class="ebi-id" aria-hidden="true">{esc(c["id"])}</div>'
        f'<div><p class="ebi-t"{tstyle}><span class="sr-only">Idea {esc(c["id"])}: </span>{esc(c["title"])}</p>'
        f'<p class="ebi-w">{esc(why)}</p>{test}</div>'
        f'<div>{_badge(label, style)}<div class="ebi-m">Impact {c["impact"]}</div>'
        f'<div class="ebi-m">Evidence {c["evidence"]}</div>'
        f'<div class="ebi-m">Effort {c["effort"]}</div></div></div>'
    )


def _button(label, prompt):
    return (f'<button type="button" onclick="sendPrompt({js_arg(prompt)})">'
            f'{esc(label)} ↗</button>')


def card_buttons(r):
    buttons = []
    rec = recommended_ids(r)
    if rec:
        buttons.append(_button(apply_prompt(rec), apply_prompt(rec)))
    for c in tests_offered(r):
        buttons.append(_button(f"Test {c['id']} first", f"Test {c['id']} first"))
    for o in next_options(r):
        buttons.append(_button(option_prompt(r, o), option_prompt(r, o)))
    buttons.append(_button("Stop here", STOP_PROMPT))
    return buttons


def render_card_widget(r, compact=False):
    live = open_candidates(r)
    cut_rows = [c for c in r["candidates"] if c["status"] == "cut"]
    f = counts(r)
    rung = r.get("depth_rung")
    s = round_scores(r)
    rows = live[:3] if compact else live
    summary = (f"EBI {round_label(r).lower()}, theme {clean(r['theme'])}: "
               f"{f['ideas']} ideas, {f['cut']} cut, {f['kept']} kept, "
               f"verification {RESULT_STYLE[r['verification']['result']][2].lower()}.")
    parts = [CARD_STYLE, f'<h2 class="sr-only">{esc(summary)}</h2>',
             '<div style="background:var(--surface-2);border:0.5px solid var(--border);border-radius:12px;padding:1rem 1.25rem">']
    meta = [_badge(round_label(r), "background:var(--surface-1);color:var(--text-secondary)")]
    if rung:
        meta.append(_badge(f"Depth: {rung}", "background:var(--bg-pro);color:var(--text-pro)"))
    if r.get("lens"):
        meta.append(_badge(f"Lens: {r['lens']}", "background:var(--surface-1);color:var(--text-secondary)"))
    parts.append(f'<div>{"".join(meta)}</div>')
    parts.append(f'<p style="font-size:16px;font-weight:500;margin:6px 0 12px">{esc(r["theme"])}</p>')
    if call_line(r):
        parts.append(f'<p style="font-size:14px;font-weight:500;margin:0 0 12px">Your call: {esc(call_line(r))}</p>')

    kpis = [("Ideas", f["ideas"]), ("Cut", f["cut"]), ("Kept", f["kept"])]
    if s:
        kpis.append(("Score", f'{fmt_num(s["baseline"])} → {fmt_num(s["best"])}'))
    parts.append('<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(110px,1fr));gap:8px;margin-bottom:12px">')
    parts.extend(f'<div class="ebi-k"><span>{esc(k)}</span><b>{esc(v)}</b></div>' for k, v in kpis)
    parts.append('</div>')

    if r["working"] and not compact:
        items = "".join(
            f'<li style="margin:2px 0"><i class="ti ti-check" style="font-size:16px;color:var(--text-success);vertical-align:-2px;margin-right:6px" aria-hidden="true"></i>{esc(w)}</li>'
            for w in r["working"])
        parts.append(f'<div class="ebi-m" style="margin-bottom:4px">Working, keep it</div>'
                     f'<ul style="list-style:none;padding:0;margin:0 0 12px;font-size:13px">{items}</ul>')

    parts.extend(_candidate_row(c) for c in rows)
    if compact:
        hidden = len(live) - len(rows)
        bits = ([f"{hidden} more kept"] if hidden > 0 else []) + ([f'{f["cut"]} cut'] if f["cut"] else [])
        if bits:
            parts.append(f'<p class="ebi-m" style="margin:4px 0 0">{" and ".join(bits)}, '
                         'full list in the markdown card</p>')
    else:
        parts.extend(_candidate_row(c) for c in cut_rows)

    parts.append(f'<p class="ebi-m" style="margin:4px 0 0">{esc(RANK_NOTE)}</p>')
    v = r["verification"]
    icon, color, word = RESULT_STYLE[v["result"]]
    detail = f': {v["detail"]}' if v.get("detail") else ""
    parts.append(
        f'<div style="border-top:0.5px solid var(--border);padding-top:12px;margin-top:4px;font-size:13px">'
        f'<i class="ti {icon}" style="font-size:16px;color:{color};vertical-align:-2px;margin-right:6px" aria-hidden="true"></i>'
        f'{esc(word)}, {esc(v["check"])}{esc(detail)}</div>')
    parts.append(f'<p style="font-size:13px;margin:8px 0 12px"><span style="color:var(--text-secondary)">Decision:</span> {esc(r["decision"])}</p>')
    parts.append(f'<div style="display:flex;flex-wrap:wrap;gap:8px">{"".join(card_buttons(r))}</div>')
    parts.append('</div>')
    return "".join(parts)


def render_card_markdown(r, compact=False):
    f = counts(r)
    rung = r.get("depth_rung")
    s = round_scores(r)
    head = [f"**EBI {md(round_label(r).lower())}: {md(r['theme'])}**"]
    meta = []
    if rung:
        meta.append(f"depth {md(rung)}")
    if r.get("lens"):
        meta.append(f"lens {md(r['lens'])}")
    meta.append(f"{f['ideas']} ideas, {f['cut']} cut, {f['kept']} kept")
    if s:
        meta.append(f"score {fmt_num(s['baseline'])} → {fmt_num(s['best'])} ({md(r.get('score_rubric', ''))})")
    head.append(" | ".join(meta))
    lines = ["  \n".join(head), ""]
    if call_line(r):
        lines += [f"**Your call:** {md(call_line(r))}", ""]
    if r["working"]:
        lines.append("Working, keep it: " + "; ".join(md(w) for w in r["working"]))
        lines.append("")
    lines.append("| # | Idea | Why | Impact | Evidence | Effort | Status |")
    lines.append("|---|---|---|---|---|---|---|")
    ordered = open_candidates(r)[:3] if compact else open_candidates(r) + [c for c in r["candidates"] if c["status"] == "cut"]
    for c in ordered:
        why = f"Cut: {c['cut_reason']}" if c["status"] == "cut" else c["why"]
        lines.append(f"| {md(c['id'])} | {md(c['title'])} | {md(why)} | {c['impact']} | "
                     f"{c['evidence']} | {c['effort']} | {STATUS_STYLE[c['status']][0]} |")
    offered = tests_offered(r)
    if offered:
        lines.append("")
        lines.extend(f"Test {md(c['id'])} first: {md(c['test'])}" for c in offered if c.get("test"))
    lines.append("")
    lines.append(RANK_NOTE)
    v = r["verification"]
    detail = f": {md(v['detail'])}" if v.get("detail") else ""
    lines.append("")
    lines.append(f"Verification: {RESULT_STYLE[v['result']][2]}, {md(v['check'])}{detail}")
    lines.append(f"Decision: {md(r['decision'])}")
    if not compact:
        lines.append("")
        lines.append(markdown_reply_prompt(r))
    return "\n".join(lines) + "\n"


def markdown_reply_prompt(r):
    opts = []
    rec = recommended_ids(r)
    if rec:
        opts.append(f"`{apply_prompt(rec).lower()}` (or any ids)")
    elif apply_choices(r):
        opts.append("`apply` with the numbers you want")
    for c in tests_offered(r):
        opts.append(f"`test {md(c['id'])} first`")
    for o in next_options(r):
        opts.append(f"`next {md(o['id'])}` for {md(o['title'])}")
    opts.append("`stop`")
    return "Reply with: " + ", ".join(opts) + "."


# ---------------------------------------------------------------------------
# Form (Elicitation)
# ---------------------------------------------------------------------------

CARD_PILL = ("border-radius:12px; padding:14px 16px; display:flex; gap:12px; align-items:flex-start; "
             "text-align:left; min-width:180px; box-shadow:0 1px 2px rgba(0,0,0,0.04)")
TILE_PILL = ("width:130px; border-radius:12px; padding:14px 10px; display:flex; flex-direction:column; "
             "align-items:center; gap:8px; box-shadow:0 1px 2px rgba(0,0,0,0.04)")

TILE_SVG = {
    "deeper": '<rect x="6" y="4" width="36" height="6"/><rect x="11" y="15" width="26" height="6"/><rect x="17" y="26" width="14" height="6"/>',
    "wider": '<path d="M4 18h40M10 12l-6 6 6 6M38 12l6 6-6 6"/>',
    "wildcard": '<rect x="12" y="4" width="24" height="28" rx="3"/><circle cx="19" cy="12" r="1.5"/><circle cx="29" cy="24" r="1.5"/><circle cx="24" cy="18" r="1.5"/>',
    "polish": '<path d="M6 8h36M6 16h30M6 24h36M6 32h22"/>',
    "stop": '<rect x="10" y="4" width="28" height="28" rx="3"/><path d="M18 18l4 4 8-9"/>',
    "default": '<circle cx="24" cy="18" r="12"/><path d="M20 18h9M26 14l4 4-4 4"/>',
}

STEER_CARDS = [
    ("autopilot", "ti-player-play", "Autopilot", "Show every round and keep going"),
    ("checkpoints", "ti-flag", "Checkpoints", "Ask only at forks"),
    ("co-pilot", "ti-users", "Co-pilot", "Ask me every round"),
]


def status_tag(c):
    if c["evidence"] == "hunch":
        return ", test first"
    return {"picked": ", recommended", "wildcard": ", wildcard"}.get(c["status"], "")


def _tile(value, title, why, kind):
    svg = TILE_SVG.get(kind or "default", TILE_SVG["default"])
    return (f'<button type="button" class="elicit-pill" data-value="{esc(value)}" style="{TILE_PILL}">'
            f'<svg width="48" height="36" viewBox="0 0 48 36" fill="none" stroke="currentColor" stroke-width="1.5" aria-hidden="true">{svg}</svg>'
            f'<span style="font-size:13px; font-weight:500">{esc(title)}</span>'
            f'<span style="font-size:11px; color:var(--text-muted); text-align:center">{esc(why)}</span></button>')


def render_form_widget(r):
    live = apply_choices(r)
    nxt = r["round"] + 1
    groups = []
    if call_line(r):
        pills = "".join(
            f'<button type="button" class="elicit-pill" data-value="{value}">{label}</button>'
            for value, label in (("go", "Go ahead"), ("no", "No"), ("stop", "Stop here")))
        groups.append(
            f'<div class="elicit-group"><label class="elicit-question">{esc(call_line(r))}</label>'
            f'<div class="elicit-pills" data-name="your_call" data-multi="false">{pills}</div></div>')
    if live:
        cards = []
        for c in live:
            icon = "ti-sparkles" if c["status"] == "wildcard" else (
                "ti-star" if c["status"] == "picked" else "ti-bulb")
            sub = rating(c).capitalize() + status_tag(c)
            cards.append(
                f'<button type="button" class="elicit-pill" data-value="{esc(c["id"])}" style="{CARD_PILL}">'
                f'<i class="ti {icon}" style="font-size:20px" aria-hidden="true"></i><span>'
                f'<span style="font-size:13px; font-weight:500">{esc(c["id"])}. {esc(c["title"])}</span><br>'
                f'<span style="font-size:11px; color:var(--text-muted)">{esc(sub)}</span></span></button>')
        groups.append(
            '<div class="elicit-group"><label class="elicit-question">Which of these should I apply?</label>'
            f'<div class="elicit-pills" data-name="apply" data-multi="true">{"".join(cards)}</div></div>')

    if not is_last_planned(r):
        tiles = [_tile(o["id"], o["title"], o["why"], o.get("kind")) for o in next_options(r)]
        tiles.append(_tile("stop", "Stop here", "Show the scoreboard", "stop"))
        tiles.append('<button type="button" class="elicit-pill" data-value="Other" data-other>Other</button>')
        groups.append(
            f'<div class="elicit-group"><label class="elicit-question">Where should round {nxt} go?</label>'
            f'<div class="elicit-pills" data-name="next_round" data-multi="false">{"".join(tiles)}</div>'
            '<input type="text" class="elicit-other" data-for="next_round" placeholder="Push harder on the pricing section" hidden></div>')

    steer = "".join(
        f'<button type="button" class="elicit-pill" data-value="{v}" style="{CARD_PILL}">'
        f'<i class="ti {icon}" style="font-size:20px" aria-hidden="true"></i><span>'
        f'<span style="font-size:13px; font-weight:500">{t}</span><br>'
        f'<span style="font-size:11px; color:var(--text-muted)">{sub}</span></span></button>'
        for v, icon, t, sub in STEER_CARDS)
    groups.append(
        '<div class="elicit-group"><label class="elicit-question">How often should I check in with you?</label>'
        f'<div class="elicit-pills" data-name="steering" data-multi="false">{steer}</div></div>')
    ask = "Anything I should know?" if is_last_planned(r) else "Anything I should know before the next round?"
    groups.append(
        f'<div class="elicit-group"><label class="elicit-question">{ask}</label>'
        '<textarea class="elicit-textarea" data-name="notes" placeholder="Keep the hero photo, it tested well"></textarea></div>')

    return (f'<form class="elicit"><div class="elicit-header">{ELICIT_HEADER_SVG}'
            f'<span>Round {r["round"]} details</span></div>'
            f'<div class="elicit-body">{"".join(groups)}</div>'
            '<div class="elicit-footer"><button type="button" class="elicit-skip">Skip</button>'
            '<button type="button" class="elicit-submit">Continue</button></div></form>')


def _short(s, n):
    s = clean(s)
    return s if len(s) <= n else s[: n - 3].rstrip() + "..."


def render_form_askuser(r):
    """JSON for the AskUserQuestion tool: 1 to 3 questions, 2 to 4 options each."""
    questions = []
    if call_line(r):
        questions.append({
            "question": _short(call_line(r), 200),
            "header": "Your call",
            "multiSelect": False,
            "options": [{"label": "Go ahead", "description": "Do that step"},
                        {"label": "No", "description": "Leave that step undone"},
                        {"label": "Stop here", "description": "End the run and show the scoreboard"}],
        })
    live = apply_choices(r)[:4]
    if live:
        questions.append({
            "question": "Which of these should I apply?",
            "header": "Apply",
            "multiSelect": len(live) > 1,
            "options": [{
                "label": _short(f'{c["id"]}. {c["title"]}', 60),
                "description": _short(f'{c["why"]} ({rating(c)}{status_tag(c)})', 200),
            } for c in live],
        })
        # The question tool needs at least 2 options.
        if len(live) == 1:
            questions[-1]["options"].append({"label": "Apply nothing", "description": "Leave the work as it is"})
    if not is_last_planned(r):
        opts = [{"label": _short(o["title"], 60), "description": _short(o["why"], 200)}
                for o in next_options(r)[:3]]
        if not opts:
            opts = [{"label": "1 more round", "description": "Get a fresh review and look again"}]
        opts.append({"label": "Stop here", "description": "End the run and show the scoreboard"})
        questions.append({
            "question": f"Where should round {r['round'] + 1} go?",
            "header": "Next round",
            "multiSelect": False,
            "options": opts,
        })
    if r["round"] == 1:
        questions.append({
            "question": "How often should I check in with you?",
            "header": "Steering",
            "multiSelect": False,
            "options": [{"label": t, "description": sub} for _, _, t, sub in STEER_CARDS],
        })
    if not questions:
        questions.append({
            "question": "Anything before I finish?",
            "header": "Your call",
            "multiSelect": False,
            "options": [{"label": "Go ahead", "description": "Carry on as shown"},
                        {"label": "Stop here", "description": "End the run and show the scoreboard"}],
        })
    return json.dumps({"questions": questions}, indent=2, ensure_ascii=False) + "\n"


def render_form_markdown(r):
    lines = [f"**Round {r['round']} details**", ""]
    if call_line(r):
        lines += [f"**Your call:** {md(call_line(r))}", "Reply `go`, `no` or `stop`.", ""]
    live = apply_choices(r)
    if live:
        rec = recommended_ids(r)[:2]
        how = ("any ids, for example `apply " + ", ".join(md(i) for i in rec) + "`") if rec else "reply with the ids"
        lines.append(f"Which of these should I apply? ({how})")
        for c in live:
            lines.append(f"{md(c['id'])}. {md(c['title'])} ({rating(c)}{status_tag(c)})")
        lines.append("")
    tests = tests_offered(r)
    if tests:
        lines.extend(f"Test first: {md(c['id'])}. {md(c['title'])} (`test {md(c['id'])} first`)" for c in tests)
        lines.append("")
    if not is_last_planned(r):
        lines.append(f"Where should round {r['round'] + 1} go?")
    for o in next_options(r):
        lines.append(f"- `next {md(o['id'])}`: {md(o['title'])}, {md(o['why'])}")
    lines.append("- `stop`: end the run and show the scoreboard")
    lines.append("")
    lines.append("Steering: `autopilot`, `checkpoints`, or `co-pilot`.")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# should-ask
# ---------------------------------------------------------------------------

def should_ask(r, steering=None):
    # With no style named, a 1-round run is Quick, so Autopilot.
    level = steering or r.get("steering") or (
        "autopilot" if r.get("rounds_planned") == 1 or str(r.get("mode", "")).lower() == "quick" else "checkpoints")
    pending = [c for c in open_candidates(r) if c["status"] != "applied"]
    options = next_options(r)
    choices = len(pending) + len(options)
    reasons = []
    if r.get("irreversible"):
        return {"ask": True, "steering": level, "reasons": ["a step that can't be undone: " + call_line(r)]}
    if level == "autopilot":
        return {"ask": False, "steering": level, "reasons": ["autopilot shows every round and keeps going"]}
    if level == "co-pilot":
        return {"ask": True, "steering": level, "reasons": [f"co-pilot asks every round ({choices} choices open)"]}
    # A marked fork is asked even when there is only 1 choice to make.
    if not r.get("fork") and len(pending) <= 1 and len(options) <= 1:
        return {"ask": False, "steering": level, "reasons": ["no real choice: the answer would not change what gets built"]}
    # checkpoints asks only at a real fork (references/rounds.md): a taste call or
    # an irreversible step the conductor names in "fork", a Provocation or
    # Transformation direction, or conflicting top candidates. The end of
    # round 1 alone is not a fork.
    if r.get("fork"):
        reasons.append("fork: " + r["fork"])
    fork_next = [o["id"] for o in options if o.get("depth_rung") in FORK_RUNGS]
    if fork_next:
        reasons.append("fork: next options include a Provocation or Transformation round ("
                       + ", ".join(fork_next) + ")")
    if r.get("depth_rung") in FORK_RUNGS and pending:
        reasons.append(f"fork: this is a {r['depth_rung']} round with unapplied candidates")
    ids = {c["id"] for c in pending[:4]}
    clashes = sorted({tuple(sorted((c["id"], x))) for c in pending[:4]
                      for x in c.get("conflicts_with", []) if x in ids})
    for a, b in clashes:
        reasons.append(f"fork: top candidates {a} and {b} conflict")
    return {"ask": bool(reasons), "steering": level,
            "reasons": reasons or ["checkpoints: no fork this round, show the card and continue"]}


# ---------------------------------------------------------------------------
# Scoreboard
# ---------------------------------------------------------------------------

SPARK = "▁▂▃▄▅▆▇█"

# The 4 named reasons for stopping, each as a sentence.
STOP_SENTENCES = {
    "clean": "Stopped: nothing important was left.",
    "diminishing": "Stopped: only small things were left.",
    "going in circles": "Stopped: a change undid an earlier one.",
    "limit reached": "Stopped: the round limit was reached.",
}


def stop_sentence(reason):
    known = STOP_SENTENCES.get(reason.strip().lower().rstrip("."))
    if known:
        return known
    text = reason.strip().rstrip(".")
    return f"Stopped: {text[:1].upper() + text[1:]}." if text else "Stopped."


def run_scores(run):
    if "scores_by_round" in run:
        _list(run, "scores_by_round", "run")
    if run.get("scores_by_round"):
        return run["scores_by_round"], run.get("score_rubric")
    last = run["rounds"][-1]
    return last.get("scores_by_round") or [], last.get("score_rubric")


def run_stats(run):
    rounds = run["rounds"]
    applied = [(r["round"], c) for r in rounds for c in r["candidates"] if c["status"] == "applied"]
    scores, rubric = run_scores(run)
    jump = None
    for s in scores:
        d = s["best"] - s["baseline"]
        if jump is None or d > jump[1]:
            jump = (s["round"], d)
    return {
        "ideas": sum(counts(r)["ideas"] for r in rounds),
        "cut": sum(counts(r)["cut"] for r in rounds),
        "applied": applied,
        "scores": scores,
        "rubric": rubric,
        "jump": jump,
    }


def render_scoreboard_widget(run, with_chart=False):
    st = run_stats(run)
    rounds = run["rounds"]
    scores = st["scores"]
    first = scores[0]["baseline"] if scores else None
    final = scores[-1]["best"] if scores else None
    summary = (f"EBI scoreboard for {clean(run['artifact'])}: {len(rounds)} rounds, "
               f"{st['ideas']} ideas, {len(st['applied'])} applied"
               + (f", score {fmt_num(first)} to {fmt_num(final)}." if scores else "."))
    parts = [f'<h2 class="sr-only">{esc(summary)}</h2>']
    kpi = ('<div style="background:var(--surface-1);border-radius:var(--radius);padding:1rem">'
           '<div style="font-size:13px;color:var(--text-secondary)">{}</div>'
           '<div style="font-size:24px;font-weight:500">{}</div></div>')
    tiles = [("Rounds", len(rounds)), ("Ideas weighed", st["ideas"]), ("Applied", len(st["applied"]))]
    if scores:
        tiles.append(("Score", f"{fmt_num(first)} → {fmt_num(final)}"))
    parts.append('<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:12px;margin:0 0 1rem">'
                 + "".join(kpi.format(esc(k), esc(v)) for k, v in tiles) + '</div>')
    if st["jump"] and st["jump"][1] > 0:
        parts.append(f'<p style="font-size:13px;color:var(--text-secondary);margin:0 0 1rem">'
                     f'<i class="ti ti-trending-up" style="font-size:16px;color:var(--text-success);vertical-align:-2px;margin-right:6px" aria-hidden="true"></i>'
                     f'Biggest jump: round {st["jump"][0]}, +{esc(fmt_num(st["jump"][1]))} on {esc(st["rubric"])}</p>')

    chart = with_chart and len(scores) >= 2
    if chart:
        labels = [f"Round {s['round']}" for s in scores]
        base = [s["baseline"] for s in scores]
        best = [s["best"] for s in scores]
        fallback = "; ".join(f"round {s['round']} baseline {fmt_num(s['baseline'])}, best {fmt_num(s['best'])}"
                             for s in scores)
        parts.append(
            '<div style="display:flex;flex-wrap:wrap;gap:16px;margin-bottom:8px;font-size:12px;color:var(--text-secondary)">'
            '<span style="display:flex;align-items:center;gap:4px"><span style="width:10px;height:10px;border-radius:2px;background:#2a78d6"></span>Best after the round, solid</span>'
            '<span style="display:flex;align-items:center;gap:4px"><span style="width:10px;height:10px;border-radius:2px;background:#898781"></span>Baseline at the start, dashed</span></div>'
            '<div style="position:relative;width:100%;height:220px;margin-bottom:1rem">'
            f'<canvas id="ebiScoreChart" role="img" aria-label="{esc("Line chart of baseline versus best score by round on " + clean(st["rubric"] or "the run rubric"))}">'
            f'{esc(fallback)}</canvas></div>')

    rows = []
    by_round = {x.get("round"): x for x in st["scores"]} if run.get("scores_by_round") else {}
    for r in rounds:
        icon, color, word = RESULT_STYLE[r["verification"]["result"]]
        applied = [c["title"] for c in r["candidates"] if c["status"] == "applied"]
        s = by_round.get(r.get("round"), round_scores(r))
        score = f', score {fmt_num(s["baseline"])} → {fmt_num(s["best"])}' if s else ""
        rung = f', {r["depth_rung"]}' if r.get("depth_rung") else ""
        rows.append(
            '<div style="padding:10px 0;border-top:0.5px solid var(--border)">'
            f'<div style="font-size:14px;font-weight:500">Round {r["round"]}: {esc(r["theme"])}'
            f'<span style="font-weight:400;color:var(--text-secondary)">{esc(rung + score)}</span></div>'
            f'<div style="font-size:13px;color:var(--text-secondary);margin-top:2px">'
            f'<i class="ti {icon}" style="font-size:16px;color:{color};vertical-align:-2px;margin-right:6px" aria-hidden="true"></i>'
            f'{esc(word)}. Applied: {esc("; ".join(applied) if applied else "no change")}</div></div>')
    parts.append("".join(rows))
    out = run.get("outcome")
    if out:
        stop = f' {stop_sentence(out["stop_reason"])}' if out.get("stop_reason") else ""
        parts.append(f'<p style="font-size:13px;margin:12px 0">{esc(out["summary"])}{esc(stop)}</p>')
    reason = (run.get("outcome") or {}).get("stop_reason") or ""
    at_limit = stop_sentence(reason) == STOP_SENTENCES["limit reached"]
    again = "" if is_last_planned(rounds[-1]) or at_limit else _button(
        "Run 1 more round", f"Run 1 more EBI round on {clean(run['artifact'])}")
    parts.append('<div style="display:flex;flex-wrap:wrap;gap:8px;margin-top:12px">'
                 + again
                 + _button("Write the hand-back", "Write the EBI hand-back for this run")
                 + '</div>')
    if chart:
        data = json.dumps({"labels": labels, "base": base, "best": best}).replace("</", "<\\/")
        parts.append(
            f'<script src="{CHART_JS}"></script>'
            '<script>(function(){var d=' + data + ';'
            'var dk=document.documentElement.dataset.mode?document.documentElement.dataset.mode==="dark":matchMedia("(prefers-color-scheme: dark)").matches;'
            'var g=dk?"#2c2c2a":"#e1e0d9",t="#898781";'
            'new Chart(document.getElementById("ebiScoreChart"),{type:"line",data:{labels:d.labels,datasets:['
            '{label:"Best",data:d.best,borderColor:"#2a78d6",backgroundColor:"#2a78d6",borderWidth:2,pointRadius:4,tension:0},'
            '{label:"Baseline",data:d.base,borderColor:"#898781",backgroundColor:"#898781",borderWidth:2,borderDash:[6,4],pointRadius:3,pointStyle:"rectRot",tension:0}]},'
            'options:{responsive:true,maintainAspectRatio:false,plugins:{legend:{display:false}},'
            'scales:{x:{grid:{display:false},ticks:{color:t}},y:{suggestedMin:Math.max(0,Math.min.apply(null,d.base)-10),'
            'suggestedMax:Math.min(100,Math.max.apply(null,d.best)+5),grid:{color:g},ticks:{color:t,precision:0}}}}});})();</script>')
    return "".join(parts)


def render_scoreboard_markdown(run):
    st = run_stats(run)
    scores = st["scores"]
    lines = [f"**EBI scoreboard: {md(run['artifact'])}**", ""]
    head = f"{len(run['rounds'])} rounds, {st['ideas']} ideas weighed, {st['cut']} cut, {len(st['applied'])} applied"
    if scores:
        head += (f", score {fmt_num(scores[0]['baseline'])} → {fmt_num(scores[-1]['best'])} "
                 f"on {md(st['rubric'])}")
    lines.append(head + ".")
    if st["jump"] and st["jump"][1] > 0:
        lines.append(f"Biggest jump: round {st['jump'][0]}, +{fmt_num(st['jump'][1])}.")
    lines.append("")
    measured = "| Baseline | Best | Level " if scores else ""
    lines.append(f"| Round | Theme | Applied {measured}| Check |")
    lines.append("|---|---|---|---|" + ("---|---|---|" if scores else ""))
    by_round = {s["round"]: s for s in scores}
    for r in run["rounds"]:
        s = by_round.get(r["round"])
        applied = "; ".join(md(c["title"]) for c in r["candidates"] if c["status"] == "applied") or "no change"
        cells = [str(r["round"]), md(r["theme"]), applied]
        if scores:
            cells += ([fmt_num(s["baseline"]), fmt_num(s["best"]), SPARK[min(7, int(s["best"] / 12.5))]]
                      if s else ["n/a", "n/a", ""])
        cells.append(RESULT_STYLE[r["verification"]["result"]][2])
        lines.append("| " + " | ".join(cells) + " |")
    out = run.get("outcome")
    if out:
        lines.append("")
        stop = f" {md(stop_sentence(out['stop_reason']))}" if out.get("stop_reason") else ""
        lines.append(md(out["summary"]) + stop)
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def cmd_card(a):
    r = validate_round(load_json(a.data))
    if a.format == "widget":
        return check_budget(render_card_widget(r, a.compact), CARD_BUDGET, "card widget")
    return check_budget(render_card_markdown(r, a.compact), CARD_BUDGET, "card markdown")


def cmd_form(a):
    r = validate_round(load_json(a.data))
    if a.format == "widget":
        return check_budget(render_form_widget(r), FORM_BUDGET, "form widget")
    if a.format == "askuser":
        return check_budget(render_form_askuser(r), FORM_BUDGET, "form askuser")
    return check_budget(render_form_markdown(r), FORM_BUDGET, "form markdown")


def cmd_scoreboard(a):
    run = validate_run(load_json(a.data))
    if a.format == "widget":
        return check_budget(render_scoreboard_widget(run, a.chart), SCOREBOARD_BUDGET, "scoreboard widget")
    return check_budget(render_scoreboard_markdown(run), SCOREBOARD_BUDGET, "scoreboard markdown")


def cmd_should_ask(a):
    r = validate_round(load_json(a.data))
    return json.dumps(should_ask(r, a.steering)) + "\n"


EXAMPLES = [
    ("round-card.html", "card", "round-2.json", "widget"),
    ("round-card.md", "card", "round-2.json", "markdown"),
    ("steer-form.html", "form", "round-2.json", "widget"),
    ("scoreboard.html", "scoreboard", "run.json", "widget"),
    ("scoreboard.md", "scoreboard", "run.json", "markdown"),
]


def cmd_examples(a):
    os.makedirs(a.out, exist_ok=True)
    written = []
    for name, sub, fixture, fmt in EXAMPLES:
        ns = argparse.Namespace(data=os.path.join(a.fixtures, fixture), format=fmt, compact=False, chart=False)
        text = {"card": cmd_card, "form": cmd_form, "scoreboard": cmd_scoreboard}[sub](ns)
        path = os.path.join(a.out, name)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text if text.endswith("\n") else text + "\n")
        written.append(path)
    return "\n".join(written) + "\n"


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        message = re.sub(r"invalid choice: '[^']*'", "invalid choice", message)
        message = re.sub(r"(--[\w-]+)=\S+", r"\1", message)
        super().error(message)


def main(argv=None):
    p = _Parser(prog="ebi-render.py", description="Render EBI round cards, steering forms, and scoreboards.")
    sub = p.add_subparsers(dest="cmd", required=True, parser_class=_Parser)
    c = sub.add_parser("card", help="1 round as a card")
    c.add_argument("--data", required=True)
    c.add_argument("--format", choices=["widget", "markdown"], default="widget")
    c.add_argument("--compact", action="store_true", help="Quick mode: top 3 candidates, no working list")
    f = sub.add_parser("form", help="steering form for the next round")
    f.add_argument("--data", required=True)
    f.add_argument("--format", choices=["widget", "askuser", "markdown"], default="widget")
    s = sub.add_parser("scoreboard", help="end-of-run scoreboard")
    s.add_argument("--data", required=True)
    s.add_argument("--format", choices=["widget", "markdown"], default="widget")
    s.add_argument("--chart", action="store_true",
                   help="widget only: add a line chart that loads Chart.js from the internet (cdnjs)")
    q = sub.add_parser("should-ask", help="decide whether this round waits for the user")
    q.add_argument("--data", required=True)
    q.add_argument("--steering", choices=STEERING)
    e = sub.add_parser("examples", help="regenerate the example outputs from fixtures")
    e.add_argument("--fixtures", required=True)
    e.add_argument("--out", required=True)
    a = p.parse_args(argv)
    handler = {"card": cmd_card, "form": cmd_form, "scoreboard": cmd_scoreboard,
               "should-ask": cmd_should_ask, "examples": cmd_examples}[a.cmd]
    try:
        out = handler(a)
    except InvalidInput as e:
        print(f"ebi-render: invalid input: {e}", file=sys.stderr)
        return EXIT_INVALID
    except BudgetError as e:
        print(f"ebi-render: over budget: {e}", file=sys.stderr)
        return EXIT_BUDGET
    sys.stdout.write(out if out.endswith("\n") else out + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
