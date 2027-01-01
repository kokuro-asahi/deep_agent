"""Exercise startup-time environment overrides without changing the parent process."""
import os
import subprocess
import sys
from pathlib import Path


def test_long_config_overrides():
    root = Path(__file__).resolve().parents[1]
    env = dict(os.environ, PYTHONPATH=str(root),
               LONG_DOCUMENT_SPLIT_THRESHOLD="42", LONG_DOCUMENT_CHUNK_CHARS="1200",
               LONG_DOCUMENT_MAX_CALLS="2", LONG_DOCUMENT_SUMMARY_CHARS="190",
               LONG_DOCUMENT_EXTRACT_CHARS="900", LONG_DOCUMENT_MERGE_CHARS="250",
               LONG_DOCUMENT_MERGE_GROUP_SIZE="2", DOCUMENT_MEMORY_QUERY_LIMIT="1",
               DOCUMENT_MEMORY_QUERY_CHARS="500", DOCUMENT_EVIDENCE_CHARS="21",
               DOCUMENT_MEMORY_MAX_JOBS="1", ACTIVE_CONTEXT_RETAIN_CHARS="0",
               LONG_WRITING_TARGET_CHARS="300", LONG_WRITING_MAX_TARGET_CHARS="220",
               LONG_WRITING_MAX_SECTIONS="3", LONG_WRITING_MAX_CALLS="1",
               LONG_WRITING_PREVIOUS_CHARS="0", LONG_WRITING_STATE_CHARS="50",
               LONG_WRITING_MAX_RETRIES="0")
    subprocess.run([sys.executable, __file__], cwd=root, env=env, check=True, timeout=30)


if __name__ == "__main__":
    from test_long_document import Workspace, Model, PATH
    from app.long_document import make_tools, DocumentError
    from app.long_writing import writing_tool, validate_plan, Part, write_document
    from app.document_memory import search
    from app.model_messages import to_model_message
    from app.config import Settings
    from langchain_core.messages import AIMessage
    import json

    assert Settings.active_context_retain_chars == 0
    file = dict(type="file", parsed_document=dict(status="ready", estimated_tokens=43))
    assert 'process_long_document' in str(to_model_message('user', [file]))
    ws, model = Workspace("甲"*3500), Model()
    run, read = make_tools(ws, model, 50000)
    args = dict(file_path=PATH, objective='剧情', extraction_requirements=['情节'])
    first = run.invoke(args)
    assert first['total_chunks'] == 3 and first['completed_chunks'] == 2
    assert '95 字' in model.calls[0][0][1]
    assert read.invoke(dict(job_id=first['job_id'], chunk=1))['next_offset'] == 21
    assert run.invoke(args)['level'] == 1
    assert run.invoke(args)['status'] == 'completed'
    assert len(model.calls) == 6
    assert search({'records':[{},{}]}, '', None, 0)[1] == 1

    class Writer:
        calls = []
        def invoke(self, messages, config):
            self.calls.append(json.loads(messages[1][1]))
            if "draft" in self.calls[-1]:
                return AIMessage(content='{"issues":[]}')
            return AIMessage(content='{"body":"开篇","state":"继续"}')
    m = Writer()
    write = writing_tool(ws, m, 50000)
    partial = write.invoke(dict(brief='写作', sections=['甲','乙']))
    assert m.calls[0]['target_chars'] == 220 and partial['stage'] == 'review'
    assert Part.model_json_schema()['properties']['state']['maxLength'] == 50
    assert len(m.calls) == 1
    try:
        validate_plan(['甲','乙','丙','丁'])
    except ValueError:
        pass
    else:
        raise AssertionError("section limit was ignored")

    next_step = write.invoke(dict(job_id=partial['job_id']))
    assert next_step['stage'] == 'write'
    write.invoke(dict(job_id=partial['job_id']))
    assert m.calls[-1]['previous_end'] == ''

    class Invalid(Writer):
        def invoke(self, messages, config):
            self.calls.append(None)
            return AIMessage(content='invalid')
    bad = Invalid()
    bad.calls = []
    try:
        write_document(Workspace(""), bad, brief='测试', max_calls=3)
    except DocumentError:
        assert len(bad.calls) == 1
    else:
        raise AssertionError("invalid plan passed")
