# 影谱剧本评估agent

这套 Skill 用六席独立审读评估电影剧本、电影大纲和电影项目策划案，交付统一版式的影谱 PDF。封面使用本次采用的电影评估口径。六席依据稿件正文核查体裁与故事底线。

## 接入宿主

完整保留本目录。把 [SKILL.md](SKILL.md) 作为 Agent 的技能入口，并允许读取 [评估流程](phai-original.md) 和相关文件。宿主或编排服务提供三项能力。

- 读取完整稿件并保留页码、场次或章节定位。
- 启动六次互相独立的模型调用、子任务或会话。六席使用同一稿件，提交后交主评合并。
- 运行 Python PDF 脚本。这一步也可由另一台服务器完成，只需将 UTF-8 报告 JSON 送给渲染环境。

API 型 Agent 可在自己的服务里顺序或并行发起这六次独立调用。能提供六个独立会话的界面也可以用同样的流程。宿主配置只需指向本目录，其中的评估规则和版式可直接复用。

## 生成和试跑 PDF

使用 Python 3.10 或更新版本。在本目录运行：

```sh
python -m pip install -r requirements.txt
python -X utf8 scripts/render_report.py examples/report-data.json example-report.pdf
```

示例 JSON 为虚构项目的排版演示，报告分数和内容均来自该 JSON。正式使用时，由主评按 [数据规约](references/chief-evaluator.md#渲染数据) 整理本次六席原始分、60 条逐项评分理由、从整体到逐项的改稿方案和正文，将示例输入替换为本次 JSON，并指定新 PDF 路径。脚本计算剧作本体、稿面风险和综合分，并按[文本达标规则](references/scoring-system.md#文本达标)判定达标，生成带封面、评分图表、打分细则、详细意见及优化与改写建议的 PDF。成功时标准输出返回 PDF 路径、页数、分数和达标结论。已有 PDF 不会被覆盖。

品牌资源与中文字体在 [assets](assets) 下随包提供，安装依赖后渲染可离线运行。使用具备所需依赖的宿主 Python 也可直接执行第二条命令。

## 在本项目中使用

重启后端后，新建会话选择 `yingpu-script-evaluation-agent` 技能，并提交稿件和稿件类型。
现有技能列表接口自动发现该入口，不需要增加前端专用按钮或新的 Agent 类型。
六席使用独立的 `reviewer` 子任务，主 Agent 汇总并在沙箱渲染 PDF，随后发布下载卡片。

渲染脚本在 PDF 同目录自动创建 `<PDF文件名>.manifest.json`（已有文件不会覆盖），
成功输出中的 `manifest_path` 可直接交给 `publish_sandbox_files`。
可用 `--manifest <新的清单.json>` 显式指定清单路径。
示例数据只用于测试版式，正式评估必须使用本次稿件的六席结果。

所需开关、沙箱依赖和技能包大小配置见 [环境配置](references/environment.md)。
