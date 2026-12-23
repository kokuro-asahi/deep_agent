import React from 'react';

const phases = {
  preparing: '准备任务', waiting: '等待模型首个片段', streaming: '接收模型输出',
  tools: '执行工具', processing: '处理返回结果', finalizing: '校验与交付',
};

function duration(ms) {
  if (ms > 0 && ms < 1000) return '< 1 秒';
  const seconds = Math.max(0, Math.floor(ms / 1000));
  if (seconds < 60) return `${seconds} 秒`;
  return `${Math.floor(seconds / 60)} 分 ${seconds % 60} 秒`;
}

function metrics(task) {
  const m = task.monitor;
  const live = ['running', 'cancelling'].includes(task.status);
  const end = !live && task.completed_at ? Date.parse(task.completed_at) : m.observed_at_ms;
  const quiet = end - (m.last_chunk_at_ms ?? m.model_started_at_ms);
  const modelActive = ['waiting', 'streaming'].includes(m.phase);
  const silent = modelActive && quiet >= 30000;
  const expired = live && m.lease_valid === false;
  const phase = phases[m.phase] || '执行中';
  let label = phase;
  if (expired) label = '执行进程心跳过期';
  else if (silent) label = m.phase === 'waiting' ? '仍在等待首个片段' : '暂未收到新片段';
  return { live, end, quiet, silent, expired, label, phase };
}

export function subtaskStatus(task) {
  if (!task.monitor?.started_at_ms || task.status !== 'running') return null;
  return metrics(task).label;
}

export default function SubagentMonitor({ task }) {
  const m = task.monitor;
  if (!m?.started_at_ms) {
    if (!task.created_at || !task.completed_at) return null;
    return <section className="subtask-monitor" aria-label="历史统计">
      <header><strong>含排队用时</strong><span>{duration(Date.parse(task.completed_at) - Date.parse(task.created_at))}</span></header>
      {task.usage?.output_tokens != null && <p>已结算输出 {task.usage.output_tokens.toLocaleString()} tokens</p>}
    </section>;
  }
  const { live, end, quiet, silent, expired, label, phase } = metrics(task);
  const last = m.model_ended_at_ms ?? end;
  const tools = m.tool_limit > 0 ? `${m.tool_calls} / ${m.tool_limit}` : m.tool_calls;
  return <section className="subtask-monitor" aria-label="运行监控">
    <header><strong>{live ? label : `结束前 · ${phase}`}</strong>
      <span>{live ? '已运行' : '用时'} {duration(end - m.started_at_ms)}</span></header>
    {m.phase === 'tools' && <p>{m.tools.join('、')} · {duration(end - m.tools_started_at_ms)}</p>}
    {expired && <p className="monitor-warning">执行进程未按时续约，等待服务确认状态。</p>}
    {silent && !expired && <p className="monitor-warning">{live ? '已' : '结束前'}连续 {duration(quiet)} 未收到模型输出片段</p>}
    <dl>
      {!!m.model_calls && <>
        <dt>第 {m.model_calls} 次模型请求</dt><dd>{duration(last - m.model_started_at_ms)}</dd>
        {m.first_chunk_at_ms != null && <>
          <dt>首个片段耗时</dt><dd>{duration(m.first_chunk_at_ms - m.model_started_at_ms)}</dd>
          <dt>本次接收片段</dt><dd>{m.chunks.toLocaleString()}</dd>
          <dt>最近片段</dt><dd>{!live ? '结束前 ' : ''}{duration(end - m.last_chunk_at_ms)}{live ? '前' : ''}</dd>
        </>}
      </>}
      <dt>已结算输出</dt><dd>{task.usage?.output_tokens ? `${task.usage.output_tokens.toLocaleString()} tokens` : '暂无统计'}</dd>
      {m.last_tokens_per_second != null && <><dt>上次请求均速</dt><dd>{m.last_tokens_per_second} tokens/s</dd></>}
      <dt>已执行工具</dt><dd>{tools}</dd>
      {!!m.retries && <><dt>已报告重试</dt><dd>{m.retries} 次</dd></>}
      {live && m.lease_valid != null && <><dt>进程心跳</dt><dd>{expired ? '已过期' : '正常'}</dd></>}
    </dl>
  </section>;
}
