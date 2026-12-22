"""Release hygiene checks for the public EBI repo.

Stdlib only. Read-only: these tests open repo files and never write to disk.

Run every check from the repo root:
    python3 -m unittest discover -s tests -v
"""

import ast
import json
import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
SKILL_DIR = ROOT / "ebi-process"
SKILL = SKILL_DIR / "SKILL.md"
SCRIPTS = sorted((SKILL_DIR / "scripts").glob("*.py"))
README = ROOT / "README.md"
CHANGELOG = ROOT / "CHANGELOG.md"
VERSION = ROOT / "VERSION"
PLUGIN = ROOT / ".claude-plugin" / "plugin.json"
MARKETPLACE = ROOT / ".claude-plugin" / "marketplace.json"

TEXT_SUFFIXES = {".md", ".py", ".json", ".yml", ".yaml", ".txt", ""}

# A home folder path from somebody's own machine.
PRIVATE_PATH = re.compile(r"/(Users|home)/[A-Za-z0-9._-]+|[A-Z]:\\Users\\")

# Model names go out of date. The skill talks about roles.
MODEL_NAME = re.compile(
    r"\b(fable|opus|sonnet|haiku|mythos|astra|gemini|llama|grok|deepseek|gpt-?\d[\w.]*)\b", re.I)

# Instruction files that only exist on a private machine.
PRIVATE_FILE_REFERENCE = re.compile(
    r"\b(CLAUDE|AGENTS)\.md\b|\brunbooks?/|\bdoctrine\b|deferred-ledger|corrections-ledger"
    r"|\bPM Mode\b|\bglobal instructions\b|\bresearch/20\d\d|\bhooks/", re.I)

LONG_DASHES = tuple(chr(c) for c in (0x2012, 0x2013, 0x2014, 0x2015))


def read(path):
    return path.read_text(encoding="utf-8")


def public_files():
    """Every text file that ships. Hidden folders other than the 2 the repo
    uses are skipped (.git, local worktrees)."""
    for path in sorted(ROOT.rglob("*")):
        parts = path.relative_to(ROOT).parts
        if any(p.startswith(".") and p not in (".github", ".claude-plugin", ".gitignore") for p in parts):
            continue
        if "__pycache__" in parts or not path.is_file() or path.suffix not in TEXT_SUFFIXES:
            continue
        yield path


def name_of(path):
    return str(path.relative_to(ROOT))


def readme_files_section():
    text = read(README)
    start = text.index("## What EBI writes and loads")
    return text[start:text.index("\n## ", start + 1)]


class PrivacyTests(unittest.TestCase):
    def test_no_private_paths(self):
        for path in public_files():
            with self.subTest(file=name_of(path)):
                self.assertIsNone(PRIVATE_PATH.search(read(path)))

    def test_no_model_names_in_the_skill(self):
        for path in public_files():
            if SKILL_DIR in path.parents:
                with self.subTest(file=name_of(path)):
                    self.assertIsNone(MODEL_NAME.search(read(path)))

    def test_no_private_instruction_files_named(self):
        for path in public_files():
            if ROOT / "tests" not in path.parents:
                with self.subTest(file=name_of(path)):
                    self.assertIsNone(PRIVATE_FILE_REFERENCE.search(read(path)))


class WrittenPathTests(unittest.TestCase):
    """The README must list every path a script writes."""

    # Every place in the scripts that writes to disk, and the words the README
    # uses for it. A new write fails this test until it is listed in both.
    WRITERS = {
        ("ebi-ledger.py", "locked_append"): "~/.ebi/ledger.jsonl",
        ("ebi-ledger.py", "cmd_dashboard"): "~/.ebi/dashboard.html",
        ("ebi-render.py", "cmd_examples"): "`examples` command",
    }
    WRITE_CALLS = {"makedirs", "mkdir", "write_text", "write_bytes", "rename", "replace",
                   "copy", "copy2", "copyfile", "copytree", "move", "mkstemp", "mkdtemp",
                   "NamedTemporaryFile", "TemporaryDirectory", "symlink", "link"}
    FILE_MODULES = {"os", "shutil", "tempfile"}

    def writes(self, call):
        func = call.func
        owner = func.value.id if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name) else None
        name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
        if name in ("write_text", "write_bytes"):
            return True
        if owner == "os" and name == "open":
            return "O_CREAT" in ast.dump(call) or "O_WRONLY" in ast.dump(call)
        if name in ("open", "fdopen"):
            mode = call.args[1] if len(call.args) > 1 else next(
                (k.value for k in call.keywords if k.arg == "mode"), None)
            if mode is None:
                return False
            if not (isinstance(mode, ast.Constant) and isinstance(mode.value, str)):
                return True
            return any(c in mode.value for c in "wax+")
        return owner in self.FILE_MODULES and name in self.WRITE_CALLS

    def test_every_write_is_declared_and_listed(self):
        found = set()
        for script in SCRIPTS:
            for func in ast.walk(ast.parse(read(script))):
                if isinstance(func, ast.FunctionDef):
                    if any(isinstance(n, ast.Call) and self.writes(n) for n in ast.walk(func)):
                        found.add((script.name, func.name))
        self.assertEqual(found, set(self.WRITERS))
        section = readme_files_section()
        for words in self.WRITERS.values():
            with self.subTest(words=words):
                self.assertIn(words, section)

    def test_every_home_path_is_listed(self):
        section = readme_files_section()
        paths = set()
        for path in public_files():
            if SKILL_DIR in path.parents:
                paths |= set(re.findall(r"~/\.ebi/[\w-]+\.\w+", read(path)))
        for script in SCRIPTS:
            # Any home path a script names, apart from the bare home folder.
            paths |= set(re.findall(r"""["'](~/[^"'\s]+)["']""", read(script)))
        self.assertIn("~/.ebi/profile.json", paths)
        for found in sorted(paths):
            with self.subTest(path=found):
                self.assertTrue(found.startswith("~/.ebi/"), found)
                self.assertIn(found, section)

    def test_network_addresses_are_disclosed(self):
        for script in SCRIPTS:
            text = read(script)
            with self.subTest(script=script.name):
                self.assertIsNone(re.search(
                    r"^\s*(import|from)\s+(urllib|http\.client|socket|requests|ftplib|smtplib)\b", text, re.M))
                for host in re.findall(r"https?://([^/\"'\s]+)", text):
                    self.assertEqual(host, "cdnjs.cloudflare.com")
        self.assertIn("cdnjs", readme_files_section())


class HouseStyleTests(unittest.TestCase):
    def test_no_long_dashes(self):
        for path in public_files():
            text = read(path)
            with self.subTest(file=name_of(path)):
                self.assertFalse([d for d in LONG_DASHES if d in text])

    def test_one_line_written_as_numeral(self):
        for path in (SKILL, README, CHANGELOG):
            with self.subTest(file=path.name):
                self.assertIsNone(re.search(r"\bone-line\b", read(path), re.I),
                                  "use '1-line', not 'one-line'")


class SkillTests(unittest.TestCase):
    def test_skill_stays_short(self):
        self.assertLessEqual(len(read(SKILL).split()), 850)

    def test_behavior_cases_match_the_skill(self):
        skill = read(SKILL)
        cases = json.loads(read(SKILL_DIR / "evals" / "evals.json"))["evals"]
        for case in cases:
            self.assertTrue(case["skill_says"], case["id"])
            for quote in case["skill_says"]:
                with self.subTest(case=case["id"], quote=quote):
                    self.assertIn(quote, skill)

    def test_linked_files_exist(self):
        for path in public_files():
            if path.suffix != ".md":
                continue
            for target in re.findall(r"\]\((?!https?:|#)([^)#\s]+)", read(path)):
                with self.subTest(file=name_of(path), link=target):
                    self.assertTrue((path.parent / target).exists())


class VersionAndManifestTests(unittest.TestCase):
    def test_manifests_are_valid_json(self):
        paths = [PLUGIN, MARKETPLACE] + sorted((SKILL_DIR / "evals").glob("*.json"))
        for path in paths:
            with self.subTest(file=path.name):
                json.loads(read(path))

    def test_every_version_field_matches(self):
        version = read(VERSION).strip()
        frontmatter = re.search(r"^---\n(.*?)\n---", read(SKILL), re.S).group(1)
        self.assertEqual(re.search(r"^version:\s*(\S+)$", frontmatter, re.M).group(1), version)
        self.assertEqual(json.loads(read(PLUGIN))["version"], version)
        for plugin in json.loads(read(MARKETPLACE))["plugins"]:
            self.assertEqual(plugin.get("version", version), version)
        newest = re.search(r"^## (\S+)", read(CHANGELOG), re.M).group(1)
        self.assertEqual(newest, version)
        badge = re.search(r"badge/version-(.+?)-[0-9a-f]{6}", read(README)).group(1)
        self.assertEqual(badge.replace("--", "-"), version)


if __name__ == "__main__":
    unittest.main()
