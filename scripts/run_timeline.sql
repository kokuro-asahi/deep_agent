-- PostgreSQL，只读。替换 run_id 后整段运行。北京时间，所有时长均为秒。
-- phases 只看互不重叠的阶段和终点。focus 加慢调用、重试、异常。all 展开每次调用及子任务。
-- 只有「阶段」行可以相加。task 是主代理委派到返回的区间，包含子任务，并非额外工具开销。
-- 委派期间统计子代理，其余阶段统计主代理。未覆盖可能含初始化、调度、日志缺失等。
-- 事件点只给出发生或记录时间。首块指首个有效模型回调，不能单独衡量网络上传或推理。
WITH params AS (
    SELECT 'run_47fd4dd497304eb1a829507997997866'::text AS run_id,
           'focus'::text AS view_mode, 15 AS main_slow_s, 120 AS child_slow_s
), r AS (
    SELECT a.run_id, a.created_at AS t0, coalesce(a.completed_at,now()) AS t1,
           a.status, a.error, a.completed_at IS NULL AS live
    FROM agent_runs a JOIN params USING (run_id)
), children AS (
    SELECT s.*, '子'||(row_number() OVER (ORDER BY s.created_at,s.task_id))::text AS label
    FROM agent_subtasks s JOIN r ON s.parent_run_id=r.run_id
), logs AS (
    SELECT l.id, l.event_name AS name, l.event_type AS kind, l.status, l.created_at,
           l.input_summary AS i, l.input_summary->>'tool_name' AS tool,
           l.input_summary->>'tool_call_id' AS tool_id,
           l.input_summary->>'task_id' AS child_id,
           coalesce(l.input_summary->>'task_id',l.input_summary->>'agent','main')='main' AS is_main,
           (l.input_summary->>'started_at')::timestamptz AS a,
           (l.input_summary->>'ended_at')::timestamptz AS b,
           l.duration_ms/1000.0 AS sec,
           (l.output_summary->>'first_chunk_ms')::numeric/1000 AS first_s,
           coalesce(nullif(l.output_summary->>'upstream_error',''),l.error->>'message',
                    l.error->>'code',l.output_summary->>'exception_type') AS err,
           l.output_summary->>'blocked'='true' AS blocked
    FROM agent_event_logs l JOIN r USING (run_id)
), failures AS (
    SELECT v.sequence, v.created_at, v.data->>'tool_call_id' AS tool_id,
           v.data->>'tool_type' AS tool, v.data#>>'{error,message}' AS msg
    FROM agent_run_events v JOIN r USING (run_id) WHERE v.event='tool.call.failed'
), calls AS (
    SELECT l.*, coalesce(c.label, l.child_id, CASE WHEN is_main THEN '主' ELSE '子' END) AS actor,
           CASE WHEN name='model.call' THEN '模型'
                WHEN tool='task' THEN '委派 task' ELSE coalesce(tool,'未知工具') END AS op,
           f.msg, f.sequence, (f.sequence IS NOT NULL OR l.status IN
               ('failed','timeout','error','cancelled','interrupted','blocked')
               OR l.err IS NOT NULL OR coalesce(l.blocked,false)) AS bad
    FROM logs l LEFT JOIN children c ON c.task_id=l.child_id
    LEFT JOIN LATERAL (
        SELECT x.msg,x.sequence FROM failures x WHERE x.tool_id=l.tool_id AND l.is_main AND l.name='tool.execution'
        ORDER BY x.sequence LIMIT 1
    ) f ON true
    WHERE name IN ('model.call','tool.execution')
), edges AS (
    -- 从每个起止边界计算当时在途的调用数。批量写库时间不用于计算覆盖。
    SELECT x.ts, c.is_main, CASE WHEN c.name='model.call' THEN x.delta ELSE 0 END AS m,
           CASE WHEN c.name='tool.execution' AND c.tool IS DISTINCT FROM 'task' THEN x.delta ELSE 0 END AS u,
           CASE WHEN c.name='tool.execution' AND c.tool='task' AND c.is_main THEN x.delta ELSE 0 END AS t
    FROM calls c CROSS JOIN r
    CROSS JOIN LATERAL (VALUES (greatest(c.a,r.t0),1),(least(c.b,r.t1),-1)) x(ts,delta)
    WHERE c.a < c.b AND c.a < r.t1 AND c.b > r.t0
    UNION ALL SELECT t0,true,0,0,0 FROM r
    UNION ALL SELECT t1,true,0,0,0 FROM r
), active AS (
    SELECT ts, lead(ts) OVER w AS stop, sum(sum(t)) OVER w > 0 AS task_on,
           sum(sum(CASE WHEN is_main THEN m ELSE 0 END)) OVER w > 0 AS main_m,
           sum(sum(CASE WHEN is_main THEN u ELSE 0 END)) OVER w > 0 AS main_u,
           sum(sum(CASE WHEN NOT is_main THEN m ELSE 0 END)) OVER w > 0 AS child_m,
           sum(sum(CASE WHEN NOT is_main THEN u ELSE 0 END)) OVER w > 0 AS child_u
    FROM edges GROUP BY ts WINDOW w AS (ORDER BY ts)
), slices AS (
    SELECT ts,stop,task_on,CASE WHEN task_on THEN child_m ELSE main_m END AS model_on,
           CASE WHEN task_on THEN child_u ELSE main_u END AS tool_on FROM active
), numbered AS (
    SELECT *, extract(epoch FROM stop-ts) AS dt,
           count(*) FILTER (WHERE changed) OVER (ORDER BY ts) AS phase
    FROM (SELECT *, task_on IS DISTINCT FROM lag(task_on) OVER (ORDER BY ts) AS changed
          FROM slices WHERE stop>ts) s
), phases AS (
    SELECT phase, min(ts) AS a, max(stop) AS b, task_on,
           sum(dt) FILTER (WHERE model_on AND NOT tool_on) AS model_s,
           sum(dt) FILTER (WHERE tool_on AND NOT model_on) AS tool_s,
           sum(dt) FILTER (WHERE model_on AND tool_on) AS both_s,
           sum(dt) FILTER (WHERE NOT model_on AND NOT tool_on) AS other_s
    FROM numbered GROUP BY phase,task_on
), timeline(a,b,sec,category,actor,op,state,note,first_s,ref,priority) AS (
    SELECT a,b,extract(epoch FROM b-a),'阶段','主',
           CASE WHEN task_on THEN '委派与等待'
                WHEN count(*) OVER ()=1 THEN '全程'
                WHEN phase=1 THEN '首次委派前'
                WHEN phase=max(phase) OVER () THEN '最后返回后' ELSE '两批委派之间' END,
           NULL,
           format('%s仅模型 %s · 仅工具 %s · 两者重叠 %s · 未覆盖 %s',
                    CASE WHEN task_on THEN '子代理合并 · ' ELSE '' END,
                    round(coalesce(model_s,0),3),round(coalesce(tool_s,0),3),
                    round(coalesce(both_s,0),3),round(coalesce(other_s,0),3)),
           NULL::numeric,NULL::text,0
    FROM phases p
    UNION ALL
    SELECT coalesce(c.a,c.created_at),c.b,c.sec,
           CASE WHEN c.bad THEN '异常' WHEN c.i->>'retry_of' IS NOT NULL THEN '重试'
                WHEN c.tool IS DISTINCT FROM 'task' AND c.sec>=
                      CASE WHEN c.is_main THEN main_slow_s ELSE child_slow_s END THEN '慢调用'
                ELSE '调用' END,
           c.actor,c.op,CASE WHEN c.sequence IS NOT NULL THEN 'failed' ELSE c.status END,
           concat_ws(' · ',CASE WHEN c.a IS NULL THEN '仅有落库时间' END,
                     CASE WHEN c.name='model.call' THEN
                       CASE WHEN c.i->>'timing_source'='http_request' THEN 'HTTP 请求起计'
                            ELSE '模型回调起计' END END,
                     CASE WHEN c.i->>'retry_of' IS NOT NULL THEN '重试' END,
                     coalesce(c.msg,c.err)),c.first_s,
           concat_ws(' ',c.id,coalesce(c.i->>'model_call_id',c.tool_id)),1
    FROM calls c CROSS JOIN params
    WHERE view_mode='all' OR (view_mode='focus' AND
          (c.bad OR c.i->>'retry_of' IS NOT NULL OR
           (c.tool IS DISTINCT FROM 'task' AND c.sec>=CASE WHEN c.is_main THEN main_slow_s ELSE child_slow_s END)))
    UNION ALL
    -- 被拦截的工具可能没有 execution 记录。已匹配的失败在调用行上标记，不重复列出。
    SELECT f.created_at,NULL,NULL,'异常','主',f.tool,'failed','事件落库 · '||coalesce(f.msg,'工具失败'),
           NULL,concat_ws(' ','SSE#'||f.sequence,f.tool_id),2
    FROM failures f CROSS JOIN params WHERE view_mode<>'phases'
      AND NOT EXISTS (SELECT 1 FROM calls c WHERE c.sequence=f.sequence)
    UNION ALL
    SELECT c.created_at,c.started_at,extract(epoch FROM c.started_at-c.created_at),
           '排队',c.label,'等待分派',CASE WHEN c.started_at IS NOT NULL THEN 'started' ELSE c.status END,
           '从创建到开始执行',NULL,c.task_id,1
    FROM children c CROSS JOIN params WHERE view_mode='all' OR
        (view_mode='focus' AND c.started_at-c.created_at>=main_slow_s*interval '1 second')
    UNION ALL
    SELECT coalesce(c.started_at,c.completed_at,c.created_at),c.completed_at,
           extract(epoch FROM c.completed_at-c.started_at),'子任务',c.label,c.agent_name,c.status,
           nullif(c.error,''),NULL,c.task_id,2
    FROM children c CROSS JOIN params WHERE view_mode='all' OR
        (view_mode='focus' AND c.status IN ('failed','cancelled'))
    UNION ALL
    SELECT coalesce(a,l.created_at),b,CASE WHEN a IS NOT NULL THEN sec END,
           CASE WHEN a IS NULL THEN '事件' ELSE '步骤' END,
           '主',CASE WHEN name='attachments.import' THEN '导入附件'
                    ELSE concat_ws(' ',name,i->>'position') END,l.status,
           concat_ws(' · ',CASE WHEN a IS NULL THEN '事件落库' END,err),NULL,id::text,2
    FROM logs l CROSS JOIN params
    WHERE name NOT IN ('model.call','tool.execution') AND l.status<>'started' AND
          ((view_mode='all' AND (kind IN ('stage','plan') OR name IN ('run.execution','run.first_text','model_guard.check')
             OR l.status IN ('failed','timeout','blocked','error','interrupted','cancelled')))
           OR (view_mode='focus' AND (name='attachments.import' OR
               (l.status IN ('failed','timeout','blocked','error','interrupted','cancelled')
                AND name NOT IN ('run.execution','run_stream','plan.step')))))
    UNION ALL
    SELECT q.started_at,q.completed_at,q.duration_ms/1000.0,'异常','API',coalesce(q.route,q.path),q.status,
           concat_ws(' ',q.status_code,q.error->>'message'),NULL,q.request_id,2
    FROM api_request_logs q JOIN params USING (run_id) WHERE view_mode<>'phases'
      AND (q.status_code>=400 OR q.error IS NOT NULL OR q.status IN ('failed','timeout'))
    UNION ALL
    SELECT t1,NULL,NULL,'终点','主',CASE WHEN live THEN '查询时刻' ELSE '任务结束' END,status,
           concat_ws(' · ',error->>'code',error->>'message'),NULL,run_id,3 FROM r
)
SELECT to_char(a AT TIME ZONE 'Asia/Shanghai','HH24:MI:SS.MS') AS "开始或事件时间",
       to_char(b AT TIME ZONE 'Asia/Shanghai','HH24:MI:SS.MS') AS "结束",
       round(extract(epoch FROM a-r.t0)::numeric,3) AS "第几秒",
       round(sec,3) AS "耗时秒", category AS "重点", actor AS "执行方", op AS "动作",
       state AS "状态", round(first_s,3) AS "首个有效块前秒", round(sec-first_s,3) AS "首块后秒",
       CASE WHEN note LIKE '%SyntaxError: unterminated string literal%' THEN 'Python 字符串未闭合'
            ELSE left(regexp_replace(note,'[[:space:]]+',' ','g'),150) END AS "说明",
       ref AS "关联ID"
FROM timeline CROSS JOIN r
ORDER BY a,priority,ref;
