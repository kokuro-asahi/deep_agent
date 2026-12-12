import React from 'react';
import { afterEach, expect, it, vi } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';
import { Messages, ToolMessage } from '../src/components/Messages.jsx';

afterEach(cleanup);

it('announces model failures with recovery guidance and a diagnostic reference', () => {
  render(<Messages threadId="chat" messages={[{ id: 1, role: 'error', runId: 'run-400',
    text: '模型调用失败（HTTP 400）：请求参数无效。上游错误：<script>bad()</script>',
    error: { code: 'MODEL_PROVIDER_FAILED', retryable: false } }]} />);
  const alert = screen.getByRole('alert');
  expect(alert.textContent).toContain('模型调用失败');
  expect(alert.textContent).toContain('请先处理上述问题，再重新发送请求。');
  expect(alert.textContent).toContain('排查编号：run-400');
  expect(alert.textContent).toContain('<script>bad()</script>');
  expect(alert.querySelector('script')).toBeNull();
});

it('shows incomplete activity without a running spinner or a success checkmark', () => {
  render(<Messages threadId="chat" onInspectActivity={vi.fn()} messages={[
    { id: 1, role: 'tool', status: 'completed', data: { tool_type: 'read_file' } },
    { id: 2, role: 'tool', status: 'interrupted', data: { tool_type: 'generate_image' } },
    { id: 3, role: 'error', text: '连接已中断' },
  ]} />);
  const activity = screen.getByRole('button', { name: /执行记录未完整返回 2 项操作/ });
  expect(activity.textContent).not.toContain('正在执行');
  expect(activity.textContent).not.toContain('✓');
});

it.each(['generate_image', 'task', 'bocha_search', 'search_enterprise_policy'])(
  'explains an unconfirmed %s result without claiming failure or completion', (tool) => {
    render(<ToolMessage message={{ status: 'interrupted', data: { tool_type: tool } }} />);
    expect(screen.getByText(/结果未确认/)).toBeTruthy();
    expect(screen.getByText(/未收到工具执行结果，完成情况未确认/)).toBeTruthy();
    expect(screen.queryByText('已完成')).toBeNull();
    expect(screen.queryByText('工具调用失败')).toBeNull();
  },
);
