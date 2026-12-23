"""The card renderer: every example renders, and the ratings and steering
styles have 1 definition (ebi-process/references/rounds.md)."""

import importlib.util
import copy
import json
import pathlib
import re
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "ebi-process" / "scripts" / "ebi-render.py"
ROUNDS = (ROOT / "ebi-process" / "references" / "rounds.md").read_text(encoding="utf-8")
FIXTURES = ROOT / "tests" / "fixtures"

sys.dont_write_bytecode = True
spec = importlib.util.spec_from_file_location("ebi_render", SCRIPT)
render = importlib.util.module_from_spec(spec)
spec.loader.exec_module(render)


def run(*args):
    return subprocess.run([sys.executable, str(SCRIPT)] + [str(a) for a in args],
                          capture_output=True, text=True)


def block(language):
    return re.search(r"```%s\n(.*?)```" % language, ROUNDS, re.S).group(1)


def example():
    return json.loads(block("json"))


class ExampleTests(unittest.TestCase):
    def ok(self, *args):
        done = run(*args)
        self.assertEqual(done.returncode, 0, "%s: %s" % (args, done.stderr))
        self.assertTrue(done.stdout.strip())
        return done.stdout

    def test_guide_example_renders_as_the_guide_shows_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = pathlib.Path(tmp) / "round.json"
            data.write_text(block("json"), encoding="utf-8")
            card = self.ok("card", "--data", data, "--format", "markdown")
        self.assertEqual(card, block("markdown"))
        self.assertEqual(example(), json.loads((FIXTURES / "round-2.json").read_text(encoding="utf-8")))

    def test_readme_card_is_real_renderer_output(self):
        card = self.ok("card", "--data", FIXTURES / "round-2.json", "--format", "markdown")
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        shown = [line for line in readme.splitlines() if line.startswith(("| # |", "| 1 |", "| 2 |", "| 3 |", "| 4 |", "Test 3 first", "Ranked by impact"))]
        self.assertEqual(len(shown), 7)
        for line in shown:
            with self.subTest(line=line):
                self.assertIn(line, card.splitlines())

    def test_every_card_example_renders_in_every_format(self):
        card, board = FIXTURES / "round-2.json", FIXTURES / "run.json"
        for extra in (["--format", "widget"], ["--format", "markdown"],
                      ["--format", "widget", "--compact"], ["--format", "markdown", "--compact"]):
            with self.subTest(card=extra):
                self.ok("card", "--data", card, *extra)
        for fmt in ("widget", "markdown", "askuser"):
            with self.subTest(form=fmt):
                self.ok("form", "--data", card, "--format", fmt)
        for fmt in ("widget", "markdown"):
            with self.subTest(scoreboard=fmt):
                self.ok("scoreboard", "--data", board, "--format", fmt)
        self.ok("should-ask", "--data", card)
        with tempfile.TemporaryDirectory() as tmp:
            self.ok("examples", "--fixtures", FIXTURES, "--out", tmp)
            self.assertEqual(len(list(pathlib.Path(tmp).iterdir())), 5)


class OneDefinitionTests(unittest.TestCase):
    def values(self, rating):
        row = re.search(r"\| \*\*%s\*\* \| ([^|]+) \|" % rating, ROUNDS).group(1)
        return [v.strip() for v in row.split(",")]

    def test_ratings_match_the_guide(self):
        self.assertEqual(self.values("Impact"), render.IMPACTS)
        self.assertEqual(self.values("Evidence"), render.EVIDENCE)
        self.assertEqual(self.values("Effort"), render.EFFORTS)

    def test_steering_styles_match_the_guide(self):
        table = ROUNDS[ROUNDS.index("## Steering styles"):ROUNDS.index("## Ratings")]
        styles = [s.lower() for s in re.findall(r"^\| \*\*([\w-]+)\*\*", table, re.M)]
        self.assertEqual(styles, render.STEERING)


class RankingTests(unittest.TestCase):
    def idea(self, cid, impact, evidence, effort, status="proposed"):
        idea = {"id": cid, "title": "t" + cid, "why": "w", "impact": impact,
                "evidence": evidence, "effort": effort, "status": status}
        if impact == "high" and evidence == "hunch":
            idea["test"] = "try it on 1 reader"
        return idea

    def test_impact_then_evidence_and_never_effort(self):
        r = {"candidates": [
            self.idea("1", "low", "checked", "quick"),
            self.idea("2", "high", "hunch", "quick"),
            self.idea("3", "high", "checked", "large"),
            self.idea("4", "medium", "argued", "quick"),
        ]}
        self.assertEqual([c["id"] for c in render.open_candidates(r)], ["3", "2", "4", "1"])

    def test_a_big_hunch_is_offered_as_a_test(self):
        data = example()
        self.assertNotIn("3", render.recommended_ids(data))
        self.assertEqual([c["id"] for c in render.tests_offered(data)], ["3"])

    def test_a_big_hunch_without_a_test_is_refused(self):
        data = example()
        del data["candidates"][2]["test"]
        with self.assertRaises(render.InvalidInput):
            render.validate_round(data)


class SteeringTests(unittest.TestCase):
    def one_choice(self, **extra):
        data = example()
        data["candidates"] = data["candidates"][:1]
        data["next_options"] = data["next_options"][:1]
        data.update(extra)
        return data

    def test_a_marked_fork_always_asks_in_checkpoints(self):
        data = self.one_choice(fork="Which of the 2 names reads better?")
        self.assertTrue(render.should_ask(data, "checkpoints")["ask"])
        self.assertFalse(render.should_ask(self.one_choice(), "checkpoints")["ask"])
        self.assertFalse(render.should_ask(data, "autopilot")["ask"])

    def test_a_step_that_cannot_be_undone_is_asked_in_every_style(self):
        data = self.one_choice(fork="This deletes the old list", irreversible=True)
        for style in render.STEERING:
            with self.subTest(style=style):
                self.assertTrue(render.should_ask(render.validate_round(data), style)["ask"])
        with self.assertRaises(render.InvalidInput):
            render.validate_round(self.one_choice(irreversible="yes"))

    def test_with_no_style_named_1_round_is_autopilot(self):
        data = example()
        del data["steering"]
        for planned, style in ((1, "autopilot"), (3, "checkpoints"), (None, "checkpoints")):
            data["round"], data["rounds_planned"] = 1, planned
            with self.subTest(planned=planned):
                self.assertEqual(render.should_ask(data)["steering"], style)
        data["rounds_planned"], data["mode"] = None, "quick"
        self.assertEqual(render.should_ask(data)["steering"], "autopilot")

    def test_a_marked_call_is_printed_and_asked_first(self):
        for extra in ({"fork": "Delete the old list?"}, {"irreversible": True}):
            data = example()
            data.update(extra, round=1, rounds_planned=1)
            line = extra.get("fork", "can't be undone")
            shown = line.replace("'", "&#x27;")
            with self.subTest(extra=extra):
                for compact in (False, True):
                    self.assertIn(line, render.render_card_markdown(data, compact))
                    self.assertIn(shown, render.render_card_widget(data, compact))
                text = render.render_form_markdown(data)
                self.assertLess(text.index(line), text.index("apply"))
                self.assertIn("`no` or `stop`", text)
                widget = render.render_form_widget(data)
                first = widget.split('class="elicit-group"')[1]
                for part in (shown, 'data-value="no"', 'data-value="stop"'):
                    self.assertIn(part, first)
                question = json.loads(render.render_form_askuser(data))["questions"][0]
                self.assertIn(line, question["question"])
                self.assertFalse(question["multiSelect"])
                self.assertEqual([o["label"] for o in question["options"]], ["Go ahead", "No", "Stop here"])

    def test_apply_nothing_cannot_be_combined_with_an_idea(self):
        data = self.one_choice()
        question = json.loads(render.render_form_askuser(data))["questions"][0]
        self.assertEqual(len(question["options"]), 2)
        self.assertFalse(question["multiSelect"])
        many = json.loads(render.render_form_askuser(example()))["questions"][0]
        self.assertTrue(many["multiSelect"])
        self.assertNotIn("Apply nothing", [o["label"] for o in many["options"]])

    def test_an_untested_big_hunch_is_never_offered_to_apply(self):
        data = example()
        hunch = data["candidates"].pop(2)
        data["candidates"].insert(0, hunch)
        data["candidates"][1]["impact"] = "low"
        for status in ("proposed", "picked"):
            hunch["status"] = status
            with self.subTest(status=status):
                text = render.render_form_markdown(data)
                self.assertIn("for example `apply 2, 1`", text)
                apply_list = text.split("Test first")[0]
                self.assertNotIn(hunch["title"], apply_list)
                self.assertNotIn('data-value="3"', render.render_form_widget(data))
                question = json.loads(render.render_form_askuser(data))["questions"][0]
                self.assertNotIn(hunch["title"], json.dumps(question))
                self.assertNotIn("3", render.recommended_ids(data))

    def test_proposed_ideas_are_not_pre_selected(self):
        data = example()
        for idea in data["candidates"][:2]:
            idea["status"] = "proposed"
        self.assertEqual(render.recommended_ids(data), [])
        self.assertNotIn(">Apply ", render.render_card_widget(data))
        self.assertNotIn("for example `apply", render.render_form_markdown(data))

    def test_co_pilot_always_asks(self):
        self.assertTrue(render.should_ask(self.one_choice(), "co-pilot")["ask"])

    def test_the_question_tool_gets_a_valid_question_for_every_ask(self):
        no_options = self.one_choice(next_options=[])
        nothing_open = self.one_choice(next_options=[], fork="Send it now?")
        nothing_open["candidates"][0]["status"] = "applied"
        for data in (self.one_choice(), no_options, nothing_open):
            questions = json.loads(render.render_form_askuser(data))["questions"]
            self.assertTrue(questions)
            for question in questions:
                self.assertGreaterEqual(len(question["options"]), 2, question)


class FinalBoardTests(unittest.TestCase):
    def board(self, stop_reason):
        data = json.loads((FIXTURES / "run.json").read_text(encoding="utf-8"))
        data["outcome"]["stop_reason"] = stop_reason
        return render.render_scoreboard_markdown(render.validate_run(data))

    def test_each_stop_reason_reads_as_a_sentence(self):
        for reason, sentence in (("clean", "Stopped: nothing important was left."),
                                 ("diminishing", "Stopped: only small things were left."),
                                 ("going in circles", "Stopped: a change undid an earlier one."),
                                 ("limit reached", "Stopped: the round limit was reached.")):
            with self.subTest(reason=reason):
                self.assertIn(sentence, self.board(reason))

    def test_no_other_round_is_offered_once_the_limit_is_reached(self):
        data = json.loads((FIXTURES / "run.json").read_text(encoding="utf-8"))
        data["outcome"]["stop_reason"] = "limit reached"
        self.assertNotIn("Run 1 more round", render.render_scoreboard_widget(data))

    def test_score_columns_appear_only_with_a_measured_score(self):
        for column in ("Baseline", "Best", "Level"):
            self.assertNotIn(column, self.board("clean"))
        data = json.loads((FIXTURES / "run.json").read_text(encoding="utf-8"))
        data["score_rubric"] = "8 point checklist"
        data["scores_by_round"] = [{"round": 1, "baseline": 50, "best": 60}]
        self.assertIn("| Baseline | Best | Level |", render.render_scoreboard_markdown(render.validate_run(data)))

    def test_no_next_round_button_after_the_last_planned_round(self):
        data = example()
        data["round"] = data["rounds_planned"] = 2
        shown = [render.render_card_widget(data), render.render_card_markdown(data),
                 render.render_form_widget(data), render.render_form_markdown(data),
                 render.render_form_askuser(data)]
        for text in shown:
            for words in ("Read it on a phone", "round 3", "next A", "next_round", "Next round"):
                self.assertNotIn(words, text)
        run = json.loads((FIXTURES / "run.json").read_text(encoding="utf-8"))
        self.assertIn("Run 1 more round", render.render_scoreboard_widget(run))
        run["rounds"][-1]["rounds_planned"] = 2
        self.assertNotIn("Run 1 more round", render.render_scoreboard_widget(run))


class NetworkTests(unittest.TestCase):
    def test_the_chart_is_opt_in(self):
        board = json.loads((FIXTURES / "run.json").read_text(encoding="utf-8"))
        board["score_rubric"] = "8 point checklist"
        board["scores_by_round"] = [{"round": 1, "baseline": 50, "best": 60},
                                    {"round": 2, "baseline": 60, "best": 75}]
        with tempfile.TemporaryDirectory() as tmp:
            data = pathlib.Path(tmp) / "run.json"
            data.write_text(json.dumps(board), encoding="utf-8")
            plain = run("scoreboard", "--data", data, "--format", "widget")
            chart = run("scoreboard", "--data", data, "--format", "widget", "--chart")
        self.assertEqual((plain.returncode, chart.returncode), (0, 0))
        self.assertNotIn("<script", plain.stdout)
        self.assertNotIn("http", plain.stdout)
        self.assertIn("cdnjs.cloudflare.com", chart.stdout)


if __name__ == "__main__":
    unittest.main()


class TestDisplayFaults(unittest.TestCase):
    def test_compact_markdown_lists_only_top_three(self):
        r = copy.deepcopy(json.loads((FIXTURES / "round-2.json").read_text()))
        for i in range(3, 7):
            c = copy.deepcopy(r["candidates"][0]); c["id"] = str(i); c["title"] = f"Idea {i}"; c["impact"] = "low"
            r["candidates"].append(c)
        out = render.render_card_markdown(r, compact=True)
        self.assertNotIn("Idea 6", out)
        self.assertEqual(sum(1 for line in out.splitlines() if line.startswith("| ")), 4)

    def test_visual_board_uses_run_scores(self):
        run = copy.deepcopy(json.loads((FIXTURES / "run.json").read_text()))
        run["scores_by_round"] = [{"round": 1, "baseline": 10, "best": 11}, {"round": 2, "baseline": 10, "best": 22}]
        for rnd, own in zip(run["rounds"], (91, 92)):
            rnd["scores_by_round"] = [{"round": rnd["round"], "baseline": 10, "best": own}]
        out = render.render_scoreboard_widget(run)
        self.assertIn("11", out); self.assertIn("22", out)
        self.assertNotIn("91", out); self.assertNotIn("92", out)

    def test_number_scores_by_round_names_the_problem(self):
        run = copy.deepcopy(json.loads((FIXTURES / "run.json").read_text())); run["scores_by_round"] = 5
        with self.assertRaises(render.InvalidInput) as cm:
            render.run_scores(run)
        self.assertIn("scores_by_round", str(cm.exception))

    def test_custom_stop_reason_is_a_clean_sentence(self):
        self.assertEqual(render.stop_sentence("The client asked us to pause."), "Stopped: The client asked us to pause.")
        self.assertEqual(render.stop_sentence("budget ran out"), "Stopped: Budget ran out.")

    def test_bad_option_error_does_not_echo_typed_value(self):
        import contextlib, io
        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaises(SystemExit):
            render.main(["scoreboard", "--format=SECRET-VALUE", "x.json"])
        self.assertNotIn("SECRET-VALUE", err.getvalue())
