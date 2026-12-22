#!/usr/bin/env python3
"""ebi-ledger.py: the EBI run ledger, so EBI can track itself and improve.

WHAT
----
An append-only JSON Lines ledger of EBI runs. Each line is 1 record:

  {"type": "start", ...}  1 per run: prompt type, artifact type, mode,
                          steering, surface, project basename, routing summary
  {"type": "round", ...}  1 per completed round: theme, depth rung, lens,
                          candidates, funnel, picks, verification, decision,
                          score before and after, outcome
  {"type": "outcome", ...}  a later outcome for a recorded round (for example
                          the person undid the change a week later)
  {"type": "end", ...}    1 per run: outcome shipped|abandoned|reverted,
                          optional 1 to 5 rating and a short note

Subcommands: start, round, outcome, end, report, dashboard, lessons. The schema and
the moment to call each one are documented in references/run-ledger.md (in this
skill folder).

PATH
----
--ledger PATH, else the EBI_LEDGER environment variable, else
~/.ebi/ledger.jsonl. The dashboard goes to ~/.ebi/dashboard.html unless --out
names another file. The log is off until the person turns it on:
"run_log": "on" in ~/.ebi/profile.json, or EBI_LOG=on. EBI_LOG=off always wins.
While it is off, no run is recorded. report and lessons still read old records,
and dashboard still writes its page when you ask for it.

Nothing is sent over the network. A dashboard made with --charts loads Chart.js
from cdnjs when you open it.

PRIVACY
-------
The ledger never stores artifact text. Only whitelisted fields are kept,
every string is passed through redact() (credential shapes become
<redacted>), error messages on stderr are redacted too, candidate titles
are cut to 120 characters, and notes and reasons have their own small caps. Unknown keys in round data are dropped.

CONCURRENCY
-----------
Every write takes an exclusive fcntl lock on the ledger file, validates
against the current contents under that lock, and appends 1 line with a
single write followed by fsync. 2 processes appending at once never
interleave or lose a line.

LESSONS
-------
`lessons` prints candidate lessons, each with its counts. It learns only from
rounds judged by someone other than the author. It is read-only.

Python stdlib only. macOS and Linux (it uses fcntl file locks).
"""

import argparse
import fcntl
import html
import json
import os
import re
import secrets
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

SCHEMA_VERSION = 1
DEFAULT_LEDGER = "~/.ebi/ledger.jsonl"
PROFILE = "~/.ebi/profile.json"
DEFAULT_DASHBOARD = "~/.ebi/dashboard.html"

TITLE_MAX = 120
SHORT_MAX = 60
ID_MAX = 40
REASON_MAX = 160
NOTE_MAX = 280

OUTCOMES = ("shipped", "abandoned", "reverted")
DECISIONS = ("change", "no-change")
PICKERS = ("human", "auto")
# "wildcard" is additive: the round-display.md card uses it for an unproven,
# clearly-labeled hypothesis candidate. card_to_round() passes it through
# unchanged, so it must validate here too.
CAND_STATUSES = ("proposed", "shortlisted", "picked", "applied", "cut", "deferred", "rejected", "wildcard")
# "partial" and "not_run" are additive: the round-display.md card's
# verification.result contract uses them (a check that partly passed, or one
# that has not run yet). card_to_round() passes them through unchanged.
VERIFY_RESULTS = ("pass", "fail", "skipped", "unverified", "partial", "not_run")
FUNNEL_KEYS = ("proposed", "cut", "shortlisted", "picked", "applied", "verified")
# Whether a round's result was better, and who judged it. Only a judge other
# than the author counts as outside evidence.
ROUND_RESULTS = ("better", "same", "worse", "unknown")
OUTSIDE_JUDGES = ("check", "blind-readers", "person")
ROUND_JUDGES = OUTSIDE_JUDGES + ("author",)

CHART_JS_URL = "https://cdnjs.cloudflare.com/ajax/libs/Chart.js/4.4.1/chart.umd.min.js"


class LedgerError(Exception):
    """A validation or state error. The CLI exits 2 with the message."""


# ---------------------------------------------------------------------------
# Redaction
# ---------------------------------------------------------------------------

# Covers sk- keys, ghp_ and friends, xox Slack tokens, AKIA and ASIA AWS key
# ids, bearer and basic auth tokens, and long hex strings (32 or more hex
# characters). A safety net only: never put the text of the work in the log.
_LOCAL_REDACT = re.compile(
    r"("
    r"sk-[A-Za-z0-9_-]{8,}"
    r"|(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}"
    r"|github_pat_[A-Za-z0-9_]{20,}"
    r"|xox[abposr]-[A-Za-z0-9-]{10,}"
    r"|(?:AKIA|ASIA)[0-9A-Z]{16}"
    r"|(?i:bearer|basic)\s+[A-Za-z0-9._=+/-]{8,}"
    r"|(?i:\b[0-9a-f]{32,}\b)"
    r")"
)


def redact(text):
    if not text:
        return text
    return _LOCAL_REDACT.sub("<redacted>", text)


def clean_str(value, maxlen, field=None, required=False):
    """Redact first, then flatten whitespace, then truncate. Returns None for
    an empty value unless required, which raises."""
    if value is None or (isinstance(value, str) and not value.strip()):
        if required:
            raise LedgerError("missing required field: %s" % field)
        return None
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        raise LedgerError("field %s must be a string" % field)
    text = redact(str(value))
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > maxlen:
        text = text[: maxlen - 3].rstrip() + "..."
    return text


def clean_num(value, field):
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise LedgerError("field %s must be a number or null" % field)
    return value


def clean_scalar(value, field):
    """impact and effort: a number or a short label such as high or S."""
    if value is None:
        return None
    if isinstance(value, bool):
        raise LedgerError("field %s must be a number or a short label" % field)
    if isinstance(value, (int, float)):
        return value
    return clean_str(value, 20, field)


def clean_id_list(value, field):
    if value is None:
        return []
    if not isinstance(value, list):
        raise LedgerError("field %s must be a list of candidate ids" % field)
    out = []
    for item in value:
        cid = clean_str(item, ID_MAX, field, required=True)
        if cid not in out:
            out.append(cid)
    return out


# ---------------------------------------------------------------------------
# Time
# ---------------------------------------------------------------------------

def now_utc():
    """EBI_LEDGER_NOW (ISO 8601) pins the clock for tests."""
    pinned = os.environ.get("EBI_LEDGER_NOW")
    if pinned:
        return parse_ts(pinned)
    return datetime.now(timezone.utc)


def parse_ts(text):
    try:
        dt = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except Exception:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------------------------------------------------------------------
# Ledger IO
# ---------------------------------------------------------------------------

def ledger_path(arg):
    raw = arg or os.environ.get("EBI_LEDGER") or DEFAULT_LEDGER
    return os.path.abspath(os.path.expanduser(raw))


def parse_lines(text):
    records, bad = [], 0
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except Exception:
            bad += 1
            continue
        if isinstance(rec, dict) and rec.get("type") in ("start", "round", "outcome", "end") and rec.get("run_id"):
            records.append(rec)
        else:
            bad += 1
    return records, bad


def read_records(path):
    if not os.path.exists(path):
        return [], 0
    with open(path, "r", encoding="utf-8") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_SH)
        try:
            text = fh.read()
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
    records, bad = parse_lines(text)
    if bad:
        sys.stderr.write("ebi-ledger: skipped %d malformed line(s) in %s\n" % (bad, path))
    return records, bad


def keep_ebi_private(path):
    """~/.ebi holds the log and the profile: owner only, even if it was there."""
    folder = os.path.abspath(os.path.expanduser(os.path.dirname(DEFAULT_LEDGER)))
    if path.startswith(folder + os.sep):
        os.chmod(folder, 0o700)


def locked_append(path, build_record):
    """Open, lock, read current records, let build_record(records) validate
    and return the new record, then append it as 1 line. All under 1 lock."""
    parent = os.path.dirname(path)
    if parent and not os.path.isdir(parent):
        os.makedirs(parent, mode=0o700, exist_ok=True)
    keep_ebi_private(path)
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, "r+", encoding="utf-8") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        try:
            fh.seek(0)
            records, _bad = parse_lines(fh.read())
            record = build_record(records)
            line = json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n"
            fh.seek(0, os.SEEK_END)
            fh.write(line)
            fh.flush()
            os.fsync(fh.fileno())
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
    return record


def outcome_of(rec):
    """The stored outcome of a round or outcome record; unknown when absent."""
    out = rec.get("outcome")
    return out if isinstance(out, dict) else {"result": "unknown", "by": None, "note": None}


def is_outside(outcome):
    return outcome.get("by") in OUTSIDE_JUDGES and outcome.get("result") in ("better", "same", "worse")


def build_runs(records):
    """run_id -> {"start": rec|None, "rounds": [rec...], "end": rec|None}.
    Each round carries its effective outcome: the latest record wins, except
    that the author never replaces an outside judge's outcome."""
    runs, later = {}, []
    for rec in records:
        run = runs.setdefault(rec["run_id"], {"start": None, "rounds": [], "end": None})
        kind = rec.get("type")
        if kind == "start" and run["start"] is None:
            run["start"] = rec
        elif kind == "round":
            run["rounds"].append(rec)
        elif kind == "outcome":
            later.append(rec)
        elif kind == "end" and run["end"] is None:
            run["end"] = rec
    for rec in later:
        rounds = runs[rec["run_id"]]["rounds"]
        new = outcome_of(rec)
        for i, rnd in enumerate(rounds):
            if rnd.get("round") != rec.get("round"):
                continue
            if rec.get("undone"):
                rnd = rounds[i] = dict(rnd, undone=True)
            if new.get("by") in OUTSIDE_JUDGES or not is_outside(outcome_of(rnd)):
                rounds[i] = dict(rnd, outcome=new)
    for run in runs.values():
        run["rounds"].sort(key=lambda r: (r.get("round") or 0, r.get("ts") or ""))
    return runs


def new_run_id(now, taken=()):
    while True:
        rid = "ebi-%s-%s" % (now.strftime("%Y%m%d-%H%M%S"), secrets.token_hex(4))
        if rid not in taken:
            return rid


# ---------------------------------------------------------------------------
# Record builders (validation lives here)
# ---------------------------------------------------------------------------

def make_start(args, now, records=()):
    project = args.project if args.project else os.path.basename(os.getcwd())
    project = os.path.basename(str(project).rstrip("/")) or "unknown"
    return {
        "v": SCHEMA_VERSION,
        "type": "start",
        "run_id": new_run_id(now, {r["run_id"] for r in records}),
        "ts": iso(now),
        "prompt_type": clean_str(args.prompt_type, SHORT_MAX, "prompt_type"),
        "artifact_type": clean_str(args.artifact_type, SHORT_MAX, "artifact_type"),
        "mode": (clean_str(args.mode, SHORT_MAX, "mode") or "quick").lower(),
        "steering": clean_str(args.steering, SHORT_MAX, "steering"),
        "surface": clean_str(args.surface, SHORT_MAX, "surface"),
        "project": clean_str(project, SHORT_MAX, "project"),
        "routing": clean_str(args.routing, NOTE_MAX, "routing"),
    }


def normalize_candidate(cand, idx):
    if not isinstance(cand, dict):
        raise LedgerError("candidates[%d] must be an object" % idx)
    status = (cand.get("status") or "proposed")
    if status not in CAND_STATUSES:
        raise LedgerError("candidates[%d].status must be 1 of %s" % (idx, ", ".join(CAND_STATUSES)))
    out = {
        "id": clean_str(cand.get("id"), ID_MAX, "candidates[%d].id" % idx, required=True),
        "title": clean_str(cand.get("title"), TITLE_MAX, "candidates[%d].title" % idx),
        "impact": clean_scalar(cand.get("impact"), "candidates[%d].impact" % idx),
        "evidence": clean_scalar(cand.get("evidence"), "candidates[%d].evidence" % idx),
        "effort": clean_scalar(cand.get("effort"), "candidates[%d].effort" % idx),
        "score": clean_num(cand.get("score"), "candidates[%d].score" % idx),
        "status": status,
        "cut_reason": clean_str(cand.get("cut_reason"), REASON_MAX, "candidates[%d].cut_reason" % idx),
    }
    lens = clean_str(cand.get("lens"), SHORT_MAX, "candidates[%d].lens" % idx)
    if lens:
        out["lens"] = lens
    return out


def normalize_lens(value):
    if value is None:
        return []
    items = value if isinstance(value, list) else [value]
    out = []
    for item in items:
        lens = clean_str(item, SHORT_MAX, "lens")
        if lens and lens not in out:
            out.append(lens)
    return out


def make_outcome(result, by, note):
    """Unknown unless the caller says otherwise: never inferred from what was
    applied or from a score."""
    result = result or "unknown"
    if result not in ROUND_RESULTS:
        raise LedgerError("outcome result must be 1 of %s" % ", ".join(ROUND_RESULTS))
    if by is not None and by not in ROUND_JUDGES:
        raise LedgerError("outcome judge must be 1 of %s" % ", ".join(ROUND_JUDGES))
    if result != "unknown" and by is None:
        raise LedgerError("outcome %s needs a judge (--outcome-by)" % result)
    return {"result": result, "by": by, "note": clean_str(note, REASON_MAX, "outcome_note")}


def outcome_fields(data):
    """(result, by, note) from round data: either outcome/outcome_by/outcome_note
    or the stored {result, by, note} object."""
    raw = data.get("outcome")
    if isinstance(raw, dict):
        return raw.get("result"), raw.get("by"), raw.get("note")
    return raw, data.get("outcome_by"), data.get("outcome_note")


def make_round(data, run_id, records, now):
    if not isinstance(data, dict):
        raise LedgerError("round data must be a JSON object")
    data_run = data.get("run_id")
    if data_run is not None and data_run != run_id:
        raise LedgerError("round data run_id %r does not match --run %r"
                          % (redact(str(data_run)), redact(str(run_id))))
    runs = build_runs(records)
    run = runs.get(run_id)
    if run is None or run["start"] is None:
        raise LedgerError("unknown run %s: call start first" % redact(str(run_id)))
    if run["end"] is not None:
        raise LedgerError("run %s already ended" % run_id)

    rnd = data.get("round")
    if isinstance(rnd, bool) or not isinstance(rnd, int) or rnd < 1:
        raise LedgerError("round must be an integer of 1 or more")
    if any(r.get("round") == rnd for r in run["rounds"]):
        raise LedgerError("run %s already has round %d" % (run_id, rnd))

    lens = normalize_lens(data.get("lens"))
    raw_cands = data.get("candidates") or []
    if not isinstance(raw_cands, list):
        raise LedgerError("candidates must be a list")
    cands = [normalize_candidate(c, i) for i, c in enumerate(raw_cands)]
    ids = [c["id"] for c in cands]
    if len(set(ids)) != len(ids):
        raise LedgerError("candidate ids must be unique within a round")

    picked = clean_id_list(data.get("picked"), "picked")
    recommended = clean_id_list(data.get("recommended"), "recommended")
    applied = clean_id_list(data.get("applied"), "applied")
    for field, lst in (("picked", picked), ("recommended", recommended), ("applied", applied)):
        unknown = [x for x in lst if x not in ids]
        if unknown:
            raise LedgerError("%s names unknown candidate id(s): %s" % (field, ", ".join(unknown)))

    picked_by = data.get("picked_by")
    if picked_by is not None and picked_by not in PICKERS:
        raise LedgerError("picked_by must be human or auto")
    if picked and picked_by is None:
        raise LedgerError("picked_by is required when picked is not empty: pass --picked-by human or "
                          "--picked-by auto (see references/run-ledger.md, \"Logging a round from the card\")")
    if not picked:
        # Nobody picked anything, so there is no picker to record.
        picked_by = None

    decision = data.get("decision")
    if decision not in DECISIONS:
        raise LedgerError("decision must be change or no-change")
    if decision == "no-change" and applied:
        raise LedgerError("a no-change round cannot list applied candidates")
    if decision == "change" and not applied:
        raise LedgerError("a change round must list at least 1 applied candidate")

    verification = data.get("verification") or {}
    if not isinstance(verification, dict):
        raise LedgerError("verification must be an object with check and result")
    vresult = verification.get("result")
    if vresult is not None and vresult not in VERIFY_RESULTS:
        raise LedgerError("verification.result must be 1 of %s" % ", ".join(VERIFY_RESULTS))
    ver = {
        "check": clean_str(verification.get("check"), REASON_MAX, "verification.check"),
        "result": vresult,
    }

    funnel_in = data.get("funnel")
    if funnel_in is None:
        funnel = {
            "proposed": len(cands),
            "picked": len(picked),
            "applied": len(applied),
        }
    else:
        if not isinstance(funnel_in, dict):
            raise LedgerError("funnel must be an object of counts")
        funnel = {}
        for key in FUNNEL_KEYS:
            if key in funnel_in:
                val = funnel_in[key]
                if isinstance(val, bool) or not isinstance(val, int) or val < 0:
                    raise LedgerError("funnel.%s must be a non-negative integer" % key)
                funnel[key] = val

    return {
        "v": SCHEMA_VERSION,
        "type": "round",
        "run_id": run_id,
        "ts": iso(now),
        "round": rnd,
        "theme": clean_str(data.get("theme"), SHORT_MAX, "theme", required=True),
        "depth_rung": clean_str(data.get("depth_rung"), SHORT_MAX, "depth_rung"),
        "lens": lens,
        "candidates": cands,
        "funnel": funnel,
        "recommended": recommended,
        "picked": picked,
        "picked_by": picked_by,
        "applied": applied,
        "verification": ver,
        "decision": decision,
        "score_before": clean_num(data.get("score_before"), "score_before"),
        "score_after": clean_num(data.get("score_after"), "score_after"),
        "note": clean_str(data.get("note"), NOTE_MAX, "note"),
        "outcome": make_outcome(*outcome_fields(data)),
    }


# The run id the documented examples use before a run exists.
PLACEHOLDER_RUN = "ebi-example"


def card_to_round(card, named=()):
    """Convert a round-display.md ROUND JSON card into the shape make_round()
    accepts, so --from-card runs through that same validation and write path
    as --data. The mapping is documented in references/run-ledger.md under
    "Logging a round from the card". No cleaning or truncation
    happens here; make_round() and its helpers do that identically for both
    --data and --from-card, so there is 1 validation path, not 2.
    """
    if not isinstance(card, dict):
        raise LedgerError("card data must be a JSON object")
    cand_in = card.get("candidates")
    if not isinstance(cand_in, list):
        raise LedgerError("card candidates must be a list")

    candidates = []
    for i, c in enumerate(cand_in):
        if not isinstance(c, dict):
            raise LedgerError("card candidates[%d] must be an object" % i)
        candidates.append({
            "id": c.get("id"),
            "title": c.get("title"),
            "impact": c.get("impact"),
            "evidence": c.get("evidence"),
            "effort": c.get("effort"),
            "score": c.get("score"),
            "status": c.get("status") or "proposed",
            "cut_reason": c.get("cut_reason"),
        })

    def ids_with(*statuses):
        return [c["id"] for c in candidates if c["status"] in statuses]

    applied = ids_with("applied")
    check = card.get("verification")
    unchecked = not isinstance(check, dict) or check.get("result") in (None, "not_run")
    if not applied and unchecked:
        raise LedgerError("this card was drawn before the changes: record the check, mark any applied "
                          "ideas \"applied\", then log it (see references/run-ledger.md, "
                          "\"Logging a round from the card\")")
    # picked: what was applied, plus what the caller names. A card's "picked"
    # status is only a recommendation, so it is not counted.
    picked = applied + [str(i) for i in named if str(i) not in [str(a) for a in applied]]
    # A score means something only with the named test or checklist behind it.
    rubric = card.get("score_rubric")
    if not (isinstance(rubric, str) and rubric.strip()):
        for c in candidates:
            c["score"] = None
        card = dict(card, scores_by_round=None)

    # A card lists every idea, kept or cut, so the counts come from that list.
    cut = len(ids_with("cut", "rejected"))
    funnel = {
        "proposed": len(candidates),
        "cut": cut,
        "shortlisted": len(candidates) - cut,
        "picked": len(picked),
        "applied": len(applied),
    }

    verification = card.get("verification")
    if verification is None:
        verification = {}
    if not isinstance(verification, dict):
        raise LedgerError("card verification must be an object")
    vresult = verification.get("result")
    funnel["verified"] = len(applied) if vresult == "pass" else 0

    round_no = card.get("round")
    sbr = card.get("scores_by_round")
    if sbr is None:
        sbr = []
    if not isinstance(sbr, list):
        raise LedgerError("card scores_by_round must be a list")
    score_before = score_after = None
    for row in sbr:
        if isinstance(row, dict) and row.get("round") == round_no:
            score_before = row.get("baseline")
            score_after = row.get("best")

    return {
        # run_id is set by cmd_round from --run; the card's own run_id (if
        # any) is display only and never reaches the ledger record.
        "round": round_no,
        "theme": card.get("theme"),
        "depth_rung": card.get("depth_rung"),
        "lens": card.get("lens"),
        "candidates": candidates,
        "funnel": funnel,
        # A card is 1 snapshot after Verify: a candidate the conductor
        # recommended and the human accepted already shows "applied", not
        # "picked", so there is no separate recommended-versus-chosen signal
        # left to report. Always [], so a --from-card round never manufactures
        # an override (report/compute_report and lessons already skip a round
        # whose recommended is empty when computing the override rate).
        "recommended": [],
        "picked": picked,
        "applied": applied,
        "verification": {"check": verification.get("check"), "result": vresult},
        "decision": "change" if applied else "no-change",
        "score_before": score_before,
        "score_after": score_after,
        "outcome": card.get("outcome"),
        "outcome_by": card.get("outcome_by"),
        "outcome_note": card.get("outcome_note"),
    }


def make_later_outcome(args, records, now):
    """A later outcome for a recorded round; allowed after the run ended."""
    run = build_runs(records).get(args.run)
    if run is None or run["start"] is None:
        raise LedgerError("unknown run %s: call start first" % redact(str(args.run)))
    if not any(r.get("round") == args.round for r in run["rounds"]):
        raise LedgerError("run %s has no round %d" % (args.run, args.round))
    rec = {
        "v": SCHEMA_VERSION,
        "type": "outcome",
        "run_id": args.run,
        "ts": iso(now),
        "round": args.round,
        "outcome": make_outcome(args.result, args.by, args.note),
    }
    if args.undone:
        rec["undone"] = True
    return rec


def make_end(args, records, now):
    runs = build_runs(records)
    run = runs.get(args.run)
    if run is None or run["start"] is None:
        raise LedgerError("unknown run %s: call start first" % redact(str(args.run)))
    if run["end"] is not None:
        raise LedgerError("run %s already ended" % args.run)
    if args.rating is not None and not (1 <= args.rating <= 5):
        raise LedgerError("rating must be 1 to 5")
    return {
        "v": SCHEMA_VERSION,
        "type": "end",
        "run_id": args.run,
        "ts": iso(now),
        "outcome": args.outcome,
        "rating": args.rating,
        "note": clean_str(args.note, NOTE_MAX, "note"),
    }


# ---------------------------------------------------------------------------
# Report math
# ---------------------------------------------------------------------------

def rate(num, den):
    return round(num / den, 4) if den else None


def mean(values):
    return round(sum(values) / len(values), 4) if values else None


def filter_runs(runs, since_days, now):
    kept = {}
    cutoff = now - timedelta(days=since_days) if since_days is not None else None
    for rid, run in runs.items():
        if run["start"] is None:
            continue  # orphan rounds or ends without a start are ignored
        if cutoff is not None:
            ts = parse_ts(run["start"].get("ts"))
            if ts is None or ts < cutoff:
                continue
        kept[rid] = run
    return kept


def idea_counts(rnd):
    """The 1 count of raw ideas, cuts and applied used everywhere. The funnel
    wins when the round recorded one; otherwise the stored ideas are counted."""
    cands = rnd.get("candidates") or []
    funnel = rnd.get("funnel") or {}
    applied = set(rnd.get("applied") or [])
    applied |= {c["id"] for c in cands if c.get("status") == "applied"}
    raw = funnel.get("proposed", len(cands))
    cut = funnel.get("cut", sum(1 for c in cands if c.get("status") in ("cut", "rejected")))
    return {"raw": raw, "cut": cut, "applied": len(applied)}


def compute_report(records, since_days=None, now=None):
    now = now or now_utc()
    runs = filter_runs(build_runs(records), since_days, now)
    starts = [r["start"] for r in runs.values()]
    rounds = [rnd for r in runs.values() for rnd in r["rounds"]]

    def count(field):
        return dict(sorted(Counter((s.get(field) or "unknown") for s in starts).items()))

    outcomes = Counter((r["end"] or {}).get("outcome") or "open" for r in runs.values())
    ratings = [r["end"]["rating"] for r in runs.values() if r["end"] and r["end"].get("rating") is not None]

    pick_rounds = [r for r in rounds if r.get("picked_by")]
    human_rounds = [r for r in pick_rounds if r["picked_by"] == "human"]
    rec_rounds = [r for r in human_rounds if r.get("recommended")]
    overrides = [r for r in rec_rounds if set(r.get("picked") or []) != set(r["recommended"])]
    judged_rec = [r for r in rec_rounds if is_outside(outcome_of(r))]
    judged_overrides = [r for r in overrides if is_outside(outcome_of(r))]

    def bucket():
        return {"rounds": 0, "raw": 0, "cut": 0, "applied": 0,
                "judged": 0, "better": 0, "same": 0, "worse": 0}

    theme, lens, totals = defaultdict(bucket), defaultdict(bucket), bucket()
    deltas_by_round = defaultdict(list)
    all_deltas = []
    results, judges = Counter(), Counter()
    undone_rounds, undone_changes = 0, 0

    for rnd in rounds:
        n = idea_counts(rnd)
        outcome = outcome_of(rnd)
        rows = [totals, theme[rnd.get("theme") or "unknown"]]
        rows += [lens[name] for name in rnd.get("lens") or []]
        for row in rows:
            row["rounds"] += 1
            for key in ("raw", "cut", "applied"):
                row[key] += n[key]
            if is_outside(outcome):
                row["judged"] += 1
                row[outcome["result"]] += 1
        before, after = rnd.get("score_before"), rnd.get("score_after")
        if isinstance(before, (int, float)) and isinstance(after, (int, float)):
            deltas_by_round[rnd.get("round")].append(after - before)
            all_deltas.append(after - before)
        results[outcome.get("result") or "unknown"] += 1
        judges[outcome.get("by") or "none"] += 1
        if rnd.get("undone"):
            undone_rounds += 1
            undone_changes += n["applied"]

    return {
        "generated": iso(now),
        "since_days": since_days,
        "runs": len(runs),
        "rounds": len(rounds),
        "by_artifact_type": count("artifact_type"),
        "by_prompt_type": count("prompt_type"),
        "by_mode": count("mode"),
        "outcomes": dict(sorted(outcomes.items())),
        "avg_rounds_per_run": rate(len(rounds), len(runs)),
        "avg_rating": mean(ratings),
        "rated_runs": len(ratings),
        "ideas": {k: totals[k] for k in ("raw", "cut", "applied")},
        "decided": {
            "person": len(human_rounds),
            "ebi": len(pick_rounds) - len(human_rounds),
            "not_recorded": len(rounds) - len(pick_rounds),
            "person_rounds_with_recommendation": len(rec_rounds),
            "overrides": len(overrides),
            "override_rate": rate(len(overrides), len(rec_rounds)),
            "judged_with_recommendation": len(judged_rec),
            "judged_overrides": len(judged_overrides),
        },
        "undone": {
            "rounds": undone_rounds,
            "changes": undone_changes,
            "runs_reverted": outcomes.get("reverted", 0),
        },
        "round_outcomes": {
            "by_result": {k: results[k] for k in ROUND_RESULTS},
            "by_judge": {k: judges[k] for k in ROUND_JUDGES + ("none",)},
            "outside_rounds": totals["judged"],
            "outside_better": totals["better"],
            "outside_share": rate(totals["judged"], len(rounds)),
            "regressions": totals["worse"],
        },
        "by_theme": dict(sorted(theme.items())),
        "by_lens": dict(sorted(lens.items())),
        "score_delta": {
            "rounds_scored": len(all_deltas),
            "mean_delta": mean(all_deltas),
            "by_round": {str(k): {"n": len(v), "mean_delta": mean(v)}
                         for k, v in sorted(deltas_by_round.items(), key=lambda kv: kv[0] or 0)},
        },
    }


def pct(value):
    return "n/a" if value is None else "%d%%" % round(value * 100)


def format_report(rep):
    out = []
    window = "all time" if rep["since_days"] is None else "last %s days" % rep["since_days"]
    out.append("EBI run ledger report (%s, generated %s)" % (window, rep["generated"]))
    out.append("Runs: %d   Rounds: %d   Avg rounds per run: %s   Avg rating: %s (%d rated)" % (
        rep["runs"], rep["rounds"],
        "n/a" if rep["avg_rounds_per_run"] is None else rep["avg_rounds_per_run"],
        "n/a" if rep["avg_rating"] is None else rep["avg_rating"], rep["rated_runs"]))
    out.append("Outcomes: " + (", ".join("%s %d" % kv for kv in rep["outcomes"].items()) or "none"))
    for label, key in (("By artifact type", "by_artifact_type"), ("By prompt type", "by_prompt_type"), ("By mode", "by_mode")):
        out.append("%s: %s" % (label, ", ".join("%s %d" % kv for kv in rep[key].items()) or "none"))
    i = rep["ideas"]
    out.append("Ideas: %d raw, %d cut, %d applied" % (i["raw"], i["cut"], i["applied"]))
    d = rep["decided"]
    out.append("Who decided: a person in %d round(s), EBI on its own in %d, not recorded in %d" % (
        d["person"], d["ebi"], d["not_recorded"]))
    out.append("A person changed the recommendation in %d of %d round(s) (%s)" % (
        d["overrides"], d["person_rounds_with_recommendation"], pct(d["override_rate"])))
    u = rep["undone"]
    out.append("Undone later: %d round(s) holding %d applied change(s); %d run(s) ended reverted" % (
        u["rounds"], u["changes"], u["runs_reverted"]))
    o = rep["round_outcomes"]
    out.append("Round outcomes by result: " + ", ".join("%s %d" % kv for kv in o["by_result"].items()))
    out.append("Round outcomes by judge: " + ", ".join("%s %d" % kv for kv in o["by_judge"].items()))
    out.append("Judged by someone other than the author (check, blind-readers, person): %d of %d round(s) (%s); worse %d" % (
        o["outside_rounds"], rep["rounds"], pct(o["outside_share"]), o["regressions"]))
    out.append("")
    for label, key in (("theme", "by_theme"), ("lens", "by_lens")):
        out.append("By %s (rounds, raw ideas, cut, applied; then results from others):" % label)
        for name, t in rep[key].items():
            out.append("  %-32s %3d  raw %d cut %d applied %d; judged %d: better %d, same %d, worse %d" % (
                name, t["rounds"], t["raw"], t["cut"], t["applied"], t["judged"],
                t["better"], t["same"], t["worse"]))
    s = rep["score_delta"]
    out.append("Score delta: mean %s over %d scored round(s)" % (
        "n/a" if s["mean_delta"] is None else s["mean_delta"], s["rounds_scored"]))
    for k, v in s["by_round"].items():
        out.append("  round %s: mean %s (n=%d)" % (k, v["mean_delta"], v["n"]))
    return "\n".join(out)


# ---------------------------------------------------------------------------
# Lessons (read-only, evidence-backed)
# ---------------------------------------------------------------------------

def compute_lessons(rep, min_judged=5, min_worse=3, override_threshold=0.5, min_rounds=5):
    """Only results judged by someone other than the author count. What was
    applied, and the author's own scores, never make a lesson."""
    lessons = []
    for kind, key in (("theme", "by_theme"), ("lens", "by_lens")):
        for name, t in rep[key].items():
            evidence = {k: t[k] for k in ("judged", "better", "same", "worse")}
            if t["worse"] >= min_worse:
                lessons.append({
                    "kind": "made-worse",
                    "subject": name,
                    "evidence": evidence,
                    "claim": "The %s %s was judged worse in %d of %d judged rounds." % (
                        kind, name, t["worse"], t["judged"]),
                    "suggestion": "Compare with the original more closely before applying changes here.",
                })
            elif t["judged"] >= min_judged and t["better"] == 0:
                lessons.append({
                    "kind": "never-better",
                    "subject": name,
                    "evidence": evidence,
                    "claim": "The %s %s was judged %d times and never better." % (kind, name, t["judged"]),
                    "suggestion": "Use it later, or only when a note points there.",
                })
    total, changed = rep["decided"]["judged_with_recommendation"], rep["decided"]["judged_overrides"]
    share = rate(changed, total)
    if total >= min_rounds and share is not None and share >= override_threshold:
        lessons.append({
            "kind": "human-override",
            "subject": "recommendations",
            "evidence": {"judged_rounds_with_recommendation": total, "overrides": changed, "override_rate": share},
            "claim": "A person picked something other than the recommendation in %d of %d judged rounds (%s)." % (
                changed, total, pct(share)),
            "suggestion": "Review how ideas are ranked; the recommendation may not match what the person values.",
        })
    return lessons


def format_lessons(lessons, rep):
    head = ("Candidate lessons from %d run(s) and %d round(s). This command changes nothing: "
            "you decide what to do with each one." % (rep["runs"], rep["rounds"]))
    if not lessons:
        return head + "\nNo lesson crosses its evidence threshold yet."
    out = [head]
    for i, l in enumerate(lessons, 1):
        ev = ", ".join("%s=%s" % kv for kv in l["evidence"].items())
        out.append("%d. [%s] %s\n   Evidence: %s\n   Suggestion: %s" % (i, l["kind"], l["claim"], ev, l["suggestion"]))
    return "\n".join(out)


# ---------------------------------------------------------------------------
# Dashboard
# ---------------------------------------------------------------------------

def esc(value):
    return html.escape("" if value is None else str(value), quote=True)


def table(tid, headers, rows):
    head = "".join("<th scope=\"col\">%s</th>" % esc(h) for h in headers)
    body = "".join("<tr>%s</tr>" % "".join("<td>%s</td>" % esc(c) for c in row) for row in rows)
    if not rows:
        body = "<tr><td colspan=\"%d\" class=\"muted\">No data yet</td></tr>" % len(headers)
    return "<table id=\"%s\"><thead><tr>%s</tr></thead><tbody>%s</tbody></table>" % (tid, head, body)


def dashboard_data(records, rep):
    runs = filter_runs(build_runs(records), rep["since_days"], parse_ts(rep["generated"]))
    by_day = defaultdict(Counter)
    timeline = []
    for rid, run in sorted(runs.items(), key=lambda kv: kv[1]["start"].get("ts") or ""):
        start = run["start"]
        day = (start.get("ts") or "")[:10] or "unknown"
        outcome = (run["end"] or {}).get("outcome") or "open"
        by_day[day][outcome] += 1
        timeline.append({
            "run_id": rid,
            "date": day,
            "artifact_type": start.get("artifact_type") or "unknown",
            "mode": start.get("mode") or "unknown",
            "outcome": outcome,
            "rating": (run["end"] or {}).get("rating"),
            "rounds": [{
                "round": r.get("round"),
                "theme": r.get("theme"),
                "decision": r.get("decision"),
                "picked_by": r.get("picked_by"),
                "delta": (round(r["score_after"] - r["score_before"], 4)
                          if isinstance(r.get("score_before"), (int, float)) and isinstance(r.get("score_after"), (int, float))
                          else None),
            } for r in run["rounds"]],
        })
    days = sorted(by_day)
    return {
        "days": days,
        "outcomes": {o: [by_day[d][o] for d in days] for o in ("shipped", "abandoned", "reverted", "open")},
        "themes": [dict(name=k, **v) for k, v in rep["by_theme"].items()],
        "ideas": rep["ideas"],
        "decided": {"person": rep["decided"]["person"], "ebi": rep["decided"]["ebi"]},
        "timeline": timeline,
    }


DASHBOARD_TEMPLATE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex">
<title>EBI Run Ledger</title>
<style>
:root {
  --bg: #f7f6f2; --panel: #ffffff; --ink: #1d1d1b; --muted: #6b6a65; --line: #e2e0d8;
  --accent: #2f6fdb; --good: #1f8a5b; --warn: #c7771a; --bad: #c2413b; --idle: #8d8b84;
  --chip-change: #dcebdf; --chip-nochange: #ecebe6;
}
@media (prefers-color-scheme: dark) {
  :root:not([data-theme="light"]) {
    --bg: #141413; --panel: #1f1e1c; --ink: #edebe4; --muted: #a3a097; --line: #34322e;
    --accent: #7aa7f5; --good: #5cc494; --warn: #e6a456; --bad: #ef7d77; --idle: #85827a;
    --chip-change: #23402f; --chip-nochange: #2b2a27;
  }
}
:root[data-theme="dark"] {
  --bg: #141413; --panel: #1f1e1c; --ink: #edebe4; --muted: #a3a097; --line: #34322e;
  --accent: #7aa7f5; --good: #5cc494; --warn: #e6a456; --bad: #ef7d77; --idle: #85827a;
  --chip-change: #23402f; --chip-nochange: #2b2a27;
}
* { box-sizing: border-box; }
body { margin: 0; background: var(--bg); color: var(--ink);
  font: 15px/1.5 -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; }
html, body { overflow-x: hidden; }
main { max-width: 1080px; margin: 0 auto; padding: 24px 16px 48px; }
h1 { font-size: 26px; margin: 0 0 4px; letter-spacing: -0.01em; }
h2 { font-size: 16px; margin: 0 0 12px; }
.muted { color: var(--muted); }
.kpis { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(140px, 100%), 1fr)); gap: 12px; margin: 20px 0; }
.kpi, .card { background: var(--panel); border: 1px solid var(--line); border-radius: 12px; padding: 14px 16px; }
.kpi b { display: block; font-size: 24px; font-variant-numeric: tabular-nums; }
.grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(320px, 100%), 1fr)); gap: 16px; }
.chart { position: relative; height: 240px; }
table { width: 100%; border-collapse: collapse; font-size: 13px; font-variant-numeric: tabular-nums; }
th, td { text-align: left; padding: 6px 8px; border-bottom: 1px solid var(--line); }
details { margin-top: 10px; }
summary { cursor: pointer; color: var(--muted); font-size: 13px; }
body.no-charts .chart { display: none; }
.timeline { display: flex; flex-direction: column; gap: 10px; }
.run { display: grid; grid-template-columns: minmax(0, 260px) 1fr; gap: 12px; align-items: start;
  border-bottom: 1px solid var(--line); padding-bottom: 10px; }
.run code { font-size: 12px; overflow-wrap: anywhere; }
.chips { display: flex; flex-wrap: wrap; gap: 6px; }
.chip { font-size: 12px; padding: 3px 8px; border-radius: 999px; background: var(--chip-nochange); }
.chip.change { background: var(--chip-change); }
.tag { font-size: 11px; text-transform: uppercase; letter-spacing: 0.04em; }
.tag.shipped { color: var(--good); } .tag.abandoned { color: var(--warn); }
.tag.reverted { color: var(--bad); } .tag.open { color: var(--idle); }
@media (max-width: 600px) { .run { grid-template-columns: 1fr; } }
</style>
</head>
<body>
<main>
<h1>EBI Run Ledger</h1>
<p class="muted">__SUBTITLE__</p>
<section class="kpis">__KPIS__</section>
__EMPTY__
<section class="grid">
  <article class="card"><h2>Runs over time</h2>
    <div class="chart"><canvas id="chart-runs" aria-label="Runs per day by outcome"></canvas></div>
    <details class="data"><summary>Data table</summary>__T_RUNS__</details></article>
  <article class="card"><h2>Results by theme, judged by others</h2>
    <div class="chart"><canvas id="chart-themes" aria-label="Results by theme"></canvas></div>
    <details class="data"><summary>Data table</summary>__T_THEMES__</details></article>
  <article class="card"><h2>Ideas</h2>
    <div class="chart"><canvas id="chart-ideas" aria-label="Raw ideas, cut and applied"></canvas></div>
    <details class="data"><summary>Data table</summary>__T_IDEAS__</details></article>
  <article class="card"><h2>Who decided</h2>
    <div class="chart"><canvas id="chart-decided" aria-label="Who decided"></canvas></div>
    <details class="data"><summary>Data table</summary>__T_DECIDED__</details></article>
</section>
<section class="card" style="margin-top:16px">
  <h2>Per-run round timeline</h2>
  <div class="timeline" id="timeline">__TIMELINE__</div>
</section>
</main>
<script id="ebi-data" type="application/json">__DATA__</script>
__CHARTJS__
<script>
(function () {
  if (typeof window.Chart === "undefined") {
    document.body.classList.add("no-charts");
    document.querySelectorAll("details.data").forEach(function (d) { d.open = true; });
    return;
  }
  var data = JSON.parse(document.getElementById("ebi-data").textContent);
  var css = getComputedStyle(document.documentElement);
  function v(name) { return css.getPropertyValue(name).trim(); }
  Chart.defaults.color = v("--muted");
  Chart.defaults.borderColor = v("--line");
  var common = { responsive: true, maintainAspectRatio: false, plugins: { legend: { position: "bottom" } } };
  new Chart(document.getElementById("chart-runs"), {
    type: "bar",
    data: { labels: data.days, datasets: [
      { label: "shipped", data: data.outcomes.shipped, backgroundColor: v("--good") },
      { label: "abandoned", data: data.outcomes.abandoned, backgroundColor: v("--warn") },
      { label: "reverted", data: data.outcomes.reverted, backgroundColor: v("--bad") },
      { label: "open", data: data.outcomes.open, backgroundColor: v("--idle") } ] },
    options: Object.assign({}, common, { scales: { x: { stacked: true }, y: { stacked: true, ticks: { precision: 0 } } } })
  });
  new Chart(document.getElementById("chart-themes"), {
    type: "bar",
    data: { labels: data.themes.map(function (t) { return t.name; }), datasets: [
      { label: "better", data: data.themes.map(function (t) { return t.better; }), backgroundColor: v("--good") },
      { label: "same", data: data.themes.map(function (t) { return t.same; }), backgroundColor: v("--idle") },
      { label: "worse", data: data.themes.map(function (t) { return t.worse; }), backgroundColor: v("--bad") } ] },
    options: Object.assign({}, common, { indexAxis: "y", scales: { x: { stacked: true, ticks: { precision: 0 } }, y: { stacked: true } } })
  });
  var i = data.ideas;
  new Chart(document.getElementById("chart-ideas"), {
    type: "bar",
    data: { labels: ["raw", "cut", "applied"],
      datasets: [{ label: "ideas", data: [i.raw, i.cut, i.applied],
        backgroundColor: [v("--accent"), v("--idle"), v("--good")] }] },
    options: Object.assign({}, common, { indexAxis: "y", plugins: { legend: { display: false } },
      scales: { x: { ticks: { precision: 0 } } } })
  });
  new Chart(document.getElementById("chart-decided"), {
    type: "doughnut",
    data: { labels: ["a person", "EBI"], datasets: [{ data: [data.decided.person, data.decided.ebi],
      backgroundColor: [v("--accent"), v("--idle")], borderColor: v("--panel") }] },
    options: common
  });
})();
</script>
</body>
</html>
"""


def render_dashboard(records, rep, charts=False):
    data = dashboard_data(records, rep)
    d, i, u = rep["decided"], rep["ideas"], rep["undone"]
    kpis = [
        ("Runs", rep["runs"]),
        ("Rounds", rep["rounds"]),
        ("Avg rounds per run", "n/a" if rep["avg_rounds_per_run"] is None else rep["avg_rounds_per_run"]),
        ("Judged better by others", rep["round_outcomes"]["outside_better"]),
        ("Judged worse by others", rep["round_outcomes"]["regressions"]),
        ("Rounds undone later", u["rounds"]),
    ]
    kpi_html = "".join("<div class=\"kpi\"><span class=\"muted\">%s</span><b>%s</b></div>" % (esc(k), esc(v))
                       for k, v in kpis)
    t_runs = table("table-runs", ["Day", "Shipped", "Abandoned", "Reverted", "Open"],
                   [[d] + [data["outcomes"][o][i] for o in ("shipped", "abandoned", "reverted", "open")]
                    for i, d in enumerate(data["days"])])
    t_themes = table("table-themes", ["Theme", "Rounds", "Better", "Same", "Worse"],
                     [[t["name"], t["rounds"], t["better"], t["same"], t["worse"]] for t in data["themes"]])
    t_ideas = table("table-ideas", ["Stage", "Ideas"], [[k, i[k]] for k in ("raw", "cut", "applied")])
    t_decided = table("table-decided", ["Decided by", "Rounds"],
                      [["a person", d["person"]], ["EBI", d["ebi"]], ["not recorded", d["not_recorded"]],
                       ["person changed the recommendation",
                        "%d of %d" % (d["overrides"], d["person_rounds_with_recommendation"])]])
    rows = []
    for run in reversed(data["timeline"]):
        chips = []
        for r in run["rounds"]:
            delta = "" if r["delta"] is None else " %+g" % r["delta"]
            who = "" if not r["picked_by"] else " (%s)" % r["picked_by"]
            chips.append("<span class=\"chip%s\" title=\"%s\">R%s %s%s%s</span>" % (
                " change" if r["decision"] == "change" else "", esc(r["decision"]),
                esc(r["round"]), esc(r["theme"]), esc(delta), esc(who)))
        rating = "" if run["rating"] is None else ", rated %s of 5" % esc(run["rating"])
        rows.append("<div class=\"run\"><div><code>%s</code><br><span class=\"tag %s\">%s</span> "
                    "<span class=\"muted\">%s, %s, %s%s</span></div><div class=\"chips\">%s</div></div>" % (
                        esc(run["run_id"]), esc(run["outcome"]), esc(run["outcome"]), esc(run["date"]),
                        esc(run["artifact_type"]), esc(run["mode"]), rating,
                        "".join(chips) or "<span class=\"muted\">no rounds recorded</span>"))
    window = "all time" if rep["since_days"] is None else "last %s days" % rep["since_days"]
    subtitle = "%s, generated %s. Titles only, never artifact text." % (window, rep["generated"])
    empty = "" if rep["runs"] else "<p class=\"card\">No runs recorded yet. Start 1 with <code>ebi-ledger.py start</code>.</p>"
    payload = json.dumps(data, ensure_ascii=False, sort_keys=True)
    payload = payload.replace("&", "\\u0026").replace("<", "\\u003c").replace(">", "\\u003e")
    # Chart.js comes from the internet, so it is only added when asked for.
    # Without it the page hides the charts and opens the tables.
    chart_tag = ""
    if charts:
        chart_tag = '<script src="%s" crossorigin="anonymous" referrerpolicy="no-referrer"></script>' % CHART_JS_URL
    out = DASHBOARD_TEMPLATE
    for key, val in (("__SUBTITLE__", esc(subtitle)), ("__KPIS__", kpi_html), ("__EMPTY__", empty),
                     ("__T_RUNS__", t_runs), ("__T_THEMES__", t_themes), ("__T_IDEAS__", t_ideas),
                     ("__T_DECIDED__", t_decided), ("__TIMELINE__", "".join(rows)),
                     ("__CHARTJS__", chart_tag), ("__DATA__", payload)):
        out = out.replace(key, val)
    return out


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def logging_off():
    """Off unless the person turned it on. Anything unreadable counts as off."""
    choice = os.environ.get("EBI_LOG", "").strip().lower()
    if not choice:
        try:
            with open(os.path.expanduser(PROFILE), "r", encoding="utf-8") as fh:
                profile = json.load(fh)
            choice = profile.get("run_log") if isinstance(profile, dict) else None
        except (OSError, ValueError):
            choice = None
    if choice == "on":
        return False
    sys.stderr.write("ebi-ledger: the run log is off, nothing written "
                     "(EBI_LOG=on or \"run_log\": \"on\" in %s turns it on)\n" % PROFILE)
    return True


def cmd_start(args):
    if logging_off():
        return 0
    path = ledger_path(args.ledger)
    now = now_utc()
    rec = locked_append(path, lambda records: make_start(args, now, records))
    print(rec["run_id"])
    return 0


def _read_json_arg(path):
    try:
        if path == "-":
            raw = sys.stdin.read()
        else:
            with open(path, "r", encoding="utf-8") as fh:
                raw = fh.read()
        return json.loads(raw)
    except (OSError, ValueError) as exc:
        raise LedgerError("cannot read round data: %s" % exc)


def cmd_round(args):
    if logging_off():
        return 0
    path = ledger_path(args.ledger)
    if args.from_card:
        card = _read_json_arg(args.from_card)
        own = card.get("run_id") if isinstance(card, dict) else None
        if own not in (None, args.run, PLACEHOLDER_RUN):
            raise LedgerError("the card's run_id %r is another run, not %r" % (str(own), args.run))
        data = card_to_round(card, args.picked or ())
        # The card's own run_id is display only (round-display.md renders it
        # for a human to read); the ledger record's run_id is always --run.
        data["run_id"] = args.run
    else:
        if args.picked:
            raise LedgerError("--picked goes with --from-card; with --data, list the ids in \"picked\"")
        data = _read_json_arg(args.data)
        if not isinstance(data, dict):
            raise LedgerError("round data must be a JSON object")
    if args.picked_by and data.get("picked"):
        data["picked_by"] = args.picked_by
    flags = (args.outcome, args.outcome_by, args.outcome_note)
    if any(f is not None for f in flags):
        data["outcome"], data["outcome_by"], data["outcome_note"] = [
            old if f is None else f for f, old in zip(flags, outcome_fields(data))]
    now = now_utc()
    rec = locked_append(path, lambda records: make_round(data, args.run, records, now))
    print("recorded round %d for %s" % (rec["round"], rec["run_id"]))
    return 0


def cmd_outcome(args):
    if logging_off():
        return 0
    path = ledger_path(args.ledger)
    now = now_utc()
    rec = locked_append(path, lambda records: make_later_outcome(args, records, now))
    print("outcome for round %d of %s: %s by %s" % (
        rec["round"], rec["run_id"], rec["outcome"]["result"], rec["outcome"]["by"]))
    return 0


def cmd_end(args):
    if logging_off():
        return 0
    path = ledger_path(args.ledger)
    now = now_utc()
    rec = locked_append(path, lambda records: make_end(args, records, now))
    print("ended %s: %s" % (rec["run_id"], rec["outcome"]))
    return 0


def cmd_report(args):
    records, _ = read_records(ledger_path(args.ledger))
    rep = compute_report(records, args.since)
    print(json.dumps(rep, indent=2, sort_keys=True) if args.json else format_report(rep))
    return 0


def cmd_dashboard(args):
    ledger = ledger_path(args.ledger)
    records, _ = read_records(ledger)
    rep = compute_report(records, args.since)
    out = os.path.abspath(os.path.expanduser(args.out))
    if os.path.realpath(out) == os.path.realpath(ledger) or (
            os.path.exists(out) and os.path.exists(ledger) and os.path.samefile(out, ledger)):
        raise LedgerError("--out is the run log itself; name another file")
    page = render_dashboard(records, rep, args.charts)
    parent = os.path.dirname(out)
    if parent:
        os.makedirs(parent, mode=0o700, exist_ok=True)
    keep_ebi_private(out)
    fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.fchmod(fd, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(page)
    print(out)
    return 0


def cmd_lessons(args):
    records, _ = read_records(ledger_path(args.ledger))
    rep = compute_report(records, args.since)
    lessons = compute_lessons(rep, min_judged=args.min_judged, min_worse=args.min_worse,
                              override_threshold=args.override_rate, min_rounds=args.min_rounds)
    if args.json:
        print(json.dumps({"runs": rep["runs"], "rounds": rep["rounds"], "lessons": lessons},
                         indent=2, sort_keys=True))
    else:
        print(format_lessons(lessons, rep))
    return 0


def positive_int(text):
    val = int(text)
    if val < 1:
        raise argparse.ArgumentTypeError("must be 1 or more")
    return val


def build_parser():
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--ledger", help="ledger path (default: $EBI_LEDGER or ~/.ebi/ledger.jsonl)")
    parser = argparse.ArgumentParser(prog="ebi-ledger.py", description="EBI run ledger")
    sub = parser.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("start", parents=[common], help="record a run start and print its run_id")
    s.add_argument("--prompt-type")
    s.add_argument("--artifact-type")
    s.add_argument("--mode", default="quick", help="quick (default), standard, deep, exact or ideation")
    s.add_argument("--steering", help="autopilot, checkpoints or co-pilot")
    s.add_argument("--surface", help="for example cli, desktop, mobile, workflow")
    s.add_argument("--project", help="project name; only the basename is kept (default: cwd basename)")
    s.add_argument("--routing", help="short routing summary, for example builder+1 critic")
    s.set_defaults(func=cmd_start)

    r = sub.add_parser("round", parents=[common], help="record 1 round from a ROUND JSON file")
    r.add_argument("--run", required=True)
    src = r.add_mutually_exclusive_group(required=True)
    src.add_argument("--data", help="path to ledger ROUND JSON (see the round schema), or - for stdin")
    src.add_argument("--from-card", dest="from_card",
                     help="path to a round-display.md ROUND JSON card, or - for stdin; "
                          "converted to the ledger schema before validation")
    r.add_argument("--picked", nargs="+", metavar="ID",
                   help="with --from-card: ids picked but not applied (applied ids always count)")
    r.add_argument("--picked-by", dest="picked_by", choices=PICKERS,
                   help="human or auto; required when the converted picked list is not empty")
    r.add_argument("--outcome", choices=ROUND_RESULTS, help="was the result better (default: unknown)")
    r.add_argument("--outcome-by", dest="outcome_by", choices=ROUND_JUDGES,
                   help="who judged; required unless the outcome is unknown; author never counts as outside")
    r.add_argument("--outcome-note", dest="outcome_note", help="short note, never artifact text")
    r.set_defaults(func=cmd_round)

    o = sub.add_parser("outcome", parents=[common], help="record a later outcome for a round")
    o.add_argument("--run", required=True)
    o.add_argument("--round", required=True, type=positive_int)
    o.add_argument("--result", required=True, choices=ROUND_RESULTS)
    o.add_argument("--by", required=True, choices=ROUND_JUDGES)
    o.add_argument("--note")
    o.add_argument("--undone", action="store_true", help="the person undid this round's change")
    o.set_defaults(func=cmd_outcome)

    e = sub.add_parser("end", parents=[common], help="record a run outcome")
    e.add_argument("--run", required=True)
    e.add_argument("--outcome", required=True, choices=OUTCOMES)
    e.add_argument("--rating", type=int)
    e.add_argument("--note")
    e.set_defaults(func=cmd_end)

    rp = sub.add_parser("report", parents=[common], help="aggregate metrics")
    rp.add_argument("--since", type=positive_int, help="only runs started in the last N days")
    rp.add_argument("--json", action="store_true")
    rp.set_defaults(func=cmd_report)

    d = sub.add_parser("dashboard", parents=[common], help="write a self-contained HTML dashboard")
    d.add_argument("--out", default=DEFAULT_DASHBOARD)
    d.add_argument("--since", type=positive_int)
    d.add_argument("--charts", action="store_true",
                   help="add charts; the page then loads Chart.js from the internet (cdnjs)")
    d.set_defaults(func=cmd_dashboard)

    l = sub.add_parser("lessons", parents=[common], help="candidate lessons from results judged by others")
    l.add_argument("--since", type=positive_int)
    l.add_argument("--json", action="store_true")
    l.add_argument("--min-judged", type=positive_int, default=5)
    l.add_argument("--min-worse", type=positive_int, default=3)
    l.add_argument("--min-rounds", type=positive_int, default=5)
    l.add_argument("--override-rate", type=float, default=0.5)
    l.set_defaults(func=cmd_lessons)
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except LedgerError as exc:
        # Every error message goes through redact() at this single sink, so a
        # caller-supplied string echoed into any LedgerError (run ids, candidate
        # ids, file read errors) cannot surface a credential on stderr.
        sys.stderr.write("ebi-ledger: %s\n" % redact(str(exc)))
        return 2


if __name__ == "__main__":
    sys.exit(main())
