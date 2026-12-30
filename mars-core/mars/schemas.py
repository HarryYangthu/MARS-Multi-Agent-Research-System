"""Structured outputs exchanged between stages; every model answer is validated against one of these."""

from __future__ import annotations

import copy
import json
import re
import unicodedata
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictStr, model_validator, create_model


class ContentModel(BaseModel):
    model_config = ConfigDict(coerce_numbers_to_str=True)

    @model_validator(mode='before')
    @classmethod
    def readable_fields(cls, value):
        from mars.llm import normalize_fields

        value = normalize_fields(cls, value)
        if not isinstance(value, dict):
            return value
        value = dict(value)
        for name, field in cls.model_fields.items():
            if field.annotation is str and name not in ('implementation_spec', 'field', 'name'):
                value.setdefault(name, '')
                if value[name] is None:
                    value[name] = ''
                elif not isinstance(value[name], str):
                    value[name] = json.dumps(value[name], ensure_ascii=False)
        for name in (
            'strengths',
            'bottlenecks',
            'knowledge_gaps',
            'evidence_for',
            'evidence_against',
            'alternative_explanations',
        ):
            if name in cls.model_fields and isinstance(value.get(name), str):
                value[name] = [value[name]]
        return value


Module = str  # the part of the system a change touches, in the project's own terms (e.g. model, loss, training)


class ResearchQuestion(ContentModel):
    id: str
    question: str
    why: str
    paper_queries: list[str] = Field(min_length=1, max_length=3, description="English academic search queries")
    web_queries: list[str] = Field(default_factory=list, max_length=2, description="blog/tutorial search queries")


class Claim(ContentModel):
    claim: str
    kb_ids: list[str] = Field(description="knowledge chunk ids (K....) supporting the claim")


class Direction(ContentModel):
    id: str
    name: str
    hypothesis_seed: str
    why_promising: str
    risks: str
    slot: Literal['main', 'alternative', 'reserve', 'constraint', 'test', ''] = ''


class ProblemAnalysis(ContentModel):
    baseline_understanding: str = Field(
        default='', description="how the baseline works and where its cost and limitations lie"
    )
    bottlenecks: list[str] = Field(default_factory=list)
    history_lessons: list[Claim] = Field(default_factory=list)
    knowledge_gaps: list[str] = Field(default_factory=list)
    directions: list[Direction] = Field(min_length=1)
    research_questions: list[ResearchQuestion] = Field(default_factory=list)


LocalProblemAnalysis = create_model(
    'LocalProblemAnalysis',
    __base__=ContentModel,
    **{
        key: (field.annotation, field)
        for key, field in ProblemAnalysis.model_fields.items()
        if key != 'research_questions'
    },
)


class Selection(ContentModel):
    source_id: str
    question_id: str
    reason: str


class Screening(BaseModel):
    selected: list[Selection]


class EvidenceCard(ContentModel):
    source_id: str
    mechanism: str = Field(description="the technical mechanism the source describes")
    relevance_to_problem: str = Field(description="how it could apply to this project's problem and baseline")
    efficiency_notes: str = Field(description="cost / resource implications relevant to the contract constraints")
    limitations: str
    quote: str = Field(description="a verbatim sentence copied from the source text supporting the mechanism")


class ModuleChange(ContentModel):
    module: Module
    change: str


class BehaviorCheck(BaseModel):
    """Select a registered measurement. No expressions, paths or executable predicates."""

    model_config = ConfigDict(extra='forbid', strict=True, allow_inf_nan=False)
    module: str = Field(min_length=1, max_length=64)
    signal: str = Field(min_length=1, max_length=64)
    scope: str = Field(default='', max_length=96, description='Exact parameter name for a per-parameter signal')
    step: int = Field(default=0, ge=0, description='Update number, or 0 for every observed update')
    op: Literal['eq', 'le', 'ge', 'ratio'] = 'eq'
    expected: float
    atol: float = Field(default=0.0, ge=0)


class EvidenceUse(ContentModel):
    id: str = Field(
        description="evidence card id (E..), knowledge chunk id (K....), or stored memory object/revision id"
    )
    how_used: str


def diagnostic_name(request):
    for key in ('name', 'tool_name', 'id'):
        if isinstance(request.get(key), str):
            return request[key]
    return None


class Diagnostic(ContentModel):
    name: str = Field(description="a declared project diagnostic or a registered tool")
    args: dict[str, Any] = Field(
        default_factory=dict, description="arguments for that diagnostic, as the project describes them"
    )
    question: str = Field(description="what the result decides")

    @model_validator(mode='before')
    @classmethod
    def accept_tool_fields(cls, value):
        if not isinstance(value, dict):
            return value
        value = dict(value)
        if 'name' not in value and (name := diagnostic_name(value)) is not None:
            value['name'] = name
        if 'args' not in value and 'arguments' in value:
            args = value['arguments']
            value['args'] = json.loads(args) if isinstance(args, str) else args
        return value


class ConfigAssignment(BaseModel):
    model_config = ConfigDict(extra='forbid')
    file: StrictStr = Field(description='editable repository-relative YAML, JSON or TOML configuration file')
    key: StrictStr = Field(
        description='existing mapping key path, separated by dots; lists are assigned as whole values'
    )
    value: Any = Field(description='new JSON value; no expressions or code')


class ConfigChange(BaseModel):
    model_config = ConfigDict(extra='forbid')
    requires_code: StrictBool = Field(default=True, description='false only if assignments express the ENTIRE change')
    assignments: list[ConfigAssignment] = Field(default_factory=list)


class Proposal(ContentModel):
    id: str
    title: str
    direction_id: str
    components: list[str] = Field(
        default_factory=list,
        description='Required for new proposals. Select existing project topic labels or declare them in new_components.',
    )
    new_components: list[str] = Field(default_factory=list)
    hypothesis_ids: list[str] = Field(default_factory=list)
    condition_difference: str = ''
    priority: int = 0
    validation_cost: str = 'unknown'
    risk: str = 'unknown'
    one_sentence: str = ''
    mechanism_hypothesis: str = ''
    changes: list[ModuleChange] = Field(default_factory=list)
    removed_or_shrunk: str = Field(
        default='',
        description="which baseline parts change: for a parameter goal what is removed or shrunk "
        "and where parameters are saved; for a performance goal which baseline limitation is removed",
    )
    added_capability: str = Field(
        default='', description="what the new part expresses: compensating what was removed, or what the baseline lacks"
    )
    resource_estimate: str = Field(
        default='',
        description="estimated cost against the contract's check gates (e.g. size, latency), with the arithmetic",
    )
    constraints_argument: str = Field(
        default='', description="why every gate and hard constraint of the contract is met"
    )
    evidence: list[EvidenceUse] = Field(default_factory=list)
    history_relation: str = Field(
        default='', description="how it differs from historical attempts and rejected ideas in the project knowledge"
    )
    expected_effect: str = ''
    falsification: str = Field(default='', description="which measured outcome would refute the mechanism hypothesis")
    implementation_spec: str = Field(
        min_length=1, description="concrete spec for the editable files: structure, shapes, initialization"
    )
    training_overrides: dict[str, Any] = Field(
        default_factory=dict, description="values for the project's editable_config_keys"
    )
    config_change: ConfigChange | None = Field(
        default=None, description='optional complete configuration assignment plan'
    )
    implementation_claims: dict[str, dict[str, Any]] = Field(
        default_factory=dict,
        description='Only registered project checks with real output fields and expected values. '
        'Put structural requirements in implementation_spec. Leave empty when no check reports the value.',
    )
    behavior_checks: list[BehaviorCheck] = Field(
        default_factory=list,
        min_length=0,
        max_length=24,
        description='Only use signals from config_scope.behavior. Otherwise [].',
    )
    optimization_variables: list[str] = Field(
        default_factory=list,
        min_length=0,
        max_length=24,
        description='Approved IDs from config_scope.behavior.optimization.variables only. Otherwise [].',
    )
    resource_spec: dict[str, Any] = Field(
        default_factory=dict, description='Machine readable input for the project resource command'
    )
    primary_block: str = ''
    blocks: list[str] = Field(default_factory=list)
    change_type: str = ''
    key_parameters: dict[str, Any] = Field(default_factory=dict)
    diagnostics: list[Diagnostic] = Field(
        default_factory=list,
        max_length=2,
        description="project diagnostics the system runs before prequick; results land in record evidence",
    )


class Issue(ContentModel):
    severity: Literal["fatal", "major", "minor"]
    criterion: str
    issue: str
    required_fix: str

    @model_validator(mode='before')
    @classmethod
    def severity_word(cls, value):
        if isinstance(value, dict):
            value = dict(value)
            word = str(value.get('severity', 'major')).lower()
            value['severity'] = {'critical': 'fatal', '严重': 'fatal', '重要': 'major', '轻微': 'minor'}.get(word, word)
            if value['severity'] not in ('fatal', 'major', 'minor'):
                value['severity'] = 'major'
        return value


class Critique(ContentModel):
    proposal_id: str
    strengths: list[str] = Field(default_factory=list)
    issues: list[Issue] = Field(default_factory=list)
    verdict: str = 'revise'


class PeerComparison(BaseModel):
    reviews: list[Critique] = Field(min_length=2, max_length=2)


class ReviewFix(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    proposal_id: str
    gap: str = Field(min_length=1, max_length=140)
    field: Literal['implementation_spec', 'mechanism_hypothesis', 'falsification']
    old: str = Field(min_length=1, max_length=200)
    new: str = Field(min_length=1, max_length=360)
    check: str = Field(default='', max_length=120, description='数值修正给出代入后的等式，非算术修正留空')

    @model_validator(mode='after')
    def verify_substitution(self):
        """Check a bounded arithmetic example. Never execute model text."""
        if not self.check:
            return self
        import ast
        import math
        import operator

        ops = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv}

        def number(node):
            if isinstance(node, ast.Constant) and type(node.value) in (int, float):
                return float(node.value)
            if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
                return -number(node.operand)
            if isinstance(node, ast.BinOp) and type(node.op) in ops:
                return ops[type(node.op)](number(node.left), number(node.right))
            raise ValueError('只允许数值、括号和 + - * /')

        try:
            lhs, rhs = (ast.parse(side.strip(), mode='eval').body for side in self.check.split('='))
            if not isinstance(lhs, ast.BinOp) or ast.dump(lhs) == ast.dump(rhs):
                raise ValueError('应给出代入过程')
            left, right = number(lhs), number(rhs)
        except (ArithmeticError, SyntaxError, ValueError) as exc:
            raise ValueError('请给出能复算的数值等式，使用 + - * /，或省略这项修改') from exc
        if not all(map(math.isfinite, [left, right])) or not math.isclose(left, right, rel_tol=1e-8, abs_tol=1e-12):
            raise ValueError(f'代入后左边 {left} 与右边 {right} 不等，请同时修正方案与代入或舍弃此修改')
        return self


class RevisionReview(BaseModel):
    fixes: list[ReviewFix] = Field(default_factory=list, max_length=2)


class Rebuttal(ContentModel):
    issue: str
    response: str


class ProposalEdit(ContentModel):
    model_config = ConfigDict(extra='ignore')
    field: Literal[
        'implementation_spec',
        'mechanism_hypothesis',
        'changes',
        'removed_or_shrunk',
        'added_capability',
        'resource_estimate',
        'constraints_argument',
        'evidence',
        'history_relation',
        'expected_effect',
        'falsification',
        'training_overrides',
        'config_change',
        'diagnostics',
        'one_sentence',
        'title',
        'components',
        'new_components',
        'condition_difference',
        'resource_spec',
        'implementation_claims',
        'behavior_checks',
        'optimization_variables',
        'primary_block',
        'blocks',
        'change_type',
        'key_parameters',
    ]
    old: Any = Field(description='Exact unique substring for text; the existing JSON value for arrays/objects')
    new: Any = Field(description='Replacement substring or JSON value; only the actual change')


def _normalized(text):
    chars, positions = [], []
    punctuation = {
        '，': ',',
        '。': '.',
        '：': ':',
        '；': ';',
        '“': '"',
        '”': '"',
        '‘': "'",
        '’': "'",
        '–': '-',
        '—': '-',
    }
    for i, ch in enumerate(text):
        for c in unicodedata.normalize('NFKC', punctuation.get(ch, ch)):
            if not c.isspace():
                chars.append(c)
                positions.append(i)
    return ''.join(chars), positions


def _matches(value, old):
    normalized, positions = _normalized(value)
    needle, _ = _normalized(old)
    return (
        [
            (positions[m.start()], positions[m.start() + len(needle) - 1] + 1)
            for m in re.finditer('(?=' + re.escape(needle) + ')', normalized)
        ]
        if needle
        else []
    )


def _candidates(value, old):
    from difflib import SequenceMatcher

    matches = _matches(value, old)
    if not matches:
        matches = [
            (max(0, m.b - 40), min(len(value), m.b + m.size + 40))
            for m in sorted(
                SequenceMatcher(None, old, value, autojunk=False).get_matching_blocks(), key=lambda m: -m.size
            )[:3]
            if m.size
        ]
    return [{'start': start, 'end': end, 'text': value[start:end]} for start, end in matches[:6]]


class Revision(ContentModel):
    model_config = ConfigDict(extra='ignore')
    rebuttals: list[Rebuttal] = Field(default_factory=list)
    fields: dict[str, Any] = Field(
        default_factory=dict,
        description='最小修订，通常只含 implementation_spec、falsification 或 evidence 的完整新值。保留机器验收和训练配置。',
    )
    edits: list[ProposalEdit] = Field(
        default_factory=list, description='Legacy surgical replacements; prefer fields without repeating old text'
    )

    @model_validator(mode='before')
    @classmethod
    def explicit_revision(cls, value):
        if isinstance(value, dict) and not {'fields', 'edits'} & value.keys():
            raise ValueError('修订必须明确输出 fields 或 edits，不接受整篇 proposal')
        return value

    def apply(self, proposal: dict) -> Proposal:
        from mars.llm import extract_json

        result = copy.deepcopy(proposal)
        if set(self.fields) - (set(Proposal.model_fields) - {'id', 'direction_id'}):
            raise ValueError('修订包含未知字段或不可修改的标识')
        result.update(self.fields)
        for edit in self.edits:
            value = result.get(edit.field)
            if isinstance(value, str):
                matches = _matches(value, edit.old) if isinstance(edit.old, str) else []
                if len(matches) != 1 or not isinstance(edit.new, str):
                    raise ValueError(f'{edit.field}: old 必须是当前原文中唯一的非空片段，new 必须是文本')
                start, end = matches[0]
                result[edit.field] = value[:start] + edit.new + value[end:]
            else:
                try:
                    old = extract_json(edit.old) if isinstance(edit.old, str) else edit.old
                    new = extract_json(edit.new) if isinstance(edit.new, str) else edit.new
                except ValueError as error:
                    raise ValueError(
                        f'{edit.field}: old/new 需要数组或对象；当前原文={json.dumps(value, ensure_ascii=False)}；{error}'
                    ) from error
                if value != old:
                    raise ValueError(f'{edit.field}: old 与当前字段不匹配')
                result[edit.field] = new
        return Proposal.model_validate(result)

    @classmethod
    def for_proposal(cls, proposal: dict):
        class CheckedRevision(cls):
            @classmethod
            def repair_context(cls, value):
                edits = value.get('edits', []) if isinstance(value, dict) else []
                fields = {e.get('field') for e in edits if isinstance(e, dict)} & proposal.keys()
                current = {
                    name: {
                        'current': proposal[name],
                        'candidate_positions': _candidates(
                            proposal[name],
                            str(
                                next(
                                    (e.get('old', '') for e in edits if isinstance(e, dict) and e.get('field') == name),
                                    '',
                                )
                            ),
                        )
                        if isinstance(proposal[name], str)
                        else [],
                    }
                    for name in fields or proposal.keys()
                }
                return '出错字段的当前原文和候选位置（空列表表示未匹配；请从 current 复制片段）：\n' + json.dumps(
                    current, ensure_ascii=False
                )

            @model_validator(mode='after')
            def check_edits(self):
                self.apply(proposal)
                return self

        return CheckedRevision

    @classmethod
    def replacement_schema(cls, proposal):
        class FieldReplacement(BaseModel):
            fields: dict[str, Any]
            rebuttals: list[Rebuttal] = Field(default_factory=list)

            @model_validator(mode='after')
            def checked(self):
                allowed = ProposalEdit.model_fields['field'].annotation.__args__
                if set(self.fields) - set(allowed):
                    raise ValueError('只能替换可编辑字段，不可改变标识')
                from mars.llm import extract_json

                for name, value in self.fields.items():
                    if isinstance(proposal.get(name), (list, dict)) and isinstance(value, str):
                        self.fields[name] = extract_json(value)
                Proposal.model_validate({**proposal, **self.fields})
                return self

        return FieldReplacement


class Score(ContentModel):
    fatal_verdict: Literal['resolved', 'conflict', 'test', ''] = ''
    memory_verdict: Literal['', 'accept', 'reject'] = ''
    memory_rationale: str = ''
    proposal_id: str
    innovation: int = Field(ge=1, le=10)
    evidence: int = Field(ge=1, le=10)
    constraints_feasible: int = Field(ge=1, le=10)
    mechanism_clarity: int = Field(ge=1, le=10)
    history_distinct: int = Field(ge=1, le=10)
    experiment: int | None = Field(default=None, ge=1, le=10, description='对照、观测与否定条件的可执行性')
    rationale: str


class Judgement(BaseModel):
    scores: list[Score] = Field(default_factory=list)


class NextChange(ContentModel):
    primary_block: str = ''
    blocks: list[str] = Field(default_factory=list)
    change_type: str = ''
    key_parameters: dict[str, Any] = Field(default_factory=dict)
    summary: str
    modules: list[Module]
    implementation_spec: str
    expected_observation: str
    discriminates_between: str = Field(description="which competing explanations this change tells apart")
    config_change: ConfigChange | None = Field(
        default=None, description='optional complete configuration assignment plan'
    )
    implementation_claims: dict[str, dict[str, Any]] = Field(
        default_factory=dict,
        description='Only registered project checks with real output fields and expected values. '
        'Put structural requirements in implementation_spec. Leave empty when no check reports the value.',
    )
    diagnostics: list[Diagnostic] = Field(
        default_factory=list,
        max_length=2,
        description="project diagnostics the system runs before prequick; results land in record evidence",
    )


class Suggestion(ContentModel):
    kind: Literal["evaluation", "constraints", "budget"]
    text: str


class ChangeOptions(BaseModel):
    changes: list[NextChange] = Field(min_length=1, max_length=3)
    block_override_reason: str = ''


class ExperimentConclusion(ContentModel):
    text: str = Field(max_length=80)
    category: Literal['supported', 'refuted', 'inconclusive']
    scope: str
    caveats: list[str] = Field(default_factory=list)


class Decision(ContentModel):
    conclusion: ExperimentConclusion | None = None
    verdict: Literal["continue", "promote", "refuted", "stop"]
    mechanism_assessment: str
    evidence_for: list[str] = Field(default_factory=list)
    evidence_against: list[str] = Field(default_factory=list)
    alternative_explanations: list[str] = Field(default_factory=list)
    next_change: NextChange | None = None
    rationale: str
    operator_notes: list[dict[str, Any]] = Field(
        default_factory=list, description="per operator note: {note, adopted, reason}"
    )
    card: str = Field(
        default="",
        max_length=300,
        description="record card: change, measured numbers, causal assessment and next step; at most 300 characters",
    )
    suggestions: list[Suggestion] = Field(
        default_factory=list,
        description="requests to change evaluation/data, relax constraints or add budget; suggestions only",
    )
