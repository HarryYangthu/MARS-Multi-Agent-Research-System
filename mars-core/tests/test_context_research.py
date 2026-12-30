"""A long source is retrieved by relevance, not a character-prefix cutoff."""
import json

import pytest

from mars import step1
from mars.knowledge import KnowledgeBase
from mars.research import Library
from mars.schemas import ProblemAnalysis
from model_upstream import schema_value
from test_context import memory_run as memory_fixture

memory_run = memory_fixture


def test_long_literature_source_is_preserved_and_relevant_late_section_enters_the_model(
    memory_run, monkeypatch, tmp_path
):
    run, _ = memory_run
    material = tmp_path / 'other-findings.md'
    material.write_text('# Pruning redundant features\nProject interview about pruning, recorded separately.')
    run.kb = KnowledgeBase([(material, 'document')])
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
        assert 'Project interview about pruning' not in content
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


def test_author_pdf_is_reusable_by_doi_without_a_second_download(tmp_path, monkeypatch):
    import pymupdf
    from mars import research

    doi = 'https://doi.org/10.1000/test'
    pdf_url = 'https://example.org/author.pdf'
    with pymupdf.open() as doc:
        for i in range(12):
            doc.new_page().insert_text((35, 80), f'Full text on numerical verification. Source page {i}.')
        pdf = doc.tobytes()

    downloads = []

    def get(url, **kwargs):
        downloads.append(url)
        return pdf

    monkeypatch.setattr(research, '_get', get)
    library = Library(tmp_path)
    first = library.fetch({'url': doi, 'pdf_url': pdf_url}, require_full_text=True)
    metadata = {'url': doi}
    assert library.fetch(metadata, require_full_text=True) == first
    assert metadata['full_text'] and downloads == [pdf_url]


def test_external_minimum_counts_verified_new_full_text_and_resumes(memory_run, monkeypatch):
    from mars.schemas import Screening, EvidenceCard
    from mars_memory import library

    run, _ = memory_run
    run.contract.update(external_papers=10, external_research=True)
    analysis = ProblemAnalysis.model_validate(schema_value(ProblemAnalysis.model_json_schema()))
    question = analysis.research_questions[0]
    quote = 'A controlled evaluation showed smaller feature sets retained the measured response under this fixed protocol.'
    text = (quote + '\n') * 8
    old = {'title': 'Already read', 'url': 'https://example.org/old', 'source': 'paper', 'year': '2025'}
    for i in range(2):
        library.remember(run.kernel.scope.root, {**old, 'url': old['url'] + str(i)}, {'verified': True, 'full_text': True, 'quote': quote}, question.question)
    run.contract['strategy'] = {**run.contract.get('strategy', {}), 'version': 1, 'literature_memory': True}
    searches, reads = [], []
    available = 10

    def search(self, papers, web, *, per_query):
        assert not web and papers and per_query >= 10
        searches.append(per_query)
        rows = [{'title': f'Paper {i}', 'url': f'https://example.org/{i}', 'source': 'paper', 'year': '2026', 'abstract': quote} for i in range(available)]
        return [*rows, rows[0], {**old, 'url': old['url'] + '0'}]

    def fetch(self, source, *, require_full_text):
        assert require_full_text
        reads.append(source['title'])
        source['full_text'] = source['title'] != 'Paper 0'
        return text

    def model(run, role, messages, schema, **kwargs):
        if schema is Screening:
            return Screening(selected=[{'source_id': f'S{i:03d}', 'question_id': question.id, 'reason': 'Relevant result'} for i in range(available)])
        assert schema is EvidenceCard
        return EvidenceCard(source_id='paper', mechanism='Pruning', relevance_to_problem='Preserved response',
                            efficiency_notes='Lower cost', limitations='Under fixed protocol',
                            quote='Absent quotation about a different approach.' if kwargs['subject'] == 'Paper 1' else quote)

    monkeypatch.setattr(Library, 'search', search)
    monkeypatch.setattr(Library, 'fetch', fetch)
    monkeypatch.setattr(step1, 'structured', model)
    with pytest.raises(RuntimeError, match='8/10'):
        step1.research(run, 0, analysis)
    assert len(searches) == 2 and not run.has('step1/r0/cards.json')
    assert run.load('step1/r0/research_status.json')['shortfall'] == 2
    available = 12
    cards = step1.research(run, 0, analysis)
    assert len([c for c in cards if not c.get('reused') and c.get('verified') and c.get('full_text')]) == 10
    assert sum(bool(c.get('reused')) for c in cards) == 2
    assert reads.count('Paper 3') == 1
    assert run.load('step1/r0/research_status.json')['completed'] == 10


def test_probe_fallbacks_concurrently_but_only_read_one_full_text(memory_run, monkeypatch):
    from threading import Barrier
    from mars.schemas import EvidenceCard, Screening

    run, _ = memory_run
    run.contract.update(external_papers=1, external_research=True)
    analysis = ProblemAnalysis.model_validate(schema_value(ProblemAnalysis.model_json_schema()))
    sources = [
        {'title': str(i), 'id': f'S{i}', 'year': '2026', 'source': 'paper', 'url': f'https://example.org/{i}'}
        for i in range(6)
    ]
    run.save('step1/r0/sources.json', sources)
    barrier = Barrier(3, timeout=8)
    probes, reads = [], []
    quote = 'The effect disappeared after controlling for observation noise in the held-out cohort.'

    def fetch(self, source, *, require_full_text):
        assert require_full_text
        probes.append(source['id'])
        source['full_text'] = source['id'] != 'S0'
        if source['full_text']:
            barrier.wait()
        return (quote + '\n') * 9  # Even a long abstract cannot fulfill a full-text request.

    def model(run, role, messages, schema, **kwargs):
        if schema is Screening:
            return Screening(selected=[{'source_id': s['id'], 'question_id': 'Q', 'reason': 'fit'} for s in sources])
        assert schema is EvidenceCard
        reads.append(kwargs['subject'])
        return EvidenceCard(source_id='paper', quote=quote)

    monkeypatch.setattr(Library, 'fetch', fetch)
    monkeypatch.setattr(step1, 'structured', model)
    cards = step1.research(run, 0, analysis)
    assert [c['source_id'] for c in cards] == ['S1']
    assert step1.research(run, 0, analysis) == cards
    assert sorted(probes) == ['S0', 'S1', 'S2', 'S3'] and reads == ['1']


def test_external_zero_and_model_selected_count(memory_run, monkeypatch):
    from mars.schemas import Screening, EvidenceCard

    run, _ = memory_run
    analysis = ProblemAnalysis.model_validate(schema_value(ProblemAnalysis.model_json_schema()))
    monkeypatch.setattr(Library, 'search', lambda *args, **kwargs: pytest.fail('0 requested a search'))
    run.contract['external_papers'] = 0
    assert step1.research(run, 0, analysis) == []
    assert run.load('step1/r0/research_log.json')[0]['external_queries'] == 0
    run.contract.update(external_papers='model', external_research=True)
    run.contract['budget']['research_sources'] = 0
    rows = [{'title': str(i), 'year': '2026', 'source': 'paper', 'url': f'https://example.org/{i}', 'abstract': ''} for i in range(4)]
    quote = 'A full text source supports this result under the specified evaluation.'
    def fetch(self, source, **kwargs):
        source['full_text'] = True
        return (quote + '\n') * 10
    def model(run, role, messages, schema, **kwargs):
        if schema is Screening:
            return Screening(selected=[{'source_id': f'S{i:03d}', 'question_id': 'RQ1', 'reason': 'Relevant'} for i in [0, 2]])
        return EvidenceCard(source_id='source', mechanism='Method', relevance_to_problem='Relevant', efficiency_notes='Usable', limitations='Protocol', quote=quote)
    monkeypatch.setattr(Library, 'search', lambda *args, **kwargs: rows)
    monkeypatch.setattr(Library, 'fetch', fetch)
    monkeypatch.setattr(step1, 'structured', model)
    assert len(step1.research(run, 0, analysis)) == 2
    assert run.load('step1/r0/research_status.json')['minimum'] == 2
