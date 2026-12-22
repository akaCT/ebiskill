# Changelog

All notable changes to EBI (Even Better If). The version lives in 4 places that must always match: `VERSION`, the `version` field in `ebi-process/SKILL.md`, the `version` field in `.claude-plugin/plugin.json` and the badge in the README.

## 2.0.0 (December 22, 2026)

**Someone else looks at your work before you change it.**

### Why

We tested EBI against a plain "improve this". A longer version we used before this release did not do better. An outside review by another company's model, followed by a short request to fix what holds up, did: on 8 tasks about finding and fixing faults that no version had seen, it came out better on 3 and worse on 0, at about 2.2 times the cost. It is a small, promising result. Ideas, taste and writing are untested. The README says who did the work, how it was graded and what was not part of the test.

### Changed

- The skill is now 1 short page: say who the work is for, get an outside review of the untouched work, improve it with the notes, prove it, and stop.
- 1 round is the default. Standard goes up to 3, Deep up to 5, and an exact number you ask for is honored. Another round needs something new from outside.
- Review notes need a quoted line or exact place and are marked confirmed, rejected or can't tell. Of the notes, only confirmed ones are acted on. EBI may also fix things it finds itself.
- EBI asks before your work goes to another company's service, naming the service and the files, once per project and again for a different service. A no is recorded too.
- "make it better" and "improve this" start EBI. Say "no review" to skip it.
- Each round is compared with the original and with the last version.
- A score needs a named check. With none, there is no score.
- Ideas are ranked by impact, then evidence. Effort is shown and does not change the order. A big idea with no proof is offered as a cheap test. The 0 to 100 idea score is gone.
- Checkpoints now asks only at a real fork, and always at a marked one. Co-pilot always asks. Rounds, cards and steering are in `references/rounds.md`, read only when you want them.
- Orchestrated Mode is now 5 plain lines about who reviews, who fixes and who decides.
- Every cut idea is listed with its reason.
- No next-round button appears after the last planned round. The final board says why the run stopped in a sentence.
- The run log is off until you turn it on. It records who judged a result (a check, a fresh reader, a person or the author), who decided and what was undone later. Its lessons and its "judged better" total use only judgments by someone other than the author. A card is logged after its check, and a run with no mode named is Quick.
- Everything EBI remembers is in `~/.ebi/`.
- Charts load from the internet only if you ask (`--chart`, `--charts`).

### Added

- 1 command runs every check, and it runs on every pull request.
- The README lists every file EBI writes and everything it loads from the network, and what you need to run EBI.

### Removed

- Since the beta: the idea quotas, the forced breakthrough, the line of cheering between rounds, the first-run welcome and "what's new" line, the "use proactively" and "iterate on this" triggers, the list of thinking tools, the separate checklists for each kind of work, and the old behavior cases that no longer matched the skill.

### Planned for 2.1

2 ideas from a contributor are not in 2.0:

- [#1](https://github.com/akaCT/ebiskill/issues/1): a blind reader compares the old and new versions, and a tie keeps the old one.
- [#2](https://github.com/akaCT/ebiskill/issues/2): each miss becomes a saved check, so the next session starts where the last one ended.

### The beta (September 26, 2026)

2.0.0-beta was never released on its own. From it, 2.0.0 keeps the Claude Code plugin and marketplace install, the `VERSION` file and this changelog, the round card and final board, the 3 steering styles, and the optional local run log.

## 1.1 (2026-07-02)

- Lens libraries moved to `ebi-process/references/lens-libraries.md`.
- DONE MEANS / VERIFY / EVIDENCE per domain, a counted stop rule, Orchestrated Mode, and the rule that Quick mode never recurses.

## 1.0 (2026-06-07)

- First public release: North Star, What's Working, Even Better If, Propose, Implement, Recurse, and the Progressive Depth Ladder.
