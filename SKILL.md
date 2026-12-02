---
name: toonflow-storyboard-pipeline
summary: 用 MCP 全自动控制 Toonflow 画出剧本分镜（建节点/连线/批量出图），并通过「网页生图桥接」把资产图作为参考图接进分镜，保证人物与场景一致性。
description: >
  适用场景：用户给一份剧本，要求在 Toonflow 里跑完「分镜拆解 → 资产设定 → 资产图 → 分镜图」全流程；
  或者已经有分镜画布，需要批量重跑、换模型（千问/豆包）、补参考图连线、验收出图。
  包含：Toonflow 本地 MCP 控制层（自动发现端口/令牌/connectionId）、画布节点批量搭建、
  参考图占位符（ref N）与 referenceOrder 写入、bsk 驱动已登录 Chrome 的千问/豆包网页出图桥接、
  批量断点续跑、总览验收页。含大量实测踩坑结论（选点/点不动按钮/额度/水印/中文乱码），改代码前务必先读 references/pitfalls.md。
---

# Toonflow 剧本分镜全自动流水线

一条可复现的链路：**剧本 → 分镜节点 → 资产节点 → 资产图 → 参考图连线 → 分镜图 → 验收页**。
所有环节都不需要花钱的 API：文本用 Toonflow 自带的模型，图用「已登录的网页版（千问/豆包）」出。

## 何时用

- 「控制 Toonflow 把这部剧本的分镜全跑完」
- 「分镜一直生成失败 / 生成出来人物和资产不一样」
- 「资产要连到分镜节点上（参考图），否则不准」
- 「给分镜换模型 / 换生图通道 / 批量重跑剩下的」

## 三条硬前提（不满足就先解决，别往下走）

1. **Toonflow 必须用 bun 启动**（点 launcher.exe 会因 `reg.exe` 被安全策略拦而崩）：
   ```bash
   cd "$LOCALAPPDATA/local.toonflow.desktop/stable/app/bin" && ./bun.exe ../Resources/main.js
   # 后台常驻；单实例，重复启动会抢端口崩溃
   ```
2. **`settings.json` 里开 MCP**：`settings.mcp.enabled = true`，记下 `mcp.token`。
3. **窗口里要真的打开项目＋画布**：MCP 的 `connectionId` 是页面反向注册的，没有打开的画布就查不到节点。

`tfctl.py` 会把 1/2/3 里的端口、令牌、connectionId、directory、canvasId 全自动读出来，
不用每次改脚本里的常量。

## 目录

```
scripts/
  tfctl.py          # MCP 控制层（自动发现 + 节点/生成/配置/换模型 CLI）
  build_canvas.py   # 按 plan.json 批量建节点、写提示词、设模型、连线
  wire_refs.py      # 写 {{ref N}} + referenceOrder，补齐资产→分镜连线
  run_shots.py      # 批量出图，断点续跑，超时取消 + 失败重试
  gallery.py        # 生成「分镜 + 参考资产」总览页，用来验收
  bridge.py         # 网页生图桥接（OpenAI 兼容 /v1/images/generations，豆包+千问）
  qwen_driver.py    # 千问页面驱动（点按钮/传参考图/取图）
  qw_upload.py      # 分块 base64 把本地图塞进 input[type=file]
  start_bridge.cmd  # 启动桥接
providers/
  qianwen.ts        # Toonflow 供应商：千问（支持 multiReference）
  doubao.ts         # Toonflow 供应商：豆包（不支持参考图）
references/
  plan.example.json # plan 文件示例
  pitfalls.md       # ⚠️ 踩坑全集，改代码前必读
```

## 标准流程

### 0. 装供应商 + 起桥接
把 `providers/qianwen.ts`、`providers/doubao.ts` 放到
`stable\data\providers\`，重启 Toonflow（供应商文件是启动时加载的）。

```bash
bsk browsers                      # 找已登录千问/豆包的 Chrome 实例 ID
set BSK_INSTANCE=<id>
python scripts/bridge.py          # http://127.0.0.1:8095
curl http://127.0.0.1:8095/health
```
桥接要保证 Chrome 里 `create.qianwen.com`（和/或 `doubao.com`）处于登录状态。
**同一个服务两条通道**：`model` 含 `qianwen/qwen` 走千问，其它走豆包。

### 1. 写 plan.json
结构见 `references/plan.example.json`：
- `nodes[]`：资产图节点（带 `role`/`detail`，用来生成参考图说明）+ 分镜图节点（带 `prompt`）
- `links[]`：`{"from": 分镜, "to": [资产...]}`，顺序就是参考图编号顺序，**人物放前面**

### 2. 建画布
```bash
python scripts/build_canvas.py plan.json
```
会建节点、写提示词、把每个节点设成 `qianwen / qianwen-image / 2K / 9:16`、再连线。

### 3. 写参考图标注（关键，不能跳）
```bash
# 先退出 Toonflow 应用！
python scripts/wire_refs.py plan.json
# 再启动应用
python scripts/wire_refs.py plan.json --check   # 校验：每镜 refs 数量 == 参考图数量
```
这一步同时做三件事：补连线、把 `{{ref N}}＝人物/场景：特征必须一致` 写进提示词开头、
写 `referenceOrder` 锁定编号（不写就按连线顺序排，场景图会抢走 ref 1）。

### 4. 先跑 1 张验证参考图是否生效
```bash
python scripts/run_shots.py --canvas 第1章分镜.json --only 分镜01 --force
```
打开出图和资产图对比：**人物脸/服装/体型是否一致**。不一致就回去查 `referenceOrder` 和
桥接日志里有没有「参考图上传 OK」。别急着批量。

### 5. 批量跑 + 断点续跑
```bash
python scripts/run_shots.py --canvas 第1章分镜.json --prefix 分镜
# 中断后再跑同一条命令即可，已成功的会自动跳过（按 shots_log.json 的 url 判断）
```

### 6. 验收
```bash
python scripts/gallery.py --canvas 第1章分镜.json --dir <项目目录> --title "第1章 离家"
```
生成 `分镜总览.html`：每格下面列出这一镜 @ 了哪些资产，逐张核对。
- 带水印的（豆包出图右下角「豆包 AI 生成」）用 PIL 裁底部 3.5% 看，再决定重跑还是裁掉
- 少人/多人/牌匾乱码 → 改提示词单独重跑那一镜：`--only 分镜04 --force`

## 常见故障速查

| 现象 | 原因 / 处理 |
|---|---|
| 查询节点永远 0 个 | `findCanvasNodes.limit` 超过 100 被拒；或窗口里没打开画布 |
| 所有节点状态都是 idle | 应用重开过，状态丢了；看 `outputs.image.value.url` 或日志 |
| 人物和资产图不像 | `{{ref N}}` 没写 / `referenceOrder` 没写 / 参考图上传全失败（看 bridge.log） |
| 点「立即生成」没反应 | 千问按钮要把事件派发到最内层 span；先 remove `browser-skill-overlay` |
| 每张都等满超时才报错 | 只读了 bsk 输出第一行；改成 JS 内扫错误词 + 生成前额度预检 |
| 生成失败 exit 127 | 端口 8095 被旧进程占着，先 kill 再起 |
| 出图尺寸/水印突然变了 | 千问后端在 Qwen-Image 3.0 与 Wan 2.7-Image 之间切换 |
| 提示词很长但图不听话 | `clean_prompt` 把 `【镜头】` 截掉了，调 `BRIDGE_QWEN_PROMPT_LIMIT` |

更多细节（选择器、正则、编码、额度、审核规避写法）全部在 `references/pitfalls.md`。

## 依赖

- Python 3.10+（标准库足够；参考图上传需要 `Pillow`）
- `bsk` CLI + Chrome 的 browser-skill 扩展，且该实例已登录目标站点
- Toonflow 桌面版（Electrobun + bun 打包）
