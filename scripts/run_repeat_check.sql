-- PostgreSQL 只读。比对本次连续 7 条 execute 的完整参数与回调。
-- 参数和返回值取自流式事件，可能与中间件实际收到的内容有差异。
WITH events AS (
    SELECT sequence AS seq, event, data, data->>'tool_call_id' AS call_id
    FROM agent_run_events
    WHERE run_id = 'run_a5404236eb26427e97bd7ad12faa3424'
      AND event IN ('tool.call.started','tool.call.completed','tool.call.failed')
), pairs AS (
    SELECT a.seq, a.data->'arguments' AS args, b.event,
           CASE WHEN b.event='tool.call.failed' THEN b.data->'error'
                ELSE b.data->'result' END AS result
    FROM events a LEFT JOIN LATERAL (
        SELECT e.event, e.data FROM events e
        WHERE e.call_id=a.call_id AND e.seq>a.seq AND e.event<>'tool.call.started'
        ORDER BY e.seq LIMIT 1
    ) b ON true
    WHERE a.event='tool.call.started' AND a.data->>'tool_type'='execute'
      AND a.seq IN (39,41,43,45,47,49,51)
)
SELECT p.seq AS "序号", p.args=base.args AS "参数同39",
       coalesce(p.event,'未找到回调') AS "回调状态",
       p.result=base.result AS "结果同39",
       length(p.result #>> '{}') AS "返回字符数",
       left(p.result #>> '{}',100) AS "返回预览"
FROM pairs p LEFT JOIN pairs base ON base.seq=39
ORDER BY p.seq;
