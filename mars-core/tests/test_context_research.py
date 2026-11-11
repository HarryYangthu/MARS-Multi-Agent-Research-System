"""A long source is retrieved by relevance, not a character-prefix cutoff."""
import json

from mars import step1
from mars.research import Library
from mars.schemas import ProblemAnalysis
from model_upstream import schema_value
from test_context import memory_run


def test_long_literature_source_is_preserved_and_relevant_late_section_enters_the_model(memory_run, monkeypatch):
    run, _ = memory_run
    quote = "Pruning redundant features preserves the measured response while reducing the size of the model because the removed components carry no independent information about the evaluated target under this fixed protocol."
    text = "# Background\n" + "unrelated material and history\n" * 2500 + "\n# Pruning redundant features\n" + quote
    source = {"id": "S0", "source": "local", "year": "2026", "title": "Pruning redundant features", "abstract": "Relevant evidence", "url": "project-document"}
    monkeypatch.setattr(Library, "search", lambda *args: [source])
    monkeypatch.setattr(Library, "fetch", lambda *args: text)
    analysis = ProblemAnalysis.model_validate(schema_value(ProblemAnalysis.model_json_schema()))
    for i, question in enumerate(analysis.research_questions):
        question.id, question.question = f"Q{i}", "Pruning redundant features"
    def model(role, messages, tag, **params):
        content = json.dumps(messages, ensure_ascii=False)
        if tag == "step1.screen":
            answer = {"selected": [{"source_id": "S0", "question_id": "Q0", "reason": "Relevant mechanism"}]}
        else:
            assert quote in content
            answer = {"source_id": "S0", "mechanism": "Pruning", "relevance_to_problem": "Reduce size", "efficiency_notes": "Measured",
                      "limitations": "Only this protocol", "quote": quote}
        return {"choices": [{"message": {"content": json.dumps(answer)}}], "usage": {}}, None, 0
    monkeypatch.setattr(run.llm, "_retry", model)
    cards = step1.research(run, 0, analysis)
    assert cards[0]["verified"] and cards[0]["quote"] == quote
    assert (run.run_dir / "step1/r0/sources/S0.md").read_text() == text
    assert len(text) > 30000
