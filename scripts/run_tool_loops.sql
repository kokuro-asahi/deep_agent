-- PostgreSQL，只读。仅需改 run_id。按工具真实起始时间排序，保留中间穿插的其他工具。
-- “同命令”忽略其他参数；“连续相同”要求相邻工具名、完整参数、成功返回值均相同。
-- 数字编号相同表示整份数据相同，比较在截短预览之前完成。流式事件与中间件所见内容可能有差异。
-- 并行时启动顺序与返回顺序可能不同。预览可能含业务内容，对外分享前请脱敏。
WITH target(run_id) AS (
    VALUES ('run_fece28e3b19e473b981aa0c9903405db'::text)
), events AS (
    SELECT sequence AS seq, event, data, data->>'tool_call_id' AS cid
    FROM agent_run_events JOIN target USING (run_id)
    WHERE event IN ('tool.call.started','tool.call.completed','tool.call.failed')
), tools AS (
    SELECT id, (input_summary->>'started_at')::timestamptz AS ts,
           input_summary->>'tool_name' AS tool, input_summary->>'tool_call_id' AS cid,
           status, duration_ms
    FROM agent_event_logs JOIN target USING (run_id)
    WHERE event_name='tool.execution' AND input_summary->>'task_id' IS NULL
      AND coalesce(input_summary->>'agent','main')='main'
), pairs AS (
    SELECT t.*, a.seq, a.data->'arguments' AS args, b.event,
           CASE WHEN b.event='tool.call.failed' THEN b.data->'error'
                ELSE b.data->'result' END AS result
    FROM tools t
    LEFT JOIN LATERAL (
        SELECT * FROM events WHERE cid=t.cid AND event='tool.call.started' ORDER BY seq LIMIT 1
    ) a ON true
    LEFT JOIN LATERAL (
        SELECT * FROM events WHERE cid=t.cid AND event<>'tool.call.started'
            AND (a.seq IS NULL OR seq>a.seq) ORDER BY seq LIMIT 1
    ) b ON true
), numbered AS (
    SELECT *, row_number() OVER w AS n,
           CASE WHEN tool='execute' THEN args->>'command' END AS cmd,
           CASE WHEN args IS NOT NULL THEN dense_rank() OVER (ORDER BY tool,args) END AS aid,
           CASE WHEN result IS NOT NULL THEN dense_rank() OVER (ORDER BY event,result) END AS rid,
           CASE WHEN event='tool.call.completed' AND result IS NOT NULL AND args IS NOT NULL
                      AND status='completed' THEN true ELSE false END AS ok
    FROM pairs WINDOW w AS (ORDER BY ts,id)
), grouped AS (
    SELECT *, n - row_number() OVER (PARTITION BY aid,rid,ok ORDER BY n) AS grp,
           CASE WHEN cmd IS NOT NULL THEN min(n) OVER (PARTITION BY cmd) END AS first_cmd,
           CASE WHEN cmd IS NOT NULL THEN count(*) OVER (PARTITION BY cmd) END AS cmd_count
    FROM numbered
)
SELECT n AS "工具次序", to_char(ts AT TIME ZONE 'Asia/Shanghai','HH24:MI:SS.MS') AS "开始",
       tool AS "工具", seq AS "事件序号", first_cmd AS "同命令首次次序", cmd_count AS "同命令总次数",
       CASE WHEN ok THEN row_number() OVER (PARTITION BY aid,rid,ok,grp ORDER BY n) END AS "连续相同次数",
       aid AS "参数编号", rid AS "返回编号", coalesce(event,'未找到回调') AS "回调",
       left(coalesce(cmd,args->>'file_path',args::text),400) AS "命令或参数预览",
       length(result #>> '{}') AS "返回字符数", left(result #>> '{}',100) AS "返回预览",
       duration_ms AS "工具毫秒",cid AS "调用ID"
FROM grouped ORDER BY n;
