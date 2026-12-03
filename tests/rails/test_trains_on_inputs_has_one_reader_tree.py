"""Whether a model's vendor may train on what is sent to it has one reader: ``llm.model_facts``.

An app declares the fact (``BrandedProviderSpec.trains_on_inputs``, or ``register_type(...,
trains_on_inputs=)``), and every place that needs it asks ``model_facts.trains_on_inputs(ref)``,
which applies the rule that a model on this machine is never trained on, matches the app's
patterns as its prices are matched, and reads a failed lookup as not declared. A second reader of
the declaration would be a second answer: one that forgot the model on this machine, or read a
missing declaration as "does not train". So nothing but the reader reads the spec's field or the
two lookups behind it, in any spelling: an attribute read, a ``getattr`` by name, or an import of
a lookup. The modules that hold the declaration (the spec, which round-trips it, and the
registry, which keeps a type's) are where it is written, not read.

Read from the source tree, so it runs in the rails job.
"""

from __future__ import annotations

import ast

import pytest
import source_index

pytestmark = pytest.mark.deep


READER = "src/personalclaw/llm/model_facts.py"

#: Where the declaration is written and kept, each with why it touches the field.
HOLDERS: dict[str, str] = {
    "src/personalclaw/llm/branded_specs.py": "the spec declares the map and round-trips it",
    "src/personalclaw/llm/registry.py": "a type registered without a spec keeps its map",
}

FIELD = "trains_on_inputs"
#: The lookups behind the reader: the spec's map by type, and a registered type's own.
LOOKUPS = frozenset({"spec_trains_on_inputs", "declared_training"})


def reads(tree: ast.AST, rel: str) -> list[str]:
    """Each read of the declaration in *tree*, the module at *rel*, as ``"<line>: <what>"``."""
    if rel == READER:
        return []
    holder = rel in HOLDERS
    found = []
    for node in ast.walk(tree):
        line = getattr(node, "lineno", 0)
        if isinstance(node, ast.Attribute):
            if node.attr in LOOKUPS and not holder:
                found.append(f"{line}: .{node.attr}")
            elif (
                node.attr == FIELD
                and not holder
                and isinstance(node.ctx, ast.Load)
                and getattr(node.value, "id", "") != "model_facts"  # the reader, asked
            ):
                found.append(f"{line}: .{FIELD}")
        elif isinstance(node, ast.Name) and node.id in LOOKUPS and not holder:
            found.append(f"{line}: {node.id}")
        elif isinstance(node, ast.ImportFrom) and not holder:
            found += [f"{line}: import {a.name}" for a in node.names if a.name in LOOKUPS]
        elif (
            isinstance(node, ast.Call)
            and getattr(node.func, "id", "") in ("getattr", "hasattr")
            and len(node.args) > 1
            and isinstance(node.args[1], ast.Constant)
            and node.args[1].value in LOOKUPS | {FIELD}
            and not holder
        ):
            found.append(f"{line}: getattr {node.args[1].value}")
    return found


def test_nothing_but_the_reader_reads_the_declaration() -> None:
    found = {
        rel: hits
        for path in source_index.package_files()
        if (hits := reads(source_index.tree(path), rel := source_index.rel(path)))
    }
    assert found == {}, (
        "these read whether a model's vendor may train on what is sent to it without the one "
        "reader: ask personalclaw.llm.model_facts.trains_on_inputs(ref) instead"
    )


def test_the_reader_and_the_holders_are_where_this_says() -> None:
    """Not vacuous: the reader asks both lookups, and each holder still holds the field."""
    files = {source_index.rel(path): path for path in source_index.package_files()}
    reader = ast.unparse(source_index.tree(files[READER]))
    assert all(name in reader for name in LOOKUPS)
    for rel in HOLDERS:
        assert FIELD in ast.unparse(source_index.tree(files[rel])), rel


def test_each_spelling_of_a_read_is_found() -> None:
    """The positive control: a read planted in a module that is neither reader nor holder."""
    rel = "src/personalclaw/routing/policy.py"
    for source in (
        "spec.trains_on_inputs\n",
        "x = registered_spec(t).trains_on_inputs.get(model)\n",
        "getattr(spec, 'trains_on_inputs', {})\n",
        "from personalclaw.llm.branded_specs import spec_trains_on_inputs\n",
        "from personalclaw.llm import branded_specs\nbranded_specs.spec_trains_on_inputs(t)\n",
        "get_default_registry().declared_training(t)\n",
        "def f():\n    from personalclaw.llm.branded_specs import spec_trains_on_inputs as s\n",
    ):
        assert reads(ast.parse(source), rel), source


def test_asking_the_reader_and_writing_the_answer_are_not_reads() -> None:
    rel = "src/personalclaw/dashboard/handlers/model_registry.py"
    for source in (
        "from personalclaw.llm.model_facts import trains_on_inputs\ntrains_on_inputs(ref)\n",
        "from personalclaw.llm import model_facts\nmodel_facts.trains_on_inputs(ref)\n",
        "row['trains_on_inputs'] = fact.value\n",
        "BrandedProviderSpec(type='t', trains_on_inputs={'*': True})\n",
        "registry.register_type(cap, factory, trains_on_inputs={'*': True})\n",
    ):
        assert reads(ast.parse(source), rel) == [], source
    assert (
        reads(ast.parse("spec.trains_on_inputs\n"), "src/personalclaw/llm/branded_specs.py") == []
    )
