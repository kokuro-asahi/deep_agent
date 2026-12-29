# 剪辑与文件交付

在用户要求整集或片段合成时使用。本技能复用沙箱执行能力，未新增后端剪辑工具；
FFmpeg 是否可用必须在当前会话沙箱内检查，服务器本机可用不代表沙箱可用。

## 检查素材和执行环境

通过 `execute` 检查 `ffmpeg -version`、`ffprobe -version` 及 `libx264` 编码器。
缺少依赖时说明缺项，继续交付已生成片段；已有授权允许安装时再按实际环境处理。

读取制作记录，只选择每个镜头的采用版本。逐个确认 `download_video` 返回的视频
在 `/workspace` 中实际存在，用 FFprobe 获取宽高、帧率、时长和音轨；
不要把 `queued` 状态、远端任务 URL 或计划时长当作可剪辑文件。

规划剪辑顺序、每镜使用范围、画幅与音轨。记录采用素材、入点和出点，
保持对白及重要动作的完整性。首尾、反应镜头和视线衔接需要一起检查。

## 最小合成流程

默认直接切镜。逐镜规范化后再拼接，避免原始视频分辨率不同造成播放失败。
默认竖屏成片可采用 720×1280、24 FPS、H.264、`yuv420p`，横屏或用户指定的格式沿用其要求。
等比缩放后补边保留完整画面；需要裁切时先核查人物及道具不会被截掉。

以下是单镜头规范化的示例，所有路径均需替换为实际项目路径：

```bash
ffmpeg -nostdin -n -i /workspace/实际原片.mp4 \
  -map 0:v:0 -an \
  -vf "scale=720:1280:force_original_aspect_ratio=decrease,pad=720:1280:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=24" \
  -c:v libx264 -preset fast -crf 20 -pix_fmt yuv420p -movflags +faststart \
  /workspace/实际项目/edit/shot-001.mp4
```

按实际入点、出点添加裁切参数，不凭空把片段拉长以满足目标总时长。
每个规范化片段使用一致的编码参数。采用生成的简单文件名，按镜头表顺序在
同目录写 `concat.txt`，例如两段已存在的片段：

```text
file 'shot-001.mp4'
file 'shot-002.mp4'
```

```bash
ffmpeg -nostdin -n -f concat -safe 1 \
  -i /workspace/实际项目/edit/concat.txt \
  -c copy -movflags +faststart /workspace/实际项目/edit/episode-v1.mp4
```

使用真实路径构建命令时优先用 Python `subprocess` 参数数组，不把用户文本拼成 Shell。
保留原片和已交付版本，重剪使用新文件名。每个执行单元按镜头或短段控制时长；
执行超时后先查进程和输出完整性，不把残留 MP4 当作成片，也不盲目启动重复进程。

## 声音与字幕

- 无音频时可交付无音轨粗剪，明确声音状态。用户要求有声版本时，缺少配音仍是待办。
- 已有配音或音乐可通过 FFmpeg 混入，先核对实际音频时长和每句对白的位置。
  不用 `-shortest` 无声截断剧情，不用循环音频填补缺少的对白。
- 有对白文本可写 SRT；时间依据实际剪辑结果。没有真实录音时不要把估计时间
  称为与配音精确同步。烧录字幕前检查 FFmpeg 的字幕滤镜、沙箱中文字体及渲染效果。
- I2V 片段上的配音属于后期音轨；需要严格口型同步是额外能力需求，不能宣称
  加入音轨就完成了口型同步。

## 验证与发布

FFprobe 检查成片的视频流、实际时长、宽高、帧率和音轨是否符合本轮目标。
确认所有采用镜头进入成片，按镜头边界抽取画面检查顺序与接缝；
不能播放或听取时说明核查范围。需要验证解码完整性时可运行：

```bash
ffmpeg -nostdin -v error -i /workspace/实际项目/edit/episode-v1.mp4 -f null -
```

输出成功且文件核对后，在 `/workspace` 写发布清单，再调用
`publish_sandbox_files(manifest_path=实际清单路径)`。例如：

```json
{
  "version": 1,
  "files": [
    {"path": "/workspace/实际项目/edit/episode-v1.mp4"},
    {"path": "/workspace/实际项目/shots.md"}
  ]
}
```

清单顶层只含 `version` 和 `files`，每批 1–8 项。普通文件项只需真实 `path`，
不要添加自造的文件名或视频预览字段。当前发布工具单文件上限 100 MiB，
超限时基于实际时长调整编码码率并复核画质，或按集/段交付，不能简单改扩展名。
发布清单错误时修正清单并重发已有文件，不重新生成视频。

记录最终文件及发布结果，回复已发布的文件名、完成范围和声音状态。
