"""The run log, run from a temporary home folder."""

import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "ebi-process" / "scripts" / "ebi-ledger.py"
CARD = ROOT / "tests" / "fixtures" / "round-2.json"
LEDGER_DOC = ROOT / "ebi-process" / "references" / "run-ledger.md"


class LedgerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = pathlib.Path(tmp.name)

    def ledger(self, *args, **extra):
        env = {k: v for k, v in os.environ.items() if k not in ("EBI_LEDGER", "EBI_LOG")}
        env["EBI_LOG"] = "on"
        env.update(extra, HOME=str(self.home))
        env = {k: v for k, v in env.items() if v is not None}
        return subprocess.run([sys.executable, str(SCRIPT)] + list(args), env=env,
                              cwd=str(self.home), capture_output=True, text=True)

    def run_log(self, *args, **extra):
        done = self.ledger(*args, **extra)
        self.assertEqual(done.returncode, 0, "%s: %s" % (args, done.stderr))
        return done.stdout.strip()

    def files(self):
        return sorted(str(p.relative_to(self.home)) for p in self.home.rglob("*") if p.is_file())

    def one_round(self, title=None):
        run_id = self.run_log("start", "--artifact-type", "copy")
        card = json.loads(CARD.read_text(encoding="utf-8"))
        if title:
            card["candidates"][0]["title"] = title
        card["candidates"][0]["status"] = "applied"
        data = self.home / "card.json"
        data.write_text(json.dumps(card), encoding="utf-8")
        self.run_log("round", "--run", run_id, "--from-card", str(data), "--picked-by", "human")
        data.unlink()
        return run_id

    def report(self):
        return json.loads(self.run_log("report", "--json"))

    def test_writes_only_under_the_ebi_folder(self):
        run_id = self.one_round()
        self.run_log("outcome", "--run", run_id, "--round", "2", "--result", "same", "--by", "check")
        self.run_log("end", "--run", run_id, "--outcome", "shipped")
        self.run_log("report")
        self.run_log("lessons")
        self.run_log("dashboard")
        self.assertEqual(self.files(), [".ebi/dashboard.html", ".ebi/ledger.jsonl"])

    def test_off_until_turned_on(self):
        self.run_log("start", EBI_LOG=None)
        self.assertEqual(self.files(), [])

    def test_profile_turns_it_on_and_the_environment_can_still_turn_it_off(self):
        folder = self.home / ".ebi"
        folder.mkdir()
        profile = folder / "profile.json"
        for text in ("not json", "[]", "{}", '{"run_log": "off"}', '{"run_log": true}'):
            profile.write_text(text, encoding="utf-8")
            self.run_log("start", EBI_LOG=None)
            self.assertEqual(self.files(), [".ebi/profile.json"], text)
        profile.write_text('{"run_log": "on"}', encoding="utf-8")
        self.run_log("start", EBI_LOG="off")
        self.assertEqual(self.files(), [".ebi/profile.json"])
        self.assertTrue(self.run_log("start", EBI_LOG=None))
        self.assertEqual(self.files(), [".ebi/ledger.jsonl", ".ebi/profile.json"])

    def test_outcomes_who_decided_and_undone(self):
        run_id = self.one_round()
        rep = self.report()
        self.assertEqual(rep["ideas"], {"raw": 4, "cut": 1, "applied": 1})
        self.assertEqual(rep["decided"]["person"], 1)
        self.assertEqual(rep["round_outcomes"]["outside_rounds"], 0, "applying an edit is not success")

        self.run_log("outcome", "--run", run_id, "--round", "2", "--result", "better", "--by", "author")
        self.assertEqual(self.report()["round_outcomes"]["outside_rounds"], 0)

        self.run_log("outcome", "--run", run_id, "--round", "2", "--result", "worse", "--by", "person",
                     "--undone")
        rep = self.report()
        self.assertEqual(rep["round_outcomes"]["regressions"], 1)
        self.assertEqual((rep["undone"]["rounds"], rep["undone"]["changes"]), (1, 1))

    def test_lessons_use_only_judgments_by_others(self):
        run_id = self.one_round()
        ask = ("lessons", "--json", "--min-judged", "1")
        self.assertEqual(json.loads(self.run_log(*ask))["lessons"], [])
        self.run_log("outcome", "--run", run_id, "--round", "2", "--result", "same", "--by", "person")
        kinds = [lesson["kind"] for lesson in json.loads(self.run_log(*ask))["lessons"]]
        self.assertEqual(kinds, ["never-better"])

    def test_keys_are_redacted(self):
        fake = "sk-" + "a1" * 12
        self.one_round(title="Use " + fake)
        stored = (self.home / ".ebi" / "ledger.jsonl").read_text(encoding="utf-8")
        self.assertNotIn(fake, stored)
        self.assertIn("<redacted>", stored)

    def test_dashboard_better_total_leaves_out_the_author(self):
        run_id = self.one_round()
        self.run_log("outcome", "--run", run_id, "--round", "2", "--result", "better", "--by", "author")
        self.run_log("dashboard")
        page = (self.home / ".ebi" / "dashboard.html").read_text(encoding="utf-8")
        self.assertIn('Judged better by others</span><b>0</b>', page)

    def rounds_stored(self):
        lines = (self.home / ".ebi" / "ledger.jsonl").read_text(encoding="utf-8").splitlines()
        return [rec for rec in map(json.loads, lines) if rec["type"] == "round"]

    def test_a_card_drawn_before_the_changes_is_refused(self):
        run_id = self.run_log("start")
        done = self.ledger("round", "--run", run_id, "--from-card", str(CARD), "--picked-by", "human")
        self.assertEqual(done.returncode, 2, done.stderr)
        self.assertIn("before the changes", done.stderr)
        self.assertEqual(self.rounds_stored(), [])

    def test_a_logged_card_stores_the_change_and_none_of_its_free_text_decision(self):
        self.one_round()
        stored = self.rounds_stored()[0]
        self.assertEqual((stored["decision"], stored["applied"], stored["note"]), ("change", ["1"], None))

    def test_the_picker_error_points_to_a_real_section(self):
        run_id = self.run_log("start")
        card = json.loads(CARD.read_text(encoding="utf-8"))
        card["candidates"][0]["status"] = "applied"
        data = self.home / "card.json"
        data.write_text(json.dumps(card), encoding="utf-8")
        done = self.ledger("round", "--run", run_id, "--from-card", str(data))
        section = re.search(r'run-ledger\.md, "([^"]+)"', done.stderr).group(1)
        self.assertIn("\n## " + section + "\n", LEDGER_DOC.read_text(encoding="utf-8"))

    def test_an_unnamed_run_is_quick(self):
        self.run_log("start")
        self.assertEqual(self.report()["by_mode"], {"quick": 1})

    def test_files_are_private_even_when_they_were_there(self):
        folder = self.home / ".ebi"
        folder.mkdir()
        folder.chmod(0o755)
        page = folder / "dashboard.html"
        page.write_text("old", encoding="utf-8")
        page.chmod(0o644)
        self.one_round()
        self.assertEqual(folder.stat().st_mode & 0o777, 0o700)
        folder.chmod(0o755)
        self.run_log("dashboard")
        self.assertEqual((folder.stat().st_mode & 0o777, page.stat().st_mode & 0o777), (0o700, 0o600))

    def test_the_documented_sequence_runs_from_an_empty_home(self):
        blocks = re.findall(r"```bash\n(.*?)```", LEDGER_DOC.read_text(encoding="utf-8"), re.S)
        env = {k: v for k, v in os.environ.items() if k not in ("EBI_LEDGER", "EBI_LOG", "TMPDIR")}
        env.update(HOME=str(self.home), TMPDIR=str(self.home), PYTHONDONTWRITEBYTECODE="1")
        # Keep the temporary folder long enough to look inside it.
        self.assertEqual(blocks[0].count('rm -rf "$TMP"'), 1)
        script = blocks[0].replace('rm -rf "$TMP"', 'echo "$TMP"')
        done = subprocess.run(["bash", "-euo", "pipefail", "-c", script], env=env, cwd=str(ROOT / "ebi-process"),
                              capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        tmp = pathlib.Path(done.stdout.strip().splitlines()[-1])
        self.addCleanup(shutil.rmtree, str(tmp), True)
        records = [json.loads(line) for line in (tmp / "ledger.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual([r["type"] for r in records], ["start", "round", "outcome", "end"])
        self.assertEqual((records[0]["project"], records[1]["decision"]), ("volunteer-email", "change"))
        self.assertTrue((tmp / "dashboard.html").exists())
        self.assertFalse((self.home / ".ebi").exists(), "the walkthrough must not touch the real log")

    def test_the_dashboard_never_writes_over_the_log(self):
        self.one_round()
        log = self.home / ".ebi" / "ledger.jsonl"
        before = log.read_bytes()
        (self.home / "soft.html").symlink_to(log)
        os.link(str(log), str(self.home / "hard.html"))
        for out in (log, self.home / "soft.html", self.home / "hard.html"):
            with self.subTest(out=out.name):
                done = self.ledger("dashboard", "--out", str(out))
                self.assertEqual(done.returncode, 2, done.stderr)
                self.assertEqual(log.read_bytes(), before)

    def log_card(self, run, *extra, **change):
        card = json.loads(CARD.read_text(encoding="utf-8"))
        card.update(change)
        data = self.home / "card.json"
        data.write_text(json.dumps(card), encoding="utf-8")
        return self.ledger("round", "--run", run, "--from-card", str(data), "--picked-by", "human", *extra)

    def applied_first(self):
        cards = json.loads(CARD.read_text(encoding="utf-8"))["candidates"]
        cards[0]["status"] = "applied"
        cards[0]["score"] = 90
        return cards

    def test_a_card_picks_only_what_was_applied_or_named(self):
        for extra, picked in (((), ["1"]), (("--picked", "2"), ["1", "2"])):
            run_id = self.run_log("start")
            done = self.log_card(run_id, *extra, candidates=self.applied_first())
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertEqual(self.rounds_stored()[-1]["picked"], picked)

    def test_a_card_score_needs_a_named_rubric(self):
        scores = [{"round": 2, "baseline": 50, "best": 60}]
        for rubric, expected in ((None, (None, None, None)), ("8 point checklist", (50, 60, 90))):
            done = self.log_card(self.run_log("start"), candidates=self.applied_first(),
                                 scores_by_round=scores, score_rubric=rubric)
            self.assertEqual(done.returncode, 0, done.stderr)
            stored = self.rounds_stored()[-1]
            self.assertEqual((stored["score_before"], stored["score_after"],
                              stored["candidates"][0]["score"]), expected)

    def test_a_card_from_another_run_is_refused(self):
        run_id = self.run_log("start")
        done = self.log_card(run_id, candidates=self.applied_first(), run_id="ebi-someone-else")
        self.assertEqual(done.returncode, 2, done.stderr)
        self.assertEqual(self.rounds_stored(), [])
        done = self.log_card(run_id, candidates=self.applied_first(), run_id=run_id)
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_an_unchecked_card_with_nothing_applied_is_refused(self):
        cards = json.loads(CARD.read_text(encoding="utf-8"))["candidates"]
        for idea in cards[:2]:
            idea["status"] = "proposed"
        done = self.log_card(self.run_log("start"), candidates=cards)
        self.assertEqual(done.returncode, 2, done.stderr)

    def test_the_override_lesson_needs_judgments_by_others(self):
        run_id = self.run_log("start")
        for n in range(1, 6):
            data = self.home / "round.json"
            data.write_text(json.dumps({
                "round": n, "theme": "facts", "candidates": [{"id": "a"}, {"id": "b"}],
                "recommended": ["a"], "picked": ["b"], "picked_by": "human", "decision": "no-change",
                "outcome": "same", "outcome_by": "author"}), encoding="utf-8")
            self.run_log("round", "--run", run_id, "--data", str(data))

        def kinds():
            return [x["kind"] for x in json.loads(self.run_log("lessons", "--json"))["lessons"]]
        self.assertEqual(kinds(), [])
        for n in range(1, 6):
            self.run_log("outcome", "--run", run_id, "--round", str(n), "--result", "better", "--by", "person")
        self.assertEqual(kinds(), ["human-override"])

    def test_charts_are_opt_in(self):
        self.one_round()
        page = self.home / ".ebi" / "dashboard.html"
        self.run_log("dashboard")
        self.assertNotIn("<script src", page.read_text(encoding="utf-8"))
        self.run_log("dashboard", "--charts")
        self.assertIn("<script src=\"https://cdnjs.cloudflare.com/", page.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
