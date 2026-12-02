# 踩坑与硬结论（全部实测，别再重走）

## 一、把 Toonflow 当「可编程后端」用

### 启动
- **不要点 launcher.exe**：它内部会调 `reg.exe` 注册协议，被安全策略拦下后整个进程崩掉。
  正确做法：`cd <stable>\app\bin && ./bun.exe ../Resources/main.js`
- **单实例**：重复启动会互相抢端口并崩溃。启动前先 `tasklist | findstr bun.exe`。
- 端口不固定，每次启动都写进
  `%LOCALAPPDATA%\local.toonflow.desktop\stable\app\Resources\desktopRuntime.json` → `{"pid":..,"port":..}`

### 打开 MCP
`stable\data\settings.json` 里 `settings.mcp = {enabled:true, token:"...", preferredPort:10588}`
（默认 `enabled:false`，必须手动打开；`preferredPort` 只是首选，实际端口看 desktopRuntime.json）

请求头三件套，缺一个就 403：
```
Authorization: Bearer <settings.mcp.token>
x-toonflow-workspace: 1
Origin: http://127.0.0.1:<port>
```
MCP 地址 `POST /mcp`，标准的 `initialize` → `notifications/initialized` → `tools/call`。

### connectionId 是「页面反向注册」的
`GET /api/mcp/status`（同样要带 `x-toonflow-workspace` + `Origin`）返回
`data.connections[]`，每项 `{id, state:{directory, canvasId, panel}}`。
**每次重启应用 id 都会变**，而且**必须先在 Toonflow 窗口里打开目标项目＋画布**，否则没有连接、
或者 target 里的 canvasId 是空的 → 查询永远返回 0 个节点。
`tfctl.py` 已自动完成「读端口 → 读 token → 挑 connection → 补 directory/canvas」四步。

### 工具与参数上的硬限制
| 事项 | 结论 |
|---|---|
| `findCanvasNodes` | `limit` **最大 100**，给 200 会被 schema 校验直接拒绝，然后你拿到空列表还以为是没节点 |
| `connectNodes` | `connections` 一次最多 64 条 |
| `addNode` | 只能给 `type / position / label`，提示词和模型要再调 `nodeTools` 写 |
| `write` | 直接往项目里写文件（不用自己拼路径） |
| 节点类型 | `remote-textNode`、`remote-imageGenerationNode` |
| 节点函数 | `node:setPrompt / getPrompt / setConfig / getConfig / generateImage / getGenerationStatus / cancelGeneration` |

### 状态不可信
重开应用后，**所有节点 `getGenerationStatus` 都返回 `idle`（图还在，状态没了）**。
判断「这张已经出过图」只能看 `getGenerationStatus` 返回的 `outputs.image.value.url`，
或者自己维护的日志。否则批量脚本会把 16 张全部重跑一遍，白烧额度。

---

## 二、参考图一致性（最关键的一节）

Toonflow 的参考图机制是「**连线 + 提示词占位符 + 顺序表**」三件套，少一件都不成立：

1. **连线**：`connectNodes` 用 `{source, sourceHandle:"image", target, targetHandle:"in"}`
2. **提示词占位符**：正文里写 `{{ref 1}}`、`{{ref 2}}`，界面上渲染成「参考 1 / 参考 2」chip
3. **顺序表**：节点数据里的
   `referenceOrder: { in: [encodeURIComponent(JSON.stringify([nodeId, "image"])), ...] }`

**只连线、不写 `{{ref N}}`，模型根本不知道第几张图是谁**，人物照样跑偏；
不写 `referenceOrder` 时编号按**连线创建顺序**决定，于是场景图常常抢到 ref 1、人物掉到 ref 2。

提示词推荐结构（`wire_refs.py` 就是按这个生成的）：

```
【参考图使用规则】{{ref 1}}＝人物·奶奶（70岁）：灰白小髻、深皱纹、深蓝对襟棉袄必须与参考图一致；
{{ref 2}}＝场景·漠河老家：原木墙体、厚积雪屋顶的空间关系必须与参考图一致。
参考图只用于锁定人物形象与场景特征，构图、机位、景别、动作按下面的镜头描述重新安排，
不要把参考图原样拼贴或直接复制构图。
【镜头】<原来的镜头描述>
```

**改画布 JSON 的顺序**：先退出应用 → 改文件 → 再启动应用。
应用运行时会用自己的内存状态把文件覆盖回去。脚本里 `wire_refs.py` 会先做 `.bak-时间戳` 备份。

---

## 三、bsk 驱动网页生图（豆包 / 千问）

### 通用
- `bsk daemon start --foreground` 要常驻；`BSK_AUTO_START=0` 避免每条命令都尝试自启。
- **bsk 会在 stderr 打 `A new bsk version ...`**，解析输出必须剥掉，否则状态判断全错。
- **只取输出第一行**是坑：页面报错文字常带换行，永远匹配不到 → 失败要等满超时才报。
  正解：在 `evaluate` 的 JS 里直接扫错误词（`_ERR_SCAN_JS`），失败从 **230 秒降到 43 秒**。
- 生成前做**额度预检**（扫「积分不足/额度已用完」），能立刻失败就别等。
- 图库是**懒加载**：取基线要等「图片数量连续 2 次不再变化」，否则历史图会被当成新图。
- 上传的参考图本身也会出现在页面 `img` 里 → 用 `ref\d+[._-]` 正则排除，并用 `_SEEN` 去重。
- 千问图片 URL 时间戳正则是 `(?:%2F|/)(\d{13})-`（**别忘了 URL-encoded 的 `%2F`**），
  取「最大且不早于 t0-30s」的那张。

### 千问（create.qianwen.com）
- 输入框：`textarea`，赋值要 `Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype,'value').set`
  再 dispatch `input`/`change`。
- 生成按钮：`div.zutton` 包一个 `span`（文字「立即生成」）。
  bsk 的 `click --selector` 点不动，**必须把 pointerdown/mousedown/pointerup/mouseup/click
  派发到最内层 span 文字节点上**；点到 `div.zutton` 或 bsk 的 click 都无效。
- **`<browser-skill-overlay>` 会盖住按钮**，先 `remove()` 掉再派发。
- 点击后最多重试 2 次，用 `正在生成|AI加速绘图|\d{1,3}%` 判断任务是否真的启动。
- **上传参考图后比例会变「自适应」**，此时强行改比例会打断提交 → 有 refs 就跳过比例设置。
- 上传参考图：分块 base64 注入页面（24000 字符/块），再 `atob` 造 `File`，
  用 `DataTransfer` 赋给 `input[type=file]` 并 dispatch `change`（`qw_upload.py`）。
  上传前缩到最长边 768 / JPEG 85，既快又不影响一致性。
- 额度：页面显示「剩余积分」。耗尽时点生成会弹「积分不足」，接口应直接报错而不是超时。

### 豆包（doubao.com）
- 输入框是 ProseMirror，`press Enter` 发不出去，**必须点 `button[aria-label="发送"]`**。
- 坐标点击会被「Agent 正在控制」浮层挡住 → 用 JS 派发事件。
- 判「已发送」看 `[contenteditable=true]` 是否清空。
- 图片：`naturalWidth > 800` 且 URL 含 `rc_gen_image`；320×320 的 `image-qvalue.png` 是占位图。
- 聊天回复要从 `[data-testid="message_text_content"]` 取，`document.body.innerText` 拿不到。
- **超长提示词会静默卡死**（不报错不说话），system 超过 ~2200 字 / 单轮超过 ~5000 字必须压缩。
- **不支持参考图**（换脸严重），人物一致性要求高时不要用它。

### 提示词长度
`bridge.clean_prompt()` 会把 Toonflow 拼进来的「参考资料全文」截掉并限长：
- 豆包默认 400 字（`BRIDGE_PROMPT_LIMIT`）
- 千问默认 1200 字（`BRIDGE_QWEN_PROMPT_LIMIT`）—— 太短会把 `【参考图使用规则】` 后面的
  `【镜头】` 描述一起截掉，等于白写。

### 内容审查与中文
- 豆包对「监狱、断腿、现金、尸体」这类词会**静默拒图**（不报错、不出图、等到超时）：
  改写成「高大灰色铁门、木板布条固定、牛皮纸信封」。
- AI 画中文牌匾极易乱序（「潘家园」→ 潘/漫/園）：提示词里直接写「牌匾文字虚化，不出现清晰汉字」。
- 网页版产物差异：豆包出图右下角有「豆包 AI 生成」水印；千问后端会切换
  （`Qwen-Image 3.0` ↔ `Wan 2.7-Image`），切换后尺寸和水印都会变。
  验收时裁右下角 3.5% 放大看：`PIL` 裁剪 + `resize(6x)`。

---

## 四、批量生成的工程细节

- 单镜 200 秒上限，超时 `node:cancelGeneration` 后继续，别让一条卡死整批。
- 每张跑完立刻落地日志（`shots_log.json`），进程被杀也不丢进度。
- 失败的放最后重试一轮即可，重复失败通常是额度或审核问题，重试无用。
- 生成进程 `exit 127` 多半是**旧进程还占着 8095 端口**：
  `Get-NetTCPConnection -LocalPort 8095 -State Listen | % { Stop-Process -Id $_.OwningProcess -Force }`
- Python 在 Windows 管道/pythonw 下 stdout 可能是 GBK，`sys.stdout.reconfigure(encoding="utf-8")` 兜住。
- 批量跑之前先用 1 张图验证「参考图是否生效」（看人物是否和资产图一致），
  否则 16 张跑完才发现参考图没上传成功。

---

## 五、外部给 videoNode 挂视频（JSON 直改，2026-12-02 实测）

- `remote-videoNode` **没有 target handle**，MCP 连不上线；先用 `remote-videoGenerationNode`
  建边（它有 `in` handle 接 IMAGE 的 `image` 输出），连好后再 JSON 直改节点 `type` 回
  `remote-videoNode`，边会保留。
- 视频内容的**真身是节点的 `data.outputs`**（顶层 `outputs` 只是镜像，重启后 app 按
  `data.outputs` 恢复封面）：
  ```json
  {"video": {"dataType": "VIDEO", "value": {"url": "assets/<nodeId>/video<uuid>.mp4", "mimeType": "video/mp4"}}}
  ```
  两处都写（`data.outputs` + 顶层 `outputs`）最稳。url 用相对路径正斜杠。
- mp4 放 `assets/<videoNodeId>/video<uuid>.mp4`，**文件名前缀必须是 `video`**，uuid 任意。
- `node:setVideo` 对该节点类型不可用（用 `getNodeTools` 查实际可用函数再调）。
- `getCanvasNodes` 回显的 `outputs` 恒空 ≠ 数据丢了——app 规范化清洗只影响回显，
  **以 UI 渲染为准**（截图验收）。
- 顶层 `outputs` 结构是 `{dataType:"VIDEO", value:{url, mimeType}}`，不是字符串路径。

## 六、重启后用浏览器恢复「项目+画布」状态

- Toonflow 是单实例 bun 应用，外部改 JSON 后必须重启才能重读；启动方式
  `cd <stable>\app\bin && ./bun.exe ../Resources/main.js`（端口每次变，读 desktopRuntime.json）。
- 浏览器恢复状态必须用**裸 `http://127.0.0.1:<port>/#/home`**——带 `?desktop=1` 的标签里
  `projectEntry` 按钮是 disabled 的（desktop 模式限定）。
- 点击链：`button.projectEntry`（项目卡）→ 顶部画布 tab（下拉展开）→ 点「第X章分镜」文本节点。
- tfctl 侧：**必须显式 `connection_id` 指定 canvas 连接**（从 `/api/mcp/status` 的
  connections 里挑 `state.canvasId` 非空那条），否则挑到 home 连接，switchCanvas 报
  「工作区已切换」死循环。
- switchCanvas 之后**同一会话连调两次 getAppState** 才能正常操作节点（老坑，仍然有效）。
- ⚠️ 浏览器打开 Toonflow 页面后**不要 navigate / 高频 eval**——会卡死 bun 服务事件循环
  （HTTP 全部超时），只能杀进程重启。

## 七、多实例与端口漂移（2026-12-02 补充）

- **同时跑着两个 bun 实例时**：`desktopRuntime.json` 只记最后一个启动的，`tfctl` 会连到**旧实例**，
  表现为 `getAppState` 返回 `panel: home`、`findCanvasNodes` 返回 0 节点或「页面已断开」。
  排查：`tasklist | findstr bun.exe` 看有几个；`netstat -ano | findstr LISTENING` 对端口。
  处理：杀掉多余实例，并把 `desktopRuntime.json` 手工改成存活实例的 `{"pid":…, "port":…}`。
- **app 重启后浏览器标签要重新注册连接**：connection id 每次都变。
  新的免浏览器流程：`GET /api/mcp/status` 拿到 `canvasId` 非空那条 connection id →
  `tfctl.MCP(directory=…, connection_id=…)` → `switchCanvas` → 同会话两次 `getAppState` → 操作节点。
  （`switchCanvas` 由 MCP 触发即可，浏览器不必手动切画布。）
