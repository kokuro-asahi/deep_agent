import React from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import App from '../src/App.jsx';
import { DRAMA_SKILL, parseProduction, readProduction } from '../src/drama.js';
import { deferred, jsonResponse, makeWorkspace, sse, streamResponse } from './helpers.js';

const thread = { thread_id: 'saved', active_skill_ids: [DRAMA_SKILL], title: '【短剧】末班车\n剧本原文', agent_role: 'director' };
const path = '/workspace/short-drama/末班车';
const listing = { entries: [{ kind: 'directory', path }] };
const data = { title: '末班车', aspect_ratio: '9:16', shots: [
  { id: 'S01', title: '雨夜', status: 'downloaded', video_path: '/workspace/clip.mp4', approved_image: 'rain.png' },
  { id: 'S02', title: '车站', status: 'rejected', candidate_images: ['a.png', 'b.png'],
    reference_image: '/workspace/person.png', review_note: '红伞颜色不一致' },
] };
function fixture(routes = {}) {
  const app = makeWorkspace({ routes: {
    '/_ui/v1/skills': () => jsonResponse({ skills: [{ id: DRAMA_SKILL, name: '短剧制作' }] }),
    '/_ui/v1/threads/mine': () => jsonResponse({ threads: [thread] }),
    '/_ui/v1/threads/saved/messages': () => jsonResponse({ messages: [], run_status: 'completed' }),
    '/_ui/v1/threads/saved/files/preview': () => jsonResponse({ kind: 'text', text: JSON.stringify(data) }),
    '/_ui/v1/threads/saved/files?': () => jsonResponse(listing),
    ...routes,
  } });
  render(<App workspace={app.workspace} />);
  return app;
}
const button = name => screen.getByRole('button', { name });
const create = async () => {
  fireEvent.click(await screen.findByRole('button', { name: '短剧创作' }));
  fireEvent.change(screen.getByLabelText('项目名称'), { target: { value: '末班车' } });
  fireEvent.change(screen.getByLabelText('消息内容'), { target: { value: '车站有一把红伞' } });
};
afterEach(() => { cleanup(); vi.useRealTimers(); });

describe('short drama studio', () => {
  it('creates a director thread with the production skill, text-only default and uploaded script', async () => {
    let body;
    const app = fixture({
      '/_ui/v1/attachments': () => jsonResponse({ type: 'file', url: 'https://example.test/script.md', source_file_id: 'abc' }),
      '/_ui/v1/runs': (_, options) => {
        body = JSON.parse(options.body);
        return new Response(sse('run.completed', { thread_id: 'saved' }));
      },
    });
    await create();
    fireEvent.change(screen.getByLabelText('画幅'), { target: { value: '16:9' } });
    fireEvent.change(screen.getByLabelText('上传素材'), { target: { files: [new File(['script'], 'script.md')] } });
    await screen.findByText(/已上传/);
    fireEvent.click(button('开始制作'));
    await screen.findByText('分镜工作台');
    expect(body).toMatchObject({ thread_id: null, agent_role: 'director', active_skill_ids: [DRAMA_SKILL] });
    expect(body.content[0].text).toMatch(/^【短剧】末班车\n.*\n画幅 16:9/);
    expect(body.content[0].text).toContain('不生成图片、音频或视频');
    expect(body.content[1].source_file_id).toBe('abc');
    expect(app.state().attachments).toEqual([]);
    fireEvent.click(button('新建对话'));
    expect(app.state()).toMatchObject({ studio: '', selectedSkills: [], agentRole: 'general_assistant' });
  });
  it('keeps the draft on submission failure and sends explicit video scope', async () => {
    const app = fixture({ '/_ui/v1/runs': () => jsonResponse({ error: { message: '服务不可用' } }, 503) });
    await create();
    fireEvent.change(screen.getByLabelText('制作范围'), { target: { value: '整集视频' } });
    fireEvent.click(button('开始制作'));
    await screen.findByText('服务不可用');
    expect(screen.getByLabelText('消息内容').value).toBe('车站有一把红伞');
    expect(app.state().messages[0].text).toContain('逐镜生成视频');
  });
  it('disables production if the skill is unavailable', async () => {
    fixture({ '/_ui/v1/skills': () => jsonResponse({ skills: [] }) });
    await create();
    expect(button('开始制作').disabled).toBe(true);
    expect(screen.getByText(/未找到短剧制作技能/)).toBeTruthy();
  });
  it('opens saved projects, previews private media and only drafts changes for the selected shot', async () => {
    const app = fixture();
    fireEvent.click(await screen.findByRole('button', { name: '末班车' }));
    const video = await screen.findByLabelText('雨夜');
    expect(video.getAttribute('src')).toBe('/_ui/v1/threads/saved/files/content?path=%2Fworkspace%2Fclip.mp4');
    expect(screen.getByLabelText('可用片段').value).toBe(1);
    fireEvent.click(button('需处理 1'));
    expect(screen.queryByLabelText('雨夜')).toBeNull();
    expect(screen.getByText('红伞颜色不一致')).toBeTruthy();
    fireEvent.click(button('图 2'));
    expect(screen.getByAltText('镜头图').getAttribute('src')).toMatch(/b.png$/);
    fireEvent.click(button('讨论这一镜'));
    expect(screen.getByLabelText('消息内容').value).toContain('仅针对镜头 S02');
    expect(app.fetchImpl.mock.calls.some(([url]) => url === '/_ui/v1/runs')).toBe(false);
    fireEvent.click(button('分镜工作台'));
    await screen.findByText('起草视频请求');
    fireEvent.click(button('起草视频请求'));
    expect(app.state().prompt).toContain('不要重复提交');
  });
  it('discards an old file request when leaving the project', async () => {
    const pending = deferred();
    const app = fixture({ '/_ui/v1/threads/saved/files/preview': () => pending.promise });
    fireEvent.click(await screen.findByRole('button', { name: '末班车' }));
    await waitFor(() => expect(app.fetchImpl.mock.calls.some(([url]) => url.includes('production.json'))).toBe(true));
    const signal = app.fetchImpl.mock.calls.find(([url]) => url.includes('production.json'))[1].signal;
    fireEvent.click(button('新建对话'));
    expect(signal.aborted).toBe(true);
    await act(async () => pending.resolve(jsonResponse({ text: JSON.stringify(data) })));
    expect(screen.queryByLabelText('镜头详情')).toBeNull();
    expect(app.state().studioFolder).toBe('');
  });
  it('refreshes saved shots during a run and stops polling on completion', async () => {
    const stream = streamResponse();
    const list = vi.fn(() => jsonResponse(listing));
    const app = fixture({ '/_ui/v1/threads/saved/files?': list, '/_ui/v1/runs': () => stream.response });
    await create();
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
    await act(async () => { fireEvent.click(button('开始制作')); });
    expect(screen.getByLabelText('雨夜')).toBeTruthy();
    const before = list.mock.calls.length;
    await act(async () => { await vi.advanceTimersByTimeAsync(8000); });
    expect(list).toHaveBeenCalledTimes(before + 1);
    await act(async () => { stream.push(sse('run.completed', { thread_id: 'saved' })); stream.close(); });
    expect(app.state().busy).toBe(false);
    await act(async () => { await vi.advanceTimersByTimeAsync(16000); });
    expect(list).toHaveBeenCalledTimes(before + 2);
  });
  it('shows text-only shots, opens project documents and preserves selected shots across chat', async () => {
    const shots = [{ id: 'A', title: '进站', description: '车灯渐亮' }, { id: 'B', title: '出站', description: '车门关闭' }];
    const app = fixture({ '/_ui/v1/threads/saved/files/preview': url => jsonResponse({
      kind: 'text', text: url.includes('script.md') ? '# 车站剧本' : JSON.stringify({ shots }),
    }) });
    fireEvent.click(await screen.findByRole('button', { name: '末班车' }));
    fireEvent.click(await screen.findByRole('button', { name: /车门关闭/ }));
    fireEvent.click(button('剧本'));
    expect(await screen.findByText('车站剧本')).toBeTruthy();
    fireEvent.click(button('收起工作区文件'));
    fireEvent.click(button('起草分镜图请求'));
    expect(app.state().prompt).toContain('不提交视频');
    fireEvent.click(button('分镜工作台'));
    expect(await screen.findByRole('heading', { name: '出站' })).toBeTruthy();
  });
  it('treats a malformed file as recoverable and never constructs media links outside the workspace', async () => {
    const json = vi.fn().mockResolvedValueOnce(listing).mockResolvedValueOnce({ text: '{' });
    expect((await readProduction(json, 'abc', '', new AbortController().signal)).error).toContain('无法解析');
    const parsed = parseProduction({ shots: [{ id: 's', status: 'downloaded', video_path: 'https://bad.test/x.mp4',
      candidate_images: ['../img.png', 'data:image/png', '/other/img.png', 'ok.jpg', '/workspace/art.png'] }] }, path);
    expect(parsed.shots[0]).toMatchObject({ images: [path + '/ok.jpg', '/workspace/art.png'], video: '', tone: 'warn' });
    expect(() => parseProduction({ shots: [{ id: 'same' }, { id: 'same' }] }, path)).toThrow('重复');
  });
});
