# 直接传业务 user_id，无需登录或令牌
# 混合普通问题 + 攻击问题，10 并发
python scripts/benchmark_latency.py --user-id benchmark-demo --concurrency 10 --seed 1
