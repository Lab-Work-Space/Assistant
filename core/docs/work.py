"""TASK-101: the library in runs that no human started: project rounds, their reviews and meeting turns. Imports nothing,
so the run builders can use it."""
WORK_SWITCH = "docs.in_projects"
READERS = ("docs_search", "docs_contents", "docs_read")  # never docs_propose
WORK_CAPS = {"project_task": 5, "brainstorm_turn": 2}  # library calls per run, by trigger
_HINT = ("## Document library\nThe library holds approved reference documents (docs_search, docs_contents, docs_read). Use it only "
         "when this work depends on what such a document says, for example a security rule or how the Claude API behaves; not for "
         "markets, customers or prices. At most {n} library calls now. Name the document, the section, the address and the date of "
         "the copy. If it has nothing, go on without it.")


def work_hint(tools, trigger: str) -> str:
    return _HINT.format(n=WORK_CAPS[trigger]) if "docs_search" in tools else ""
