# Round display: the renderer's contract

This file is for the agent that draws round cards. `scripts/ebi-render.py` (Python standard library only) renders them. Paths are inside this skill's folder.

Steering styles, ratings and what a card shows are defined in [rounds.md](rounds.md). Round limits are in `SKILL.md`. This file covers the data and the commands.

## When to show

| Moment | Show | Steering form |
|---|---|---|
| Before anything changes, only when `should-ask` says ask | Card with statuses `proposed`, `picked`, `wildcard`, `cut` | Yes, then wait |
| After each round's check | Card with `applied` and `cut` rows plus the check result | No |
| End of a run with 2 or more rounds, or on request | Final board | No |

- A 1-round run shows a card only when the person asks for one or `should-ask` says ask. Use `card --compact` for a short one (top 3 ideas).
- An exact number of rounds runs them all.
- Keep explanations in the chat reply, outside the widget. The widget holds only the card.
- Ask for the ideas, the cut reasons and "why you chose this, in 3 sentences". Never ask a model to show its internal reasoning.

## Surface detection (in this order)

1. **A tool whose name ends in `show_widget` is available** (for example `mcp__visualize__show_widget`). Call its companion `read_me` once, silently, before the first widget of the session. Render `card --format widget` and pass the output as `widget_code`. For a steering moment, render `form` (widget) as a second widget. Card buttons call `sendPrompt`, so a click arrives as the user's next message.
2. **Else `AskUserQuestion` is available** (Claude Code CLI). Print `card --format markdown` in the reply. Only when steering requires a pick, call AskUserQuestion with the JSON from `form --format askuser` (the apply question is multiSelect when more than 1 idea is open; at most 4 options per question). Preview content is optional.
3. **Else** print `card --format markdown` and, at a steering moment, `form --format markdown`, which ends in a numbered reply prompt (`apply 1, 2`, `next A`, `stop`).

Detect by the tools actually present in the session, never by guessing the platform. If the widget call fails, fall back to step 2 or 3 in the same turn.

## should-ask

`python3 scripts/ebi-render.py should-ask --data "$TMP/round.json"` applies the steering rules in [rounds.md](rounds.md) and returns `{"ask": bool, "steering": ..., "reasons": [...]}`. Follow it. `irreversible: true` asks in every style. Otherwise Autopilot never asks, Co-pilot always asks and a `fork` field always asks in Checkpoints. With no `steering` field, a run with `mode` `quick` or `rounds_planned` 1 is Autopilot and any other is Checkpoints. It also asks for a next option whose `depth_rung` is Provocation or Transformation, such a round with ideas still open, or 2 of the top 4 ideas naming each other in `conflicts_with`; for these, with at most 1 open idea and at most 1 next option it does not ask. After the last planned round (`rounds_planned`), no next-round choice is shown.

The person can change the style at any time. Record the new one in the next round's `steering` field.

### Reading the answer

- A card button sends plain text: `Apply 1, 2 and 4`, `Go deeper: round 3`, `Stop here and show the EBI scoreboard`.
- A marked call is the first question: `Your call: go`, `no` or `stop` (`yes` counts as go). After `no`, leave that step undone. When the call is a choice between things, such as 2 names, put them in words in your message and let the person answer in theirs.
- A submitted widget form arrives as 1 line: `Round 2 details`, a separator, then `Label: value` pairs such as `Apply: 1, 2, 4`, `Next round: A`, `Steering: checkpoints`, `Notes: ...`. Values are the `data-value` ids. A skipped form means proceed with the recommendation, except for a step that can't be undone: do that only after a clear yes.
- Map `Other` text in `Next round` to a new theme for the next round and record it in `decision`.

## ROUND JSON contract

1 object per round, written by the conductor from what the round really produced. The renderer validates it and exits 2 with a precise message on any violation.

| Field | Type | Rule |
|---|---|---|
| `run_id` | string | Same for every round of the run |
| `round` | integer | 1-based |
| `rounds_planned` | integer, optional | For Exact N or a stated plan; at least `round` |
| `mode`, `steering` | string, optional | `steering` is `autopilot`, `checkpoints`, or `co-pilot` |
| `fork` | string, optional | Set only at a real fork (a taste call on brand, visual, copy or naming, or an irreversible step, which also needs `irreversible`): 1 sentence naming it, printed on the card and asked first |
| `irreversible` | boolean, optional | `true` when a step can't be undone: every style asks, Autopilot included |
| `theme` | string | The round's 1 named theme |
| `depth_rung` | string or null | Surface, Structure, Craft, Resonance, Innovation, Synthesis, Provocation, Transformation |
| `lens` | string or null | From `references/lens-libraries.md` or the person |
| `working[]` | strings | What already works, each ending in `(checked)` or `(judged)` |
| `candidates[]` | objects | Every idea, kept or cut: `id` (short string), `title`, `why` (the evidence), `impact`, `evidence` and `effort` (values in [rounds.md](rounds.md)), `status` (`proposed`, `picked`, `applied`, `cut`, `wildcard`), `cut_reason` (required exactly when `status` is `cut`), `test` (required for a high-impact hunch that is `proposed`, `picked` or `wildcard`), optional `conflicts_with[]` ids |
| `scores_by_round[]` | objects, optional | `round`, `baseline`, `best` (0 to 100), ascending, never past the current round |
| `score_rubric` | string | Required when `scores_by_round` is non-empty: names the measurable rubric |
| `verification` | object | `check` (what ran), `result` (`pass`, `fail`, `partial`, `not_run`), optional `detail` |
| `decision` | string | What was chosen and why, in at most 3 sentences |
| `next_options[]` | objects | `id`, `title`, `why`, optional `kind` (`deeper`, `wider`, `wildcard`, `polish`, `stop`), optional `depth_rung` |

Honesty rules:

- The idea counts on the card come from the `candidates` list, so every cut idea is listed with its reason.
- `scores_by_round` comes only from a named test or checklist that can be run again. With none, leave it out: the card hides the score. Never invent a score.
- `verification.result` is `not_run` until the check has run.
- A `wildcard` is a bold idea labeled as unproven.

## RUN JSON contract

| Field | Type | Rule |
|---|---|---|
| `run_id` | string | Matches every round |
| `artifact` | string | What was improved |
| `mode` | string | The EBI mode that ran |
| `steering` | string, optional | Final steering level |
| `rounds[]` | ROUND objects | Final state of each round, numbered 1 to N in order |
| `scores_by_round[]`, `score_rubric` | optional | Run-level override; otherwise the last round's are used |
| `outcome` | object, optional | `summary`, optional `stop_reason`: `clean`, `diminishing`, `going in circles`, `limit reached`, or a short phrase of your own |

## Commands

```bash
python3 scripts/ebi-render.py card --data "$TMP/round.json" --format widget      # or markdown; --compact for Quick
python3 scripts/ebi-render.py form --data "$TMP/round.json" --format widget      # or askuser, markdown
python3 scripts/ebi-render.py should-ask --data "$TMP/round.json"               # optional --steering co-pilot
python3 scripts/ebi-render.py scoreboard --data "$TMP/run.json" --format widget  # or markdown; --chart loads Chart.js
python3 scripts/ebi-render.py examples --fixtures DIR --out DIR          # DIR holds round-2.json and run.json
```


`TMP` is a private temporary folder. Write the JSON into it (`TMP=$(mktemp -d)`) and delete the folder at the end of the run. Without Python 3, write the card as a markdown table by hand. Exit codes: 0 ok, 2 invalid input, 3 over the size budget.

## Output guarantees

- Widget output is a static HTML fragment (no DOCTYPE, html, head, or body) so it streams visibly. Style is a short block of `ebi-` classes plus inline styles, CSS variables only, so light and dark mode both work.
- The card uses `sendPrompt` buttons. The form is a pure Elicitation form with the canonical header icon byte-for-byte, `data-value` on every option, and no script or onclick. The only `<script>` the renderer can emit is the Chart.js line chart in the scoreboard. It needs `--chart` and 2 or more scored rounds, and it loads Chart.js from cdnjs.
- All user text is HTML escaped (JSON-encoded inside `sendPrompt` arguments), and markdown output escapes table pipes and angle brackets.
- Em and en dash characters in the data are normalized to a comma or hyphen before output.
- Size budget: card and form under 12 KB, scoreboard under 24 KB. Over budget exits 3 with advice: shorten `why` text, use `--compact`, or use markdown.

