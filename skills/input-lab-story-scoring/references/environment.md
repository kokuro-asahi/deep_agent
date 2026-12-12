# 运行环境

保留整个技能目录。会话技能 ID 为 `input-lab-story-scoring`，界面名称为「电影剧本故事质量评分」。
物理目录 `skills/input-lab-story-scoring/` 在沙箱映射为 `/skills/input-lab-story-scoring/`。

- `AGENT_SKILLS_PATHS=skills`：现有注册器自动发现技能，前端无需单独注册。
- `SANDBOX_ENABLED=true`：结构化提交工具在当前会话沙箱渲染，沿用既有文件交付机制。
- 系统已解析的 PDF、DOCX 和 DOC 复用消息中的 `parsed_document` 正文路径。
- 评分由主 Agent 完成，无需启用子 Agent。选中本技能后自动注册 `submit_story_report`，在服务器校验字段并序列化数据，PDF 渲染仍在沙箱运行。

## 依赖安装

Python 3.10+，依赖见技能根目录 `requirements.txt`。依赖应预装到沙箱镜像。
首次执行缺少依赖时，在当前沙箱运行：

```bash
python3 -m pip install --user --timeout 10 --retries 1 --index-url https://mirrors.cloud.tencent.com/pypi/simple -r /skills/input-lab-story-scoring/requirements.txt
```

公开下载源沿用本项目现有沙箱约定；迁移时使用实际网络可访问的源。
安装失败时说明阻塞，不改在 API 服务器执行渲染。

## 字体与文件交付

`assets/fonts/` 自带中文 TrueType 正体、粗体及 OFL 授权，渲染时优先使用。
字体随当前选中技能上传，不依赖另一技能同时启用；渲染本身无需网络服务。
本技能包约 21 MiB；多个技能同时选择时，合计大小受 `SANDBOX_SKILLS_MAX_BYTES`
限制，默认 64 MiB。

报告输入、PDF 和交付清单均写入 `/workspace`，不要写入只读的 `/skills`。
渲染脚本生成 `version: 1` 清单，由 `publish_sandbox_files` 通过既有存储与下载机制交付。
无需在技能中填写 `.env`、存储凭证、签名链接或外部发布接口。

修改技能后重启后端，并在新建对话时选择本技能；已有沙箱不会热更新技能文件。
