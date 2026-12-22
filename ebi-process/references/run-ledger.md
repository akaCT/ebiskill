# EBI run log

The run log is a small local record of EBI runs: how each started, what each round did, how it ended, and later whether someone else judged the result better, the same or worse. EBI learns only from those outside judgments. An edit that was applied is not counted as a success.

Tool: `scripts/ebi-ledger.py` (Python standard library only, macOS and Linux). Paths are inside this skill's folder.

**It is off until the person turns it on.** When they ask to keep a log, add `"run_log": "on"` to `~/.ebi/profile.json`, keeping what is already there, and tell them where the log lives. Setting the environment variable `EBI_LOG=on` does the same for 1 shell. To stop, set it to `"off"`; `EBI_LOG=off` always wins. While it is off, no run is recorded. `report` and `lessons` still read old records, and `dashboard` still writes its page when asked.

## Where the log lives

| Precedence | Source |
|---|---|
| 1 | `--ledger PATH` on the command |
| 2 | `EBI_LEDGER` environment variable |
| 3 | `~/.ebi/ledger.jsonl` (default, whichever agent you use; a new folder gets mode 700, a new file mode 600) |

The file is append-only JSON Lines. Every write takes an exclusive `fcntl` lock, validates against the current file contents under that lock, appends 1 line with a single write, and calls `fsync`. Concurrent writers (2 terminals, a workflow and a human) never interleave or lose a line. Malformed lines are skipped on read with a warning to stderr; nothing ever rewrites or truncates the file.

## A whole run, start to finish

Run these from the skill's folder. They use a throwaway log in a temporary folder (`--ledger "$TMP/ledger.jsonl"`), so your real log is not touched; leave `--ledger` out for a real run. Pass `--project` with the name of the work's project: without it the log takes the current folder's name, which here would be the skill's own.

```bash
export EBI_LOG=on   # for this shell only; "run_log": "on" in the profile does the same
TMP=$(mktemp -d)    # a private folder for this run
LOG="$TMP/ledger.jsonl"
RUN=$(python3 scripts/ebi-ledger.py start --ledger "$LOG" --prompt-type explicit-ebi --artifact-type copy --mode quick --project volunteer-email)
cat > "$TMP/card.json" <<'CARD'
{"run_id": "ebi-example", "round": 1, "theme": "Can a new volunteer act on it", "working": [],
 "candidates": [{"id": "1", "title": "Move the sign-up link up", "why": "Line 14", "impact": "high",
                 "evidence": "checked", "effort": "quick", "status": "applied"}],
 "verification": {"check": "Opened both links", "result": "pass"},
 "decision": "Moved the link.", "next_options": []}
CARD
python3 scripts/ebi-ledger.py round --ledger "$LOG" --run "$RUN" --from-card "$TMP/card.json" --picked-by auto
python3 scripts/ebi-ledger.py outcome --ledger "$LOG" --run "$RUN" --round 1 --result better --by person
python3 scripts/ebi-ledger.py end --ledger "$LOG" --run "$RUN" --outcome shipped
python3 scripts/ebi-ledger.py report --ledger "$LOG"
python3 scripts/ebi-ledger.py lessons --ledger "$LOG"
python3 scripts/ebi-ledger.py dashboard --ledger "$LOG" --out "$TMP/dashboard.html"
rm -rf "$TMP"
```

## When to call each command

| Moment | Command |
|---|---|
| Before round 1 | `python3 scripts/ebi-ledger.py start --artifact-type copy --mode quick --project volunteer-email` prints the run id; keep it for the run |
| After each round's check, including a no-change round | `python3 scripts/ebi-ledger.py round --run "$RUN" --data round.json` (or `--data -` for stdin, or `--from-card card.json --picked-by auto`) |
| A check, a fresh reader or a person says better, same or worse, now or weeks later | `python3 scripts/ebi-ledger.py outcome --run "$RUN" --round 1 --result better --by person` (add `--note` or `--undone`) |
| The run finishes, is abandoned or is reverted | `python3 scripts/ebi-ledger.py end --run "$RUN" --outcome shipped` (or `abandoned`, `reverted`; add `--rating 4`) |
| "How is EBI doing?" | `python3 scripts/ebi-ledger.py report --since 30` |
| On request | `python3 scripts/ebi-ledger.py dashboard` writes `~/.ebi/dashboard.html`, replacing the last one (add `--charts`) |
| On request | `python3 scripts/ebi-ledger.py lessons` |

A failed log call never blocks or changes a round.

Use `--undone` when the person undoes a change. Use `--by author` for your own opinion: it is stored and never counts as an outside judgment.

## Logging a round from the card

`--from-card` takes the same JSON the round card is drawn from (see [rounds.md](rounds.md)). Log the card **after** the check: mark each applied idea `applied` and fill in the check. A card whose check has not run and with nothing applied is refused. Its `run_id` must be this run's id or the placeholder `ebi-example`.

Only applied ideas are recorded as picked. Name any other id the person picked with `--picked 2 3`. When anything was applied or named, also pass `--picked-by human` (a person chose) or `--picked-by auto` (EBI chose). Scores are stored only when the card names its `score_rubric`. The card's `decision` sentence is not stored.

## Record schema (version 1)

Every record carries `v` (schema version), `type`, `run_id`, and `ts` (UTC, ISO 8601). Unknown keys in input are dropped.

### start

| Field | Meaning | Cap |
|---|---|---|
| `prompt_type` | What kind of ask triggered EBI, for example `explicit-ebi`, `quality-gate`, `orchestrated` | 60 chars |
| `artifact_type` | What is being improved, for example `code`, `copy`, `plan`, `design`, `research` | 60 chars |
| `mode` | Quick, Standard, Deep, Exact N, Ideation (stored lowercase; default `quick`) | 60 chars |
| `steering` | `autopilot`, `checkpoints` or `co-pilot`, as defined in [rounds.md](rounds.md) | 60 chars |
| `surface` | Where it ran, for example `cli`, `desktop`, `mobile`, `workflow` | 60 chars |
| `project` | Folder name of the work's project, from `--project` (default: the current folder's name) | 60 chars |
| `routing` | Short note on who did what, for example `1 maker, 1 reviewer` | 280 chars |

### round

The log's round shape is different from the card shape. Here the applied and picked ids are lists, and `decision` is `change` or `no-change`. Write this object to a file (or stdin) and pass it with `--data`:

```json
{
  "round": 1,
  "theme": "correct facts",
  "candidates": [
    {"id": "c1", "title": "Handle an empty file", "impact": "high", "evidence": "checked", "effort": "quick", "status": "applied"},
    {"id": "c2", "title": "Rename a helper", "impact": "low", "evidence": "argued", "effort": "quick",
     "status": "cut", "cut_reason": "churn with no gain"}
  ],
  "picked": ["c1"],
  "picked_by": "auto",
  "applied": ["c1"],
  "verification": {"check": "test suite", "result": "pass"},
  "decision": "change",
  "outcome": "better",
  "outcome_by": "check"
}
```

| Field | Rule |
|---|---|
| `run_id` | Optional in the file; when present it must equal `--run` |
| `round` | Integer of 1 or more, unique within the run |
| `theme` | Required, 60 chars |
| `depth_rung` | Optional, for example Surface, Structure, Craft, Resonance |
| `lens` | A string or a list of strings; stored as a list |
| `candidates[]` | `id` (required, unique in the round), `title` (cut to 120 chars), `impact`, `evidence` and `effort` (values in [rounds.md](rounds.md)), optional `score` (number), `status` (`proposed`, `shortlisted`, `picked`, `applied`, `cut`, `deferred`, `rejected`), `cut_reason` (160 chars), optional `lens` that overrides the round lens for that candidate |
| `funnel` | Optional counts for `proposed` (raw ideas), `cut`, `shortlisted`, `picked`, `applied`, `verified`; counted from the candidates when absent |
| `recommended` | Optional ids EBI recommended; needed to measure human overrides |
| `picked`, `applied` | Candidate ids; every id must exist in `candidates` |
| `picked_by` | `human` or `auto`; required when `picked` is not empty |
| `verification` | `check` (160 chars) and `result` (`pass`, `fail`, `partial`, `not_run`, `skipped`, `unverified`) |
| `decision` | `change` (at least 1 applied id) or `no-change` (no applied ids) |
| `score_before`, `score_after` | Numbers or null, only from a named test or checklist |
| `outcome`, `outcome_by`, `outcome_note` | Optional: `better`, `same`, `worse` or `unknown`, and who judged: `check`, `blind-readers`, `person` or `author` |

A round is rejected (exit 2, nothing written) when the run was never started, has already ended, already has that round number, or the data breaks a rule above.

### end

`outcome` (`shipped`, `abandoned`, `reverted`), optional `rating` (1 to 5, the human's rating of the run), optional `note` (280 chars). A run can end only once.

## Privacy

- The log never stores the text of your work. It keeps only the fields above and drops the rest. Idea titles, themes, check names and notes are stored as written, so keep your work's wording out of them.
- Every stored string and error message passes through a redactor for a few common key shapes (`sk-` keys, GitHub and Slack tokens, AWS key ids, bearer and basic auth values, long hex strings). It misses many other shapes, including most passwords and private keys, so never put a secret into any field.
- `project` keeps only a folder name, never a full path.
- The log stays on your machine and no command sends it anywhere. A dashboard made with `--charts` loads Chart.js from cdnjs when you open it; the data stays in the page.

## What the report shows

- Runs by work type, request type and mode, and how they ended.
- Ideas: raw, cut and applied, counted 1 way everywhere.
- Who decided: a person, EBI on its own, or not recorded, and how often a person changed the recommendation.
- Undone later: rounds marked `--undone` and runs that ended `reverted`.
- Results from others: better, same and worse, per theme and per lens. A round with several lenses counts once under each.
- Score changes, when a named test or checklist gave scores.
- `--since DAYS` keeps only runs started in that window.

## Dashboard

`dashboard` writes 1 page with headline numbers, tables and a timeline of rounds. It holds counts, themes, work types, modes and outcomes, and leaves out project names, idea titles, check names and notes. It replaces a file of the same name (it refuses the log itself), and only its owner can read it. It loads nothing from the internet. Add `--charts` for charts; the page then loads Chart.js from cdnjs, and if that fails it shows the tables.

## Lessons

`lessons` uses only rounds judged by someone other than the author. It changes nothing; you decide what to do.

| Kind | Appears when (default) | Flag |
|---|---|---|
| `made-worse` | A theme or lens was judged worse 3 or more times | `--min-worse 3` |
| `never-better` | A theme or lens was judged 5 or more times and never better | `--min-judged 5` |
| `human-override` | A person changed the recommendation in 50% or more of 5 or more rounds judged by someone other than the author | `--min-rounds 5 --override-rate 0.5` |

Themes and lenses are free text, so a lesson needs the same words each time.
