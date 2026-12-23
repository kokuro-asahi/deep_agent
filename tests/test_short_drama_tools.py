"""Visual-review protocol with actual image blocks and fail-closed decisions."""

import json
from io import BytesIO
from pathlib import Path
import sys
from types import SimpleNamespace

from langchain_core.messages import AIMessage
from langchain_core.utils.function_calling import convert_to_openai_tool
from PIL import Image
import pytest

from app import image_references
from app.skill_tools import SkillToolRegistry


@pytest.fixture
def review_tool(monkeypatch):
    from app.runtime import runtime

    root = Path(__file__).resolve().parents[1]
    registry = SkillToolRegistry(SimpleNamespace(agent_filesystem_root=str(root), agent_skills_paths=('skills',)))
    assert registry.tools_for(()) == []
    tool, = registry.tools_for(('short-drama-production',))
    module = sys.modules[tool.__module__]
    state = SimpleNamespace(calls=[], options=[], structured_options=[], payload=None, responses=[], failure=None)

    def invoke(messages, **kwargs):
        state.calls.append((messages, kwargs))
        if state.failure:
            raise state.failure
        payload = state.responses.pop(0) if state.responses else state.payload
        raw = AIMessage(content=payload)
        try:
            return dict(raw=raw, parsed=module.Review.model_validate(json.loads(payload)), parsing_error=None)
        except ValueError as exc:
            return dict(raw=raw, parsed=None, parsing_error=exc)

    def with_structured_output(schema, **options):
        state.structured_options.append((schema, options))
        return SimpleNamespace(invoke=invoke)

    def create_model(**options):
        state.options.append(options)
        return SimpleNamespace(model_name='default-vision-llm', with_structured_output=with_structured_output)

    monkeypatch.setattr(runtime, 'create_model', create_model)
    monkeypatch.setattr(module, 'execution_scope', lambda: dict(user_id='alice', thread_id='chat', run_id='run'))
    monkeypatch.setattr(module, 'get_settings', lambda: SimpleNamespace(agent_model='default-llm'))
    output = BytesIO()
    Image.new('RGB', (1, 1), 'red').save(output, 'PNG')
    monkeypatch.setattr(image_references, '_read_workspace', lambda settings, path: output.getvalue())
    return tool, state


def candidate(index, decision='pass', *, scores=None, issues=None, edits=''):
    return dict(candidate_index=index, decision=decision,
                scores=scores or dict(identity=4, scene=4, composition=4, anatomy=4, motion_readiness=4),
                issues=issues or [], edit_instructions=edits)


def test_visual_review_sends_images_to_fresh_default_model_and_selects_passed_candidate(review_tool):
    tool, state = review_tool
    state.payload = json.dumps({'candidates': [
        candidate(1, 'revise', issues=['右手畸形'], edits='保留人物与场景，修正右手'), candidate(2)]})
    result = tool(['/workspace/candidate-1.png', '/workspace/candidate-2.png'],
                  '参考图1为锁定人设；两张候选图须保持相同人物服装', ['/workspace/character.png'])
    assert state.options == [{'temperature': 0}]
    assert state.structured_options[0][1] == {'method': 'function_calling', 'include_raw': True}
    assert len(state.calls) == 1 and len(state.calls[0][0]) == 2
    content = state.calls[0][0][1]['content']
    images = [block for block in content if block['type'] == 'image_url']
    assert len(images) == 3
    assert all(image['image_url']['url'].startswith('data:image/png;base64,') for image in images)
    assert state.calls[0][1]['config']['tags'] == ['nostream']
    assert state.calls[0][1]['stream'] is False
    assert result['selected_image'] == '/workspace/candidate-2.png'
    assert result['approved_images'] == ['/workspace/candidate-2.png']
    assert result['candidates'][0]['edit_instructions'] == '保留人物与场景，修正右手'
    assert len(result['candidates'][0]['sha256']) == 64
    assert result['references'][0]['path'] == '/workspace/character.png'
    assert convert_to_openai_tool(tool)['function']['name'] == 'review_storyboard_images'


@pytest.mark.parametrize('candidate_count,reference_count', [(6, 1), (4, 5), (9, 0)])
def test_review_sends_all_images_in_one_request_without_local_count_limits(
    review_tool, candidate_count, reference_count,
):
    tool, state = review_tool
    paths = [f'/workspace/candidate-{i}.png' for i in range(candidate_count)]
    references = [f'/workspace/reference-{i}.png' for i in range(reference_count)]
    state.payload = json.dumps({'candidates': [candidate(i + 1) for i in range(candidate_count)]})

    result = tool(paths, '逐张核对人设和构图', references)

    assert len(state.calls) == 1
    content = state.calls[0][0][1]['content']
    assert len([block for block in content if block['type'] == 'image_url']) == candidate_count + reference_count
    labels = [block['text'] for block in content[1:] if block['type'] == 'text']
    assert labels == ([f'参考图 {i + 1}' for i in range(reference_count)]
                      + [f'候选图 {i + 1}' for i in range(candidate_count)])
    assert result['approved_images'] == paths
    assert [item['path'] for item in result['references']] == references


def test_review_with_many_images_still_requires_a_result_for_every_candidate(review_tool):
    tool, state = review_tool
    state.payload = json.dumps({'candidates': [candidate(i) for i in range(1, 6)]})
    with pytest.raises(RuntimeError, match='缺少候选图'):
        tool([f'/workspace/candidate-{i}.png' for i in range(6)], '人设审核')


@pytest.mark.parametrize('result', [
    {'candidates': [candidate(1, scores=dict(identity=3, scene=5, composition=5, anatomy=5, motion_readiness=5))]},
    {'candidates': [candidate(1, issues=['五官与锁定人设不一致'])]},
    {'candidates': [candidate(1, edits='需要修正右手畸形，其他部分保留')]},
])
def test_low_score_or_unresolved_issue_prevents_pass_even_if_model_says_pass(review_tool, result):
    tool, state = review_tool
    state.payload = json.dumps(result)
    review = tool(['/workspace/candidate.png'], '人设与首帧审核')
    assert review['approved_images'] == [] and review['selected_image'] is None
    assert review['candidates'][0]['decision'] == 'revise'
    assert review['candidates'][0]['edit_instructions']


@pytest.mark.parametrize('payload', [
    'not JSON', '{"candidates": []}',
    json.dumps({'candidates': [candidate(1), candidate(1)]}),
    json.dumps({'candidates': [candidate(2)]}),
    json.dumps({'candidates': [dict(candidate(1), decision='approved')]}),
])
def test_incomplete_or_invalid_review_never_returns_approval(review_tool, payload):
    tool, state = review_tool
    state.payload = payload
    with pytest.raises(RuntimeError, match='未放行'):
        tool(['/workspace/candidate.png'], '人设审核')


def test_review_network_failure_does_not_leak_configuration_or_allow_generation(review_tool):
    tool, state = review_tool
    state.failure = RuntimeError('upstream secret credential')
    with pytest.raises(RuntimeError, match='未放行') as failure:
        tool(['/workspace/candidate.png'], '人设审核')
    assert 'secret' not in str(failure.value)


@pytest.mark.parametrize('images,criteria,references', [
    ([], '人设审核', []), ('/workspace/c.png', '人设审核', []),
    (['/workspace/c.png'], '', []), (['/workspace/c.png'], '人设审核', '/workspace/r.png'),
])
def test_invalid_review_requests_do_not_call_llm(review_tool, images, criteria, references):
    tool, state = review_tool
    with pytest.raises(ValueError):
        tool(images, criteria, references)
    assert state.calls == []


def test_invalid_structure_gets_one_correction_and_then_succeeds(review_tool):
    tool, state = review_tool
    state.responses = ['not JSON', json.dumps({'candidates': [candidate(1)]})]
    result = tool(['/workspace/candidate.png'], '人设审核')
    assert result['approved_images'] == ['/workspace/candidate.png']
    assert len(state.calls) == 2
    assert '上次结果未通过结构化校验' in state.calls[1][0][-1]['content']


def test_repeated_invalid_structure_stops_after_two_model_calls(review_tool):
    tool, state = review_tool
    state.payload = 'not JSON'
    with pytest.raises(RuntimeError, match='未放行'):
        tool(['/workspace/candidate.png'], '人设审核')
    assert len(state.calls) == 2


def test_actual_with_structured_output_parses_tool_arguments_and_accumulates_retry_usage(review_tool, monkeypatch):
    import httpx
    from langchain_openai import ChatOpenAI
    from app.runtime import runtime

    tool, _ = review_tool
    seen = []

    def respond(request):
        seen.append(json.loads(request.content))
        value = candidate(1, decision='invalid' if len(seen) == 1 else 'pass')
        return httpx.Response(200, json=dict(id=f'review-{len(seen)}', object='chat.completion',
            created=0, model='test-vision', choices=[dict(index=0, finish_reason='tool_calls', message=dict(
                role='assistant', content=None, tool_calls=[dict(id='call', type='function',
                    function=dict(name='Review', arguments=json.dumps({'candidates': [value]})))]))],
            usage=dict(prompt_tokens=7, completion_tokens=3, total_tokens=10)))

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        model = ChatOpenAI(model='test-vision', api_key='test-only', base_url='https://model.invalid/v1', http_client=client)
        monkeypatch.setattr(runtime, 'create_model', lambda **kwargs: model)
        result = tool(['/workspace/candidate.png'], '核对人设与构图')
    assert result['approved_images'] == ['/workspace/candidate.png']
    assert len(seen) == 2
    assert seen[0]['stream'] is False and 'streaming' not in seen[0]
    assert seen[0]['tool_choice']['function']['name'] == 'Review'
    assert seen[0]['tools'][0]['function']['parameters']['properties']['candidates']['type'] == 'array'
    assert result['usage'] == dict(input_tokens=14, output_tokens=6, total_tokens=20, cached_input_tokens=None)
