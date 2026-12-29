# DeepAgent Skill 开发与接入规范

## 1. 最小接入示例

以会议纪要为例。如果需求是“从转写里整理出会议决策和行动项”，提交一个文件就够了。

```text
skills/meeting-summary/SKILL.md
```

不用改角色提示词，也不用在 `app/tools.py` 里加注册代码。先用下面这个版本跑通一轮，再看需不需要写 Python。

```markdown
---
name: meeting-summary
description: 根据会议转写提取已确认决策、行动项和待确认事项。适用于会后纪要，不负责安排日程或发送通知。
metadata:
  display_name: 会议纪要
---

# 会议纪要

## 输入
使用用户提供的转写或可读正文。没有正文时请用户提供，只有节选时说明覆盖范围。

## 步骤
1. 区分已确认决策、讨论中的提案和待确认事项。
2. 按原文提取行动项、负责人、截止时间和依据。缺失字段写“未明确”。
3. 回查有分歧的结论，保留争议，不把建议写成承诺。

## 交付
在对话中输出决策摘要、行动项表和待确认问题。用户只要求行动项时只输出表格。
```

新建会话时把 `meeting-summary` 放进 `active_skill_ids`。调试时有个容易误判的地方：**已有会话沿用创建时保存的技能列表**。在后续请求里换一组 ID，当前会话还是用原来那组。

## 2. 目录结构与入口文件规范

[注册表](../app/skills.py)只扫配置目录下一层的 `*/SKILL.md`。入口用 UTF-8，第一行直接写 `---`。如果列表里找不到新技能，先看后端日志里的 `Skipping invalid skill package` 和 `Disabling duplicate skill id`。两个包重名时，两个都会被跳过。

目录名和 `name` 用同一个 ID。新包统一用小写英文、数字和单连字符，首尾不用连字符，最长 64 个字符。注册表能读进一些不符合这个约定的名字，但 DeepAgents 还有自己的名称校验。界面上想换个中文名字，改 `metadata.display_name` 就行。直接改 ID 会影响历史会话。

写 `description` 时，找一个跟它最像的技能，看看只读两行描述能不能选对。例如“评估电影剧本”同时适用于好几个包。尼科尔评估要写明五维标准，影谱评估要写明纯剧作加权定档。用户只说“帮我评估一下”，又同时启用了两套标准，入口正文里就该交代怎么确认口径。

正文写清楚材料从哪里拿、缺什么还能继续、结果交给谁。篇幅长的评分表和输出样例放 `references/`，在用到它的步骤里给相对链接。移植别的项目里的 Skill 时，逐个核对里面提到的工具、角色和路径。比如上面的纪要可以提取截止日期，但要真的发提醒，还得有调度服务接收并执行任务。

## 3. 后端工具注册与沙箱脚本开发

如果纪要已经是 Markdown，只差转成文件，照着[影谱剧本评估](../skills/input-script-evaluation/SKILL.md)加一个独立脚本，主 Agent 用 `execute` 调用即可。

如果需要在生成文件前校验字段，比如决策列表不能为空，就加一个提交工具。两个文件都在 `scripts/`，但运行位置不同。

- `scripts/tools.py` 在 **API 进程**里运行。这里做参数校验、调用内部服务、读取服务端配置。
- `scripts/render_report.py` 在**沙箱**里运行。这里读输入文件、排版、生成 PDF。脚本不能依赖 `app`、后端工作目录或服务器凭证。

下面是会议纪要的工具一侧。要跑通 PDF 交付，还要实现下一节的渲染脚本，并在入口里告诉主 Agent 何时调用 `submit_meeting_minutes`。

```python
from pydantic import BaseModel, ConfigDict, Field

class Minutes(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=1, max_length=120)
    decisions: list[str] = Field(min_length=1, max_length=100)

def create_tools(context):
    def submit_meeting_minutes(minutes: Minutes) -> dict:
        """校验会议决策并提交 PDF 渲染，成功后由主 Agent 发布清单。"""
        return context.render(
            "/workspace/meeting-summary",
            minutes.model_dump(mode="json"),
            report_name=(minutes.title, "会议纪要"),
        )
    return [submit_meeting_minutes]
```

[工具注册代码](../app/skill_tools.py)只认 `scripts/tools.py`。不需要上下文时也可以写 `get_tools()`。返回值是具名函数列表，函数名就是工具名。别用 `submit_report` 这种容易和其他包撞名的名字。模型定义拆到同目录的 `schema.py` 后，用 `from .schema import Minutes` 导入。

预检时就可能导入这个模块。不要在模块顶层或工具工厂里发请求、扣费、创建任务。接内部服务可以参考[企业制度检索](../skills/enterprise-policy/scripts/tools.py)，把超时和错误处理放在实际调用里，返回错误时去掉凭证和签名链接。

## 4. 文件渲染与交付协议

从提交工具到前端下载要经过两步。先让渲染器写出文件和清单，再让主 Agent 调用 `publish_sandbox_files`。只返回一个沙箱路径，前端拿不到文件。

上例的 [context.render 实现](../app/structured_files.py)会保存 JSON，给每次提交建独立目录，再调用 `render_report.py <输入.json> <输出.pdf>`。`report_name` 的第一个值取自会议标题，第二个值用代码里固定的文档类型。脚本直接用传进来的输出路径，不要再自己拼一遍文件名。

假设输出路径保存在 `output`，类型为 `Path`，PDF 已经写好，实际页数为 `pages`，脚本末尾这样处理即可。

```python
import json

manifest = output.with_suffix(".manifest.json")
files = [{"path": str(output)}]
manifest.write_text(json.dumps({"version": 1, "files": files}), encoding="utf-8")
print(json.dumps({
    "status": "succeeded",
    "path": str(output),
    "pages": pages,
    "manifest_path": str(manifest),
    "files": files,
}))
```

**标准输出只留这一个 JSON。** 调试日志写到 stderr。否则即使磁盘上有 PDF，后端解析 stdout 仍会报渲染失败。默认单 PDF 模式还会校验输出路径、清单路径、正整数页数和文件列表。需要一次返回多个文件时，参考 [PPT 的 bundle 模式](../skills/ppt-generation/scripts/tools.py)，文件放在 `<stem>/` 下，清单为 `<stem>/manifest.json`。

在 `SKILL.md` 的交付步骤里写明，主 Agent 拿到成功结果后，用返回的 `manifest_path` 调用发布工具，并把工具返回的真实链接交给用户。清单有误就修清单，发布失败就复用原文件。不要让用户再等一轮内容生成。

[发布工具](../app/sandbox/artifacts.py)每份清单接受 1–8 个文件，清单最大 64 KiB，单文件最大 100 MiB。例如一份 PDF、四份 Markdown 加六份 JSON 共 11 个文件，需要分两次发布，或者把底料打成一个 ZIP。

## 5. 沙箱资源管理与工作区隔离

`/skills/meeting-summary/` 是只读目录。脚本用 `Path(__file__).resolve()` 找随包素材。原文、草稿和结果放在 `/workspace/meeting-summary/<项目ID>/`。同一会话处理第二场会议时换目录，续做时核对原文版本。长任务把已完成步骤、产物路径和外部任务 ID 存下来，重试前先查状态。

Word、PDF 上传后先看消息里的 `parsed_document.markdown_paths`，要核对页码或内容块再看 `json_paths`。有可读正文就直接用，省掉重复解析。

打包时有两个容易忽略的细节。

1. **同一会话的技能共用上传额度。** 默认 `SANDBOX_SKILLS_MAX_BYTES` 为 64 MiB。字体、样例 PDF 和运行时配置都算。以前三个剧本评估包合选就超过了上限。加了大资源，记得把常用组合一起测。包里不要放虚拟环境、历史产物或符号链接。
2. **后端执行的源码也会随包上传。** 不要把密钥、生产地址或真实客户材料放进包里。沙箱确实需要公开配置时，在 `tools.py` 实现 `get_runtime_files(context)`，只返回允许公开的 `dict[str, bytes]`。键用包内相对路径，不能覆盖静态文件，不能直接序列化 settings。

## 6. 能力声明、运行前检查与依赖管理

判断方法很简单。关掉沙箱后，用户要的结果还能不能交？如果纪要可以直接贴在对话里，就保留开头的模板。如果必须交付可下载的 PDF，就在原有的 metadata 下加一行。

```yaml
metadata:
  display_name: 会议纪要
  requires: sandbox_enabled
```

多个开关写成逗号分隔的字符串，例如 `requires: sandbox_enabled, ppt_generation_enabled`。当前还支持 `image_generation_enabled`、`video_generation_enabled` 和 `subagents_enabled`。不要写 YAML 数组，也不要把 Python 包名填进来。

写了未知开关，注册表会跳过整个包。开关名正确但没有打开，[运行预检](../app/sandbox/skill_packages.py)会返回 HTTP 422。预检不会登录远程镜像检查依赖。

有脚本或外部服务时，在 `references/environment.md` 记下配置项、缺省行为和验证命令。沙箱依赖更新到 [sandbox/requirements.txt](../sandbox/requirements.txt)，包内单独维护的版本范围也要兼容。后端适配器用到的库放项目根依赖清单。下面三条在构建沙箱镜像时执行。

```bash
python3 -m pip install -r sandbox/requirements.txt
python3 -m pip check
python3 sandbox/check_dependencies.py
```

## 7. 子 Agent 任务分派与权限控制

会议纪要通常主 Agent 就能完成。如果业务要求另一位评审逐条核对原文，可以让 `reviewer` 做一次文件任务。把下面的 JSON 序列化成字符串，作为 `task` 的 `description`，同时传 `subagent_type="reviewer"`。

```json
{
  "version": 1,
  "objective": "检查每条会议决策是否有原文依据",
  "inputs": [{"path": "/workspace/meeting-summary/p01/source.md", "purpose": "会议转写"}],
  "outputs": [{"id": "review", "path": "review.md", "acceptance": ["列出原文依据和无法确认的事项"]}],
  "constraints": ["不改写原始转写"]
}
```

这里最容易漏的是 `inputs`。只在任务描述里提到原文路径，子 Agent 仍然读不到文件。输入列出已经存在的绝对路径，输出写相对路径。子 Agent 在自己的 `/workspace/subtasks/<task_id>/` 下写结果，主 Agent 按返回的 `files` 读完再验收和发布。

子 Agent 能读已选技能说明，默认不会继承父级技能工具。确有需要时，在 `tools.py` 实现 `get_subagent_tools(context, agent_name, workspace)`，按角色返回允许调用的工具。若允许主 Agent 自审，交付时说明实际评审方式。独立复核是硬要求时，才声明 `subagents_enabled`。

## 8. 集成测试与提交要求

在项目根目录用服务的 Python 环境运行下面的命令。把 `ids` 换成自己的技能 ID，再加上经常一起选的几个包跑第二遍。最后一行 Python 会加载后端代码，外部导入的包先看过源码再跑。

```bash
python - <<'PY'
from app.config import get_settings
from app.skills import SkillRegistry
from app.skill_tools import SkillToolRegistry
from app.sandbox.skill_packages import preflight_skills

settings = get_settings()
ids = ["meeting-summary"]
print(SkillRegistry(settings).paths_for(ids))
plan = preflight_skills(settings, ids)
print("Upload bytes:", plan.total_bytes)
print("Tools:", [tool.__name__ for tool in SkillToolRegistry(settings).tools_for(ids)])
PY
python -m pytest -q tests/test_skills.py tests/test_skill_isolation.py tests/test_skill_preflight.py
```

第一版纯文本纪要的工具列表应该是 `[]`。加上提交工具后应该看到 `submit_meeting_minutes`。沙箱关闭时上传量为 0，不能据此判断组合是否超限。

在 `tests/` 里补本技能的回归用例。通用测试能证明框架会加载包，业务结果还得拿样稿验。以纪要为例，至少走一遍下面几种情况。

- 转写里有人说“建议周五上线”，没人确认。检查纪要有没有把建议写成决策。
- 用户要求“周五提醒我”。检查是否误触发纪要，或声称已经创建提醒。
- 同一场会议连续导出两次，检查旧版能否下载。故意给一份错误清单，检查能否只重试发布。
- 同时选纪要和另一个带脚本的技能，先生成纪要，再调用另一个脚本。复用和重建沙箱各跑一次，确认两个包都在，未选的包不可见。

提测时写明改了哪些依赖、用什么样稿验过、是否在真实沙箱点过下载链接。更新技能后重启后端，用新会话验证。已有沙箱不会自动补传更新后的文件。
