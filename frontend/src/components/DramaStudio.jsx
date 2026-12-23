import React, { useEffect, useRef, useState } from 'react';
import { DRAMA_SKILL, isDramaThread, projectTitle, SCOPES } from '../drama.js';
import { planSummary, STATUS_LABELS } from '../workspace.js';
import { workspaceFileUrl } from './WorkspaceFilePreview.jsx';
import { TaskPlan } from './Messages.jsx';

const icons = {
  film: 'M3 10h18v10H3z M3 10l-1-5 18-3 1 5-18 3 M6 5l3 4 M13 4l3 4 M10 13l4 2-4 2z',
  panel: 'M3 4h18v16H3z M9 4v16 M5.5 8h1 M5.5 12h1',
  attach: 'M8 13l7-7a3 3 0 0 1 4 4l-9 9a5 5 0 0 1-7-7l9-9 M7 14l-1 1a1 1 0 0 0 2 2l8-8',
  arrow: 'M4 12h16m-6-6 6 6-6 6',
  chat: 'M20 17H9l-5 4V5h16z M8 9h8m-8 4h5',
  refresh: 'M20 11a8 8 0 1 0-2 6M20 5v6h-6',
  image: 'M3 4h18v16H3z M3 16l6-6 5 5 3-3 4 4 M16 8h.1',
  play: 'M6 4l13 8-13 8z',
};

export function StudioIcon({ name }) {
  return <svg className="studio-icon" viewBox="0 0 24 24" aria-hidden="true"><path d={icons[name]} /></svg>;
}

const defaults = { title: '', scope: '文字分镜', aspect: '9:16', style: '电影写实', duration: '30 秒', sound: '无音轨' };
const options = [
  ['scope', '制作范围', Object.keys(SCOPES)],
  ['aspect', '画幅', ['9:16', '16:9', '1:1']],
  ['style', '视觉风格', ['电影写实', '二维动画', '三维动画', '水墨国风', '跟随剧本']],
  ['duration', '目标时长', ['30 秒', '60 秒', '90 秒', '按剧本安排']],
  ['sound', '声音方案', ['无音轨', '使用所附音频']],
];

export function DramaHome({ state, workspace, Composer, promptRef }) {
  const [form, setForm] = useState(defaults);
  const projects = state.threads.filter(isDramaThread);
  const available = state.skills.some(skill => skill.id === DRAMA_SKILL);
  const last = state.messages.at(-1);
  const set = (key, value) => setForm({ ...form, [key]: value });
  return <div className="studio-scroll">
    <div className="studio-home">
      <header className="studio-hero">
        <small><StudioIcon name="film" />导演助手　/　短剧制作</small>
        <h1>新建短剧</h1><p>从一个创意或一份剧本出发，逐镜完成你的故事。</p>
      </header>
      <Composer state={state} workspace={workspace} promptRef={promptRef} drama={form} unavailable={!available}>
        <fieldset className="studio-options" disabled={state.busy}>
          <input aria-label="项目名称" placeholder="项目名称（可选）" value={form.title} maxLength={50}
            onChange={event => set('title', event.target.value)} />
          {options.map(([key, label, items]) => <label key={key}>{label}
            <select value={form[key]} onChange={event => set(key, event.target.value)}>
              {items.map(item => <option key={item}>{item}</option>)}
            </select>
          </label>)}
        </fieldset>
        <p className="scope-hint">{SCOPES[form.scope]}{form.scope !== defaults.scope && ' 将使用生成额度。'}</p>
      </Composer>
      {!available && <div className="studio-warning" role="status">{state.skillsError || '未找到短剧制作技能，请检查服务端技能配置。'}
        <button type="button" onClick={workspace.loadSkills}>重新加载</button></div>}
      {last?.role === 'error' && <p className="studio-warning" role="alert">{last.text}</p>}
      <div className="studio-row"><h2>最近的短剧</h2><button type="button" onClick={workspace.loadThreads}>
        <StudioIcon name="refresh" />刷新项目</button></div>
      {state.threadsError ? <p role="alert">{state.threadsError}</p> : projects.length
        ? <div className="studio-projects">{projects.map(thread => <button key={thread.thread_id} type="button"
          onClick={() => workspace.openThread(thread)}><StudioIcon name="film" />
          <span><strong>{projectTitle(thread.title)}</strong><small>
            {thread.updated_at ? thread.updated_at.slice(0, 10) + ' 更新' : '打开分镜工作台'}</small></span>
          <StudioIcon name="arrow" /></button>)}</div>
        : <p className="studio-muted">创建后，可以在这里继续制作，也可以从左侧最近对话打开。</p>}
    </div>
  </div>;
}

function useProduction(workspace, state) {
  const folder = useRef(state.studioFolder);
  const [revision, setRevision] = useState(0);
  const [record, setRecord] = useState({ loading: true });
  useEffect(() => {
    if (!state.threadId || state.loggingOut) return;
    const controller = new AbortController();
    const { signal } = controller;
    let timer;
    async function refresh() {
      try {
        const result = await workspace.readProduction(folder.current, signal);
        if (!signal.aborted) {
          if (!folder.current && result.folder) {
            folder.current = result.folder;
            workspace.configure({ studioFolder: result.folder });
          }
          setRecord(prev => ({
            ...result,
            project: result.project || (result.error && prev.folder === result.folder ? prev.project : null),
          }));
        }
      } catch (error) {
        if (!signal.aborted && error.name !== 'AbortError') setRecord(prev => ({
          ...prev, loading: false, error: error.message, project: error.status === 403 ? null : prev.project,
        }));
      }
      if (state.busy && !signal.aborted) timer = setTimeout(refresh, 8000);
    }
    refresh();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [workspace, state.threadId, state.busy, state.loggingOut, revision]);
  return { ...record, refresh() { setRevision(value => value + 1); },
    choose(value) {
      folder.current = value;
      workspace.configure({ studioFolder: value, studioShot: '' });
      setRecord({ loading: true }); setRevision(n => n + 1);
    } };
}

function Still({ src, alt }) {
  const [broken, setBroken] = useState('');
  return src && broken !== src ? <img loading="lazy" src={src} alt={alt} onError={() => setBroken(src)} />
    : <span className="studio-placeholder"><StudioIcon name="image" />{src ? '图片不可用' : '暂无画面'}</span>;
}

function ShotDetails({ shot, url, draft, disabled }) {
  const [index, setIndex] = useState(0);
  const chosen = shot.images[index] || shot.images[0];
  return <aside className="studio-detail" aria-label="镜头详情">
    <div className="studio-row"><code>{shot.id}</code><span className={'shot-status ' + shot.tone}>{shot.label}</span></div>
    <h2>{shot.title}</h2>
    <small>{[shot.scene, shot.camera, shot.duration && shot.duration + ' 秒'].filter(Boolean).join(' · ')}</small>
    <h3>画面与动作</h3><p>{shot.description || '暂无描述'}</p>
    {shot.dialogue && <><h3>对白</h3><p>{shot.dialogue}</p></>}
    {(chosen || shot.reference) && <div className="studio-pair">
      {[[shot.reference, '锁定参考'], [chosen, '镜头图']].map(([src, label]) => src && <a key={label}
        href={url(src)} target="_blank" rel="noreferrer"><Still src={url(src)} alt={label} />{label} ↗</a>)}
    </div>}
    {shot.images.length > 1 && <div className="studio-choices">{shot.images.map((src, i) =>
      <button type="button" key={src} aria-pressed={src === chosen} onClick={() => setIndex(i)}>图 {i + 1}</button>)}</div>}
    {shot.note && <><h3>审核与备注</h3><p>{shot.note}</p></>}
    {shot.video && <><h3>镜头视频</h3><video controls playsInline preload="metadata" aria-label={shot.title} src={url(shot.video)} />
      <a href={url(shot.video, true)} download>下载片段</a></>}
    <button className="studio-primary" type="button" disabled={disabled} onClick={() => draft(
      '仅针对镜头 ' + shot.id + '，保留其他镜头和已有版本。请先给出修改方案，不要提交新的生成任务。我的修改要求：'
    )}><StudioIcon name="chat" />讨论这一镜</button>
  </aside>;
}

export function Storyboard({ state, workspace }) {
  const record = useProduction(workspace, state);
  const { project, folder, folders } = record;
  const [issues, setIssues] = useState(false);
  const shots = project?.shots || [];
  const ready = shots.filter(s => s.video && s.tone === 'ok').length;
  const drawn = shots.filter(s => s.images.length).length;
  const warnings = shots.filter(s => s.tone === 'warn');
  const visible = issues ? warnings : shots;
  const active = visible.find(s => s.id === state.studioShot) || visible[0];
  const thread = state.threads.find(t => t.thread_id === state.threadId);
  const title = project?.title || projectTitle(thread?.title || state.messages.find(m => m.role === 'user')?.text);
  const last = state.messages.at(-1);
  const url = (path, download) => workspaceFileUrl(state.threadId, path, download);
  const locked = state.busy || state.threadLoading || state.loggingOut;
  const draft = text => workspace.toggleStudio((folder ? '当前项目目录：' + folder + '。' : '') + text);
  const preview = name => {
    workspace.setWorkspaceFilesOpen(true);
    void workspace.openWorkspaceFile(folder + '/' + name);
  };
  const progress = state.status === 'completed' ? '本轮对话已结束' : STATUS_LABELS[state.status];
  return <div className="studio-scroll">
    <div className="studio-board">
      <div className="studio-row">
        <h1>{title}</h1>
        <div className="studio-controls">
          {folders?.length > 1 && <select aria-label="项目目录" value={folder} onChange={event => {
            setIssues(false); record.choose(event.target.value);
          }}>{folders.map(path => <option key={path} value={path}>{path.split('/').pop()}</option>)}</select>}
          <button type="button" onClick={record.refresh}><StudioIcon name="refresh" />刷新分镜</button>
          {!locked && <button type="button" onClick={() => draft('请核对制作记录和已有视频任务，只汇报进度及待办，不要重复提交或生成新素材。')}>起草进度查询</button>}
          {state.busy && <button type="button" disabled={state.cancelBusy || state.runId === '-' || state.status === 'cancelling'}
            onClick={workspace.cancelRun}>停止本轮任务</button>}
        </div>
      </div>
      {folder && <div className="studio-stages">
        <div className="studio-controls" aria-label="项目资料">
          <button type="button" onClick={() => preview('script.md')}>剧本</button>
          <button type="button" onClick={() => preview('bible.md')}>角色与场景</button>
          <button type="button" onClick={() => preview('shots.md')}>分镜表</button>
        </div>
        {!!shots.length && !locked && !record.error && <div className="studio-controls">
          {drawn < shots.length && <button type="button" onClick={() => draft(
            '请沿用已有分镜和锁定人设，仅为缺少画面的镜头生成并审核分镜图，更新制作记录，不提交视频。'
          )}>起草分镜图请求</button>}
          {drawn > 0 && ready < shots.length && <button type="button" onClick={() => draft(
            '请先核对制作记录与已有任务，续做已审核通过且未提交的镜头视频，下载并核查片段。不要重复提交或重提状态不明的任务。'
          )}>起草视频请求</button>}
        </div>}
      </div>}
      <div className="studio-progress" role="status">
        <span className={state.busy ? 'live' : ''}>{state.threadLoading ? '正在读取对话…' : progress}</span>
        <span>{state.busy ? planSummary(state.plan) : '显示最近保存的制作记录'}</span>
        <button type="button" onClick={() => workspace.toggleStudio()}>查看对话 <StudioIcon name="arrow" /></button>
      </div>
      {state.plan.todos.length > 0 && <details className="studio-plan"><summary>执行计划 · {planSummary(state.plan)}</summary>
        <TaskPlan plan={state.plan} /></details>}
      {state.streamError && <div className="studio-warning" role="alert">{state.streamError}
        <button type="button" onClick={() => workspace.openThread(thread || {
          thread_id: state.threadId, agent_role: state.agentRole, active_skill_ids: state.selectedSkills,
        })}>重新连接</button></div>}
      {state.cancelError && <p className="studio-warning" role="alert">{state.cancelError}</p>}
      {last?.role === 'error' && <p className="studio-warning" role="alert">{last.text}</p>}
      {record.error && <p className="studio-warning" role="alert">{record.error}{project && ' 当前仍显示上次读取的记录。'}</p>}
      {project?.finalVideo && <details className="studio-film"><summary>查看成片</summary>
        <video controls playsInline preload="none" aria-label="成片" src={url(project.finalVideo)} />
        <a href={url(project.finalVideo, true)} download>下载成片</a></details>}
      {shots.length ? <div className="studio-layout">
        <section className="studio-shots">
          <div className="studio-row"><h2>镜头列表 <small>{project.aspect}</small></h2>
            <div className="studio-controls">
              <button type="button" aria-pressed={!issues} onClick={() => setIssues(false)}>全部 {shots.length}</button>
              <button type="button" aria-pressed={issues} onClick={() => setIssues(true)}>需处理 {warnings.length}</button>
            </div>
          </div>
          <div className="studio-count">已有画面 {drawn} / {shots.length}　视频片段 {ready} / {shots.length}
            <progress aria-label="可用片段" max={shots.length} value={ready} />
          </div>
          <div className={'studio-grid' + (!drawn ? ' script-only' : project.aspect === '16:9' ? ' landscape' : project.aspect === '1:1' ? ' square' : '')}>
            {visible.map(shot => <button className="studio-shot" key={shot.id} type="button"
              aria-pressed={shot.id === active?.id} onClick={() => workspace.configure({ studioShot: shot.id })}>
              <span className="studio-frame">
                {!shot.images.length && shot.description ? <span className="studio-excerpt">
                  <small>{[shot.scene, shot.camera].filter(Boolean).join(' · ')}</small><span>{shot.description}</span>
                </span> : <Still src={shot.images[0] && url(shot.images[0])} alt="" />}
                <code>{shot.id}</code>{shot.duration && <time>{shot.duration}s</time>}
                {shot.video && <StudioIcon name="play" />}
              </span>
              <strong>{shot.title}</strong><span className={'shot-status ' + shot.tone}>{shot.label}</span>
            </button>)}
          </div>
          {!visible.length && <p className="studio-muted">当前没有需要处理的镜头。</p>}
        </section>
        {active && <ShotDetails key={folder + active.id} shot={active} url={url} draft={draft} disabled={locked} />}
      </div> : <div className="studio-empty">
        <StudioIcon name="film" />
        <h2>{record.loading ? '正在读取分镜…' : state.busy ? '等待导演助手保存分镜' : '暂无可展示的分镜'}</h2>
        {state.busy ? <p>制作期间每 8 秒更新一次，可以在导演对话中查看实时回复。</p>
          : !record.loading && <><p>在工作区查看剧本与制作记录，或让导演助手整理已有分镜。</p>
            <button type="button" className="studio-primary" disabled={locked} onClick={() => draft(
              '请根据现有项目整理文字分镜，按短剧制作技能的字段规范保存 production.json，保留所有已有素材和生成记录，不生成新的图片或视频。'
            )}>起草整理请求 <StudioIcon name="arrow" /></button></>}
      </div>}
      {last?.role === 'assistant' && last.text && <div className="studio-reply"><strong>导演助手</strong><p>{last.text}</p>
        <button type="button" onClick={() => workspace.toggleStudio()}>查看完整回复</button></div>}
    </div>
  </div>;
}
