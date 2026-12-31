-- PostgreSQL 只读。默认比对连续 7 条 execute 的完整参数与回调。
-- 修改下方 run_id，将 ARRAY[...] 改为 NULL 可查看本轮全部 execute。
-- 组号按截短前的完整内容计算，流式事件可能与中间件实际收到的内容有差异。
WITH target AS (
    SELECT 'run_a5404236eb26427e97bd7ad12faa3424'::text AS run_id,
           ARRAY[39,41,43,45,47,49,51]::bigint[] AS selected
), events AS (
    SELECT sequence AS seq, event, data, data->>'tool_call_id' AS call_id
    FROM agent_run_events JOIN target USING (run_id)
    WHERE event IN ('tool.call.started','tool.call.completed','tool.call.failed')
), ordered AS (
    SELECT *, lead(event) OVER w AS next_event, lead(data) OVER w AS next_data,
           count(*) FILTER (WHERE event='tool.call.started') OVER (PARTITION BY call_id) AS starts
    FROM events WINDOW w AS (PARTITION BY call_id ORDER BY seq)
), pairs AS (
    SELECT seq, call_id, data->'arguments' AS args, starts,
           CASE WHEN call_id IS NOT NULL AND next_event<>'tool.call.started' THEN next_event END AS event,
           CASE WHEN call_id IS NULL THEN NULL
                WHEN next_event='tool.call.failed' THEN next_data->'error'
                WHEN next_event='tool.call.completed' THEN next_data->'result' END AS result
    FROM ordered CROSS JOIN target
    WHERE event='tool.call.started' AND data->>'tool_type'='execute'
      AND (selected IS NULL OR seq=ANY(selected))
)
SELECT p.seq AS "序号", p.args=base.args AS "参数同39",
       coalesce(p.event,'未找到回调') AS "回调状态",
       p.result=base.result AS "结果同39",
       length(p.result #>> '{}') AS "返回字符数",
       left(p.result #>> '{}',100) AS "返回预览",
       p.call_id AS "调用ID", p.starts AS "同ID请求数",
       left(p.args->>'command',400) AS "命令预览",
       CASE WHEN p.args IS NOT NULL THEN dense_rank() OVER (ORDER BY p.args) END AS "参数组",
       CASE WHEN p.result IS NOT NULL THEN dense_rank() OVER (ORDER BY p.result) END AS "返回组",
       CASE WHEN p.args->>'command' IS NOT NULL THEN dense_rank() OVER (ORDER BY p.args->>'command') END AS "命令组"
FROM pairs p LEFT JOIN pairs base ON base.seq=39
ORDER BY p.seq;
