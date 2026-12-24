"""``--collect-only`` support for the parallel runner (fork, iMelki/hermes-agent 9938146380..e10c9ae063).

Callers that count tests (the fork's Reply-To skill-test job) need pytest's real exit code under
``--collect-only`` (5 when nothing was selected) and the number of tests selected, so that mode
keeps exit 5 and the runner prints one ``N tests collected`` line. The Summary line also names
xfailed / xpassed outcomes so no outcome is silently dropped from the counts.
"""

from __future__ import annotations

import re


def _is_collect_only(pytest_args: list[str]) -> bool:
    """True when this invocation is pytest's collection-only mode."""
    for arg in pytest_args:
        if arg in {"--collect-only", "--collectonly", "--co"}:
            return True
        if arg.startswith("--collect-only=") or arg.startswith("--collectonly="):
            return True
    return False


def _parse_collected_count(output: str) -> int | None:
    """Return how many tests were selected, or None if the text has no count.

    ``1/2 tests collected`` means 1 selected, not 2. ``collected N items``
    counts tests that ``-k`` / ``-m`` may then deselect, so subtract
    ``deselected`` (or use the explicit ``selected`` figure). ``no tests
    collected`` is 0 and wins over that discovery header. ``-qq`` hides
    these lines; that is None, not zero.

    Only pytest's own summary and header lines are read: a line that starts
    in column 0 and, after any ``=`` banner, begins with the phrase. Node IDs
    (``tests/x.py::test_y[...]``) and the indented docstrings ``-vv`` prints
    in the collection tree can contain the same words and are ignored. ANSI
    colour codes (``--color=yes``) are stripped before matching.
    """
    phrase = re.compile(
        r"(?:\d+(?:/\d+)? tests? collected\b|no tests collected\b|collected \d+ items?\b)"
    )
    # ``--color=yes`` wraps the summary in ANSI SGR codes; drop them first.
    output = re.sub(r"\x1b\[[0-9;]*m", "", output)
    kept = []
    for line in output.splitlines():
        if not line or line[0].isspace():
            continue
        body = line.strip().strip("=").strip()
        if phrase.match(body):
            kept.append(body)
    text = "\n".join(kept)

    ratios = re.findall(r"(?m)^(\d+)/(\d+) tests collected\b", text)
    if ratios:
        return int(ratios[-1][0])
    if re.search(r"(?m)^no tests collected\b", text):
        return 0
    # The denominator of ``N/M tests collected`` is not a selected count.
    plain = re.findall(r"(?m)^(\d+) tests? collected\b", text)
    if plain:
        return int(plain[-1])
    headers = list(
        re.finditer(
            r"(?m)^collected (\d+) items?(?: / (\d+) deselected)?(?: / (\d+) selected)?",
            text,
        )
    )
    if not headers:
        return None
    last = headers[-1]
    discovered = int(last.group(1))
    if last.group(3) is not None:
        return int(last.group(3))
    deselected = int(last.group(2)) if last.group(2) is not None else 0
    return max(discovered - deselected, 0)


def _format_collected(count: int) -> str:
    """Pytest's collected-count phrase, e.g. ``2 tests collected``."""
    noun = "test" if count == 1 else "tests"
    return f"{count} {noun} collected"


class CollectTally:
    """Per-run tally of the outcomes the Summary line adds and of ``--collect-only`` results."""

    def __init__(self, pytest_args: list[str]) -> None:
        self.collect_only = _is_collect_only(pytest_args)
        self.xfailed = self.xpassed = self.collected = 0
        self.count_unknown = False
        self.exit_codes: list[int] = []

    def record(self, summary: dict[str, int], output: str, rc: int) -> None:
        self.xfailed += summary.get("xfailed", 0)
        self.xpassed += summary.get("xpassed", 0)
        if not self.collect_only:
            return
        # The printed count is informational; pytest's exit code decides whether the run exits 5.
        parsed = _parse_collected_count(output)
        if parsed is None:
            self.count_unknown = True
        else:
            self.collected += parsed
        self.exit_codes.append(rc)

    def notes(self) -> str:
        notes = f", {self.xfailed} xfailed" if self.xfailed else ""
        return notes + (f", {self.xpassed} xpassed" if self.xpassed else "")

    def print_summary(self, summary_line: str) -> None:
        """Print the runner's Summary line, then the ``--collect-only`` count line if any."""
        print(summary_line)
        if self.collect_only:
            print("count unknown" if self.count_unknown else _format_collected(self.collected))

    def passed(self, rc: int) -> bool:
        """A file passed: exit 0, or exit 5 under ``--collect-only`` (pytest selected nothing;
        that code is kept for the process exit but is not dumped as a test failure)."""
        return rc == 0 or (self.collect_only and rc == 5)

    def unless_collecting(self, nothing_ran: bool) -> bool:
        """The run-level "no tests ran" verdict; collection-only runs execute nothing by design."""
        return nothing_ran and not self.collect_only

    def exit_code(self) -> int:
        """The successful run's exit: pytest's exit code wins over whatever the count parser read,
        so 5 only when every collect-only subprocess actually exited 5."""
        nothing = self.collect_only and bool(self.exit_codes) and all(rc == 5 for rc in self.exit_codes)
        return 5 if nothing else 0
