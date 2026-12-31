-- PostgreSQL 只读查询。整段执行，仅需替换下方 run_id。时间为北京时间，单位为秒。
-- 02 按结束时间查看报错链，未结束事件使用开始时间。后续尝试状态仅跟踪模型请求重试。
-- 错误摘录可能含业务内容，对外分享前请脱敏。
-- 04 的覆盖时间已合并同类并行区间，跨类别仍可重叠。05 的累计秒数只衡量工作量。
-- 06 只列最慢的 20 次调用，07 列出最后 12 次调用。主代理 task 包含等待子任务的时间。
WITH target(run_id) AS (
    VALUES ('run_75a875e2ab874355800e08b44e137666'::text)
), r AS (
    SELECT a.run_id, a.created_at AS t0, coalesce(a.completed_at, now()) AS t1,
           a.status, a.error, a.usage, a.budget_tools, a.budget_tokens
    FROM agent_runs a JOIN target USING (run_id)
), e AS (
    SELECT l.id, l.event_name AS name, l.event_type AS kind, l.status,
           l.request_id, l.duration_ms AS ms, l.input_summary AS i, l.output_summary AS o,
           coalesce(l.input_summary->>'task_id',l.input_summary->>'agent',
                    CASE WHEN l.event_type <> 'run' THEN 'main' END) AS actor,
           l.input_summary->>'tool_name' AS tool,
           coalesce((l.input_summary->>'started_at')::timestamptz,
                    l.created_at - coalesce(l.duration_ms,0)*interval '1 ms') AS t0,
           coalesce((l.input_summary->>'ended_at')::timestamptz,
                    CASE WHEN l.status NOT IN ('running','started') THEN l.created_at END) AS t1,
           (l.output_summary->>'first_chunk_ms')::numeric AS first_ms,
           (l.output_summary->>'retry_wait_ms')::numeric AS wait_ms,
           left(coalesce(nullif(l.output_summary->>'upstream_error',''), l.error->>'message',
                         l.error::text),1000) AS err,
           coalesce(l.output_summary->>'exception_type', l.error->>'type', l.error->>'code') AS err_type
    FROM agent_event_logs l JOIN target USING (run_id)
), children AS (
    SELECT s.task_id, s.agent_name, s.status, s.error, s.created_at, s.started_at, s.completed_at,
           s.monitor, s.tool_call_id,
           coalesce(s.started_at,s.completed_at,now()) AS queue_end,
           coalesce(s.completed_at,now()) AS end_time
    FROM agent_subtasks s JOIN target p ON s.parent_run_id=p.run_id
), calls AS (
    SELECT e.*, CASE WHEN name='model.call' THEN 'LLM'
                     ELSE '工具 '||coalesce(tool,'unknown') END AS item,
           CASE WHEN i->>'task_id' IS NULL AND i->>'agent' IS NULL THEN '未知'
                WHEN i->>'task_id' IS NOT NULL THEN 'subagent' ELSE i->>'agent' END AS role_name,
           jsonb_strip_nulls(jsonb_build_object(
             'event_id',id,'模型调用',i->>'model_call_id','工具调用',i->>'tool_call_id',
             '首包秒',round(first_ms/1000,3),'首包后秒',round((ms-first_ms)/1000,3),
             '重试来源',i->>'retry_of','退避秒',round(nullif(wait_ms,0)/1000,3),
             'HTTP',o->'http_status','异常',err_type,'错误',err)) AS info
    FROM e WHERE name IN ('model.call','tool.execution')
), retries AS (
    SELECT i->>'retry_of' AS original_id,
           jsonb_agg(jsonb_build_object('状态',status,'调用',i->>'model_call_id',
                      '退避秒',round(wait_ms/1000,3)) ORDER BY t0) AS attempts
    FROM calls WHERE i->>'retry_of' IS NOT NULL GROUP BY i->>'retry_of'
), spans AS (
    SELECT CASE WHEN name='model.call' THEN 'LLM'
                WHEN tool='task' THEN 'task 调度及等待' ELSE '其他工具' END AS label,
           t0,t1 FROM calls
    UNION ALL SELECT '子任务排队',created_at,queue_end FROM children
    UNION ALL SELECT '子任务执行',started_at,end_time FROM children
), clipped AS (
    SELECT label,greatest(s.t0,r.t0) AS a, least(s.t1,r.t1) AS b
    FROM spans s CROSS JOIN r
    WHERE s.t0 IS NOT NULL AND s.t1 IS NOT NULL AND s.t1>r.t0 AND s.t0<r.t1 AND s.t1>s.t0
), prior AS (
    SELECT *,max(b) OVER (PARTITION BY label ORDER BY a,b ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING) AS prev
    FROM clipped
), coverage AS (
    SELECT label,sum(extract(epoch FROM b-greatest(a,coalesce(prev,a)))) FILTER (WHERE prev IS NULL OR b>prev) AS seconds
    FROM prior GROUP BY label
), report(section,ts,actor,item,status,seconds,detail) AS (
    SELECT '01 主任务',r.t0,'main',p.run_id,coalesce(r.status,'未找到该任务'),
           extract(epoch FROM r.t1-r.t0),
           jsonb_strip_nulls(jsonb_build_object('错误',r.error,'结束时间',
             CASE WHEN r.status NOT IN ('running','cancelling') THEN r.t1 AT TIME ZONE 'Asia/Shanghai' END,
             'usage',r.usage,'预算计数工具',r.budget_tools,'预算计数tokens',r.budget_tokens,
             '事件数',(SELECT count(*) FROM e),'子任务数',(SELECT count(*) FROM children)))
    FROM target p LEFT JOIN r USING (run_id)
    UNION ALL
    SELECT '02 异常',coalesce(t1,t0),actor,concat_ws(' / ',name,tool),status,ms/1000.0,
           jsonb_strip_nulls(jsonb_build_object('错误',err,'类型',err_type,'HTTP',o->'http_status',
               '模型调用',i->>'model_call_id','工具调用',i->>'tool_call_id','请求',request_id,
               'event_id',id,'重试来源',i->>'retry_of','退避秒',round(nullif(wait_ms,0)/1000,3),
               '后续尝试',retries.attempts))
    FROM e LEFT JOIN retries ON retries.original_id=e.i->>'model_call_id'
    WHERE status IN ('failed','timeout','error','interrupted','cancelled','blocked')
              OR err IS NOT NULL OR o->>'blocked'='true'
              OR (status='running' AND EXISTS (SELECT 1 FROM r WHERE status IN ('completed','failed','cancelled')))
    UNION ALL
    SELECT '02 异常',coalesce(completed_at,started_at,created_at),task_id,agent_name,status,
           extract(epoch FROM end_time-started_at),jsonb_build_object('错误',left(error,1000),'工具调用',tool_call_id)
    FROM children WHERE status IN ('failed','cancelled') OR nullif(error,'') IS NOT NULL
    UNION ALL
    SELECT '02 异常',v.created_at,'main',concat_ws(' / ',v.event,v.data->>'tool_type'),'failed',
           NULL,jsonb_build_object('错误',left(v.data#>>'{error,message}',1000),
                '代码',v.data#>>'{error,code}','工具调用',v.data->>'tool_call_id','序号',v.sequence)
    FROM agent_run_events v JOIN target USING (run_id) WHERE v.event IN ('tool.call.failed','run.failed')
    UNION ALL
    SELECT '02 异常',coalesce(q.completed_at,q.started_at),'API',coalesce(q.route,q.path),q.status,q.duration_ms/1000.0,
           jsonb_build_object('请求',q.request_id,'HTTP',q.status_code,'错误',left(q.error::text,1000))
    FROM api_request_logs q JOIN target USING (run_id)
    WHERE q.status_code>=400 OR q.error IS NOT NULL OR q.status IN ('failed','timeout')
    UNION ALL
    SELECT '03 阶段',t0,actor,concat_ws(' ',name,i->>'position'),status,ms/1000.0,
           jsonb_strip_nulls(jsonb_build_object('步骤ID',i->'step_id','结束时间',t1 AT TIME ZONE 'Asia/Shanghai'))
    FROM e WHERE (kind IN ('stage','plan') OR name IN ('run.execution','run.first_text','model_guard.check'))
                 AND status<>'started'
    UNION ALL
    SELECT '03 子任务',created_at,task_id,agent_name,status,extract(epoch FROM end_time-created_at),
           jsonb_strip_nulls(jsonb_build_object('排队秒',round(extract(epoch FROM queue_end-created_at)::numeric,3),
             '执行秒',round(extract(epoch FROM end_time-started_at)::numeric,3),
             '最后阶段',monitor->>'phase','模型次数',monitor->'model_calls','工具次数',monitor->'tool_calls',
             '重试次数',monitor->'retries','工具调用',tool_call_id,'错误',left(nullif(error,''),500)))
    FROM children
    UNION ALL
    SELECT '04 去重覆盖',NULL,NULL,label,NULL,seconds,
           jsonb_build_object('占主任务百分比',round(100.0*seconds/nullif(extract(epoch FROM r.t1-r.t0)::numeric,0),1))
    FROM coverage CROSS JOIN r
    UNION ALL
    SELECT '05 累计耗时',NULL,role_name,item,NULL,sum(ms)/1000.0,
           jsonb_strip_nulls(jsonb_build_object('次数',count(*),'失败或超时',count(*) FILTER (WHERE status IN ('failed','timeout')),
             '平均秒',round(avg(ms)/1000,3),'最慢秒',max(ms)/1000.0,'平均首包秒',round(avg(first_ms)/1000,3),
             '最慢首包秒',max(first_ms)/1000,'重试请求数',count(*) FILTER (WHERE i->>'retry_of' IS NOT NULL),
             '累计退避秒',sum(wait_ms)/1000))
    FROM calls GROUP BY role_name,item
    UNION ALL
    (SELECT '06 最慢调用',t0,actor,item,status,ms/1000.0,info FROM calls
     WHERE ms IS NOT NULL ORDER BY ms DESC,id DESC LIMIT 20)
    UNION ALL
    (SELECT '07 最后调用',coalesce(t1,t0),actor,item,status,ms/1000.0,info FROM calls
     ORDER BY coalesce(t1,t0) DESC,id DESC LIMIT 12)
)
SELECT section AS "分组",ts AT TIME ZONE 'Asia/Shanghai' AS "北京时间",actor AS "执行方或任务ID",
       item AS "项目",status AS "状态",round(seconds::numeric,3) AS "秒",detail AS "详情"
FROM report
ORDER BY section,CASE WHEN left(section,2) IN ('04','05','06') THEN seconds END DESC NULLS LAST,
         ts,actor,item;
