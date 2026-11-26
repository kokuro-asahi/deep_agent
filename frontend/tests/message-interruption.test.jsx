import React from 'react';
import { afterEach, expect, it, vi } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';
import { Messages, ToolMessage } from '../src/components/Messages.jsx';

afterEach(cleanup);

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
