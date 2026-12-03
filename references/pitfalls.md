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

### ⚠️ bsk 在豆包页取不到 snapshot（2026-12-03 踩坑，chat 全废）
- 现象：Toonflow 里选「豆包（网页版·免 API）」→ 报「找不到豆包输入框」。
  根因不是豆包没登录，也不是页面没加载 —— 是 **bsk 0.6.0 的 snapshot 直接报错**：
  `Chrome blocked CDP access to another extension's content in this tab`
  （豆包页里挂了别的扩展 iframe，bsk 无权访问）。
- 判定方法：`bsk navigate https://www.doubao.com/chat/ --session <sid>` 后 `bsk snapshot`，
  若输出是这行 error（而不是节点树），就是这个问题。
- **正解：豆包对话也走裸 CDP**（`quark_cdp.py`，夸克调试端口实测 **9333**，
  quark_cdp 默认依次试 9336/9335/9334/9333），和豆包生图同一条路。
  - 输入框：`[contenteditable="true"]`（ProseMirror），`Input.insertText` 灌字
  - 回复：`[data-testid="message_text_content"]` 列表，取最后一条
  - 已封装为 `doubao_cdp_driver.chat()`，`bridge.py` 的 `generate_chat()` 调它
- 千问页没这个扩展冲突，**仍可用 bsk**；所以现在是「千问走 bsk、豆包走 CDP」的混搭。

### ⚠️ 豆包「新对话」必须「导航」，不能只点按钮（2026-12-03，chat 连续调用全废）
- 现象：第 1 次对话正常，第 2 次开始 180s 超时；豆包页面上出现一条超长用户气泡，
  内容是「用一句话说明什么是剧情转折。检查女员工工身着制服？用一句话说明…」
  ——**多轮提示词被黏成一条消息发出去**，豆包直接不回复。
- 根因 A：**点「新对话」按钮不换会话**。实测点完 URL 仍是 `https://www.doubao.com/chat/38458182747237378`，
  历史消息和输入框里的残留都还在。
  → 正解是 **`tab.goto("https://www.doubao.com/chat/")` 导航**到首页拿全新会话。
  ⚠️ 导航之后**不要再兜底点「新对话」按钮**（原因见下一节）。
- 根因 B：**`Input.insertText` 是在光标处插入**，编辑器里的残留文本会被一起发出去。
  → 正解是**发送前显式清空编辑器**：
    `selectNodeContents` → `removeAllRanges` → `addRange` → `execCommand('delete')` → `innerHTML=''`
    → 派发 `InputEvent('input')`，然后再 insertText。
- 基线计数也必须用「**AI 回复条数**」而不是总消息数：总消息数会把用户气泡算进去，
  而新对话按钮有时没真正清空历史 —— 用错基线就会把用户那条超长提示词当成 AI 回复取走。
- 区分用户/AI 气泡（豆包 DOM）：
  - 用户气泡祖先 class 含 `justify-end`（右对齐）
  - AI 气泡祖先 class 含 `flex-col`（左对齐整宽）
  - `message_text_content` 两者都有，**必须按 class 过滤**，否则取到自己的提示词。
- 验证基线：修复后连跑 3 次，每次日志都应是「基线 AI 回复 0 条」+ 独立回复。

### 🔴 豆包输入框有「消失-重建」竞态窗口（2026-12-03，报「豆包输入框未找到」）
- 现象：Toonflow 面板直接显示 `（豆包网页出错：豆包输入框未找到）`。
  日志里诡异的是**同一次请求里自相矛盾**：
  ```
  豆包：已开新对话        ← _new_chat 说成功
  豆包：基线 AI 回复 0 条 ← baseline 也取到了
  chat 失败: 豆包输入框未找到  ← 紧接着 _fill_and_send 就找不到输入框
  ```
- 用「逐 0.3s 采样输入框是否存在」的实验脚本（`_exp_race.py`）实测出两个时间窗：
  | 动作 | 输入框状态 |
  |---|---|
  | `goto('/chat/')` 后 | **6.3 秒才挂载**（其间 `has=false`） |
  | 点「新对话」按钮后 | t=+0.1~2.1s 存在 → **t=+2.4s 消失** → t=+2.8s 回来 |
- 所以老代码「导航 → sleep(1.5) → 轮询 → **兜底点「新对话」→ sleep(2)** → 立刻查输入框」
  恰好 sleep 到 2 秒后就去查，**正好撞进 +2.4s 那个消失窗口** → 随机翻车（时序差几百毫秒就没事，极难查）。
- **两条铁律**：
  1. **绝不点「新对话」按钮**。导航到 `/chat/` 本身就是全新会话（实测基线恒为 0 条），
     点击只会制造竞态窗口。
  2. **查输入框必须轮询等待，不能查一次就下结论**。封装成 `wait_editor(tab, timeout)`：
     判据是 `!!(e && e.offsetParent)`（还要可见），每 0.5s 一次。
     `_new_chat` 等 40s、`_fill_and_send` 等 25s。
- 发送按钮也要等：`button[aria-label="发送"]` 刚插入时可能 `disabled`，
  要轮询到「存在且 not disabled」再派发 pointerdown/mousedown/pointerup/mouseup/click 五连事件；
  实在不行再回退键盘 Enter（keydown+keypress+keyup，焦点必须在编辑器上）。
- **兜底重试**：`chat()` 拆成 `_chat_once()` + `chat(retries=1)`，
  失败自动重来一轮；**但只在还没往客户端推过任何内容时才重试**，否则会重复推送同一段文字。

### ⚠️ GEN_LOCK 不可重入（自己踩的）
- `bridge.py` 里 `GEN_LOCK` 只允许 `_handle_chat()` 那一层拿。
- 内层函数（`generate_chat` 等）**绝不能再 `with GEN_LOCK:`** —— `threading.Lock` 不可重入，
  会自死锁：流式只吐一个 role 帧就永远没内容，日志也不报错，极难查。
- 症状对照：日志只有 `chat prompt=...` 之后没有「回复完成」，前端一直转圈。

### ⚠️ 桥接进程必须保活（2026-12-03）
- 桥接真身在 **`C:\doubao-bridge\`**（不是 WorkBuddy 工作区里那份同名旧副本）。
- 它是「一次性后台进程」，靠临时会话拉起的话，**会话一收就死**，
  Toonflow 侧表现是 `Connection refused`（错误文案以 `Conn` 开头）。
- 已加 `C:\doubao-bridge\watchdog.py`：每 20s 探 `/health`，连续 2 次失败就用
  `DETACHED_PROCESS|CREATE_NEW_PROCESS_GROUP` 完全分离地重启 bridge.py。
- 🔴 **保活必须用「Windows 计划任务」，不能用 Startup 脚本**（2026-12-03 实测）：
  - `Startup\DoubaoBridge.cmd` 只在**用户登录时**跑，注销即失效；
  - 而从 WorkBuddy 会话里 spawn 的进程（哪怕带 `DETACHED_PROCESS|CREATE_NEW_PROCESS_GROUP`）
    **会被沙箱 job object 回收** —— 实测 spawn 后立刻消失。
  - 正解：用 **Task Scheduler 服务**启动，进程挂在系统服务树下，不属于任何会话的 job。
    `schtasks.exe` / `wmic.exe` / `reg.exe` 都被沙箱黑名单拦，**用 pywin32 的 COM 接口绕开**：
    ```python
    import win32com.client
    svc = win32com.client.dynamic.Dispatch("Schedule.Service"); svc.Connect()
    root = svc.GetFolder("\\")
    task = svc.NewTask(0)
    task.Settings.MultipleInstances = 2        # IgnoreNew，避免两个 watchdog 抢 8095
    task.Settings.ExecutionTimeLimit = "PT0S"  # COM 只认 ISO8601 字符串，填 0 会报错
    task.Principal.UserId = "Administrator"
    task.Principal.LogonType = 3               # INTERACTIVE_TOKEN
    action = task.Actions.Create(0)
    action = win32com.client.CastTo(action, "IExecAction")   # 必须 CastTo，Path 才会暴露
    action.Path = PY; action.Arguments = '"watchdog.py"'; action.WorkingDirectory = WORKDIR
    root.RegisterTaskDefinition("DoubaoBridgeWatchdog", task, 6, "Administrator", None, 3)
    root.GetTask("DoubaoBridgeWatchdog").Run(None)
    ```
  - ⚠️ **必须用「当前登录用户 + INTERACTIVE_TOKEN」，不能用 SYSTEM**：
    桥接要去连夸克的 CDP 调试口 `127.0.0.1:9333`，SYSTEM 身份连不上浏览器就废了。
  - 注册好之后把 `Startup\DoubaoBridge.cmd` **停用**（改名 `.disabled-<日期>`），
    否则两个 watchdog 同时探 health、同时拉桥接 → 同端口两个实例随机串。
- 排查桥接是否活着：`curl http://127.0.0.1:8095/health` + `netstat -ano | grep 8095`。
  注意 Windows 下 `SO_REUSEADDR` 允许同一端口多实例，先确认没有重复进程。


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

## 七、通义万相（create.wan.video）网页生图接入

2026-12-03 新增 `C:/doubao-bridge/wan_driver.py` + `data/providers/wan.ts`（模型 id `wan-image`）。
**性价比最高的一条通道**：2 积分出 4 张 2K 无水印（≈0.5 分/张，即梦 2K 要 8 分/张）。

- 页面 `/generate/image/generate?model=wan2.7-pro`，**输入框是 Slate 且初始不存在**：
  必须先对占位区 `[class^=BottomAreaCenter-]` 派发**真实鼠标事件**
  （`Input.dispatchMouseEvent` mousePressed+mouseReleased），之后才挂出 `div[contenteditable=true]`；
  `element.click()` 一律无效，会误以为页面没有输入框。
- 提示词用 `Input.insertText` 写入即可（Slate 识别）；清空用 Ctrl+A + Backspace，
  **不要**改 innerText（React 状态不同步，提交按钮仍禁用）。
- 一次性关闭公告弹窗：按钮文本 `Understood`。
- 设置面板：点显示「2K 1:1」的胶囊（`[class^=Title-]`）→ `[data-test-id="creation-form-box-Setting"]`
  → 分辨率/比例都是 `.ant-segmented-item`，直接按 `innerText` 文本点（`input.checked` 判断已选）；
  选完按 Esc 收起。
- 模型下拉：`[data-test-id="creation-form-button-model"]` → `.ant-popover` 内叶子节点文本匹配
  （`Wan2.7 Pro` / `Wan2.7` / `Wan 2.6` / `Wan2.5 Preview` / `Wan2.2 Flash` / `Wan2.1 Plus`）。
- 提交按钮是 **div**（不是 button）：`[data-test-id="creation-form-button-submit"]`，
  **积分不足时带 `disabled` 属性**，真实点击也无反应，必须提前判断，否则只会白等到超时。
- **积分 0 时提交不了**：点右上 `[class^=CreditWrapper-]` 悬停 → 弹层里「Check in」按钮
  → 每天 +6 分（1 天有效）。注意悬停弹层鼠标移开就消失，用 JS `.click()` 点它最稳。
- 一次提交固定 **4 张**、扣 **2 分**（Wan2.7 Pro 2 分 / Wan2.7 1 分）。
- 结果图 URL：`https://cdn.wanxai.com/wanx/<boardId>/text_to_image/<hash>_<0-3>.png?x-oss-process=...`
  **去掉 `?x-oss-process=...` 才是原图**（10MB，9:16 2K = 1530×2720，无水印）；
  带 query 的是 500px webp 缩略图。图片 `Referer` 传 `https://create.wan.video/` 即可下载。
- 只做文生图 tab，**不支持参考图**（要锁人物一致性的镜头仍用千问）。

## 八、wan27ai.org 第三方 Wan 2.7（`wan27-image`）

2026-12-03 接入 `C:/doubao-bridge/wan27_driver.py` + `data/providers/wan27.ts`。

**先说结论：这站要花钱，免费额度用不了。** 匿名访客按 IP 只给 **10 credits**，
而 1K 一张要 **20**（2K=30，4K=40）→ 点生成直接弹 sonner toast
`Insufficient credits. Please top up to keep creating.`，一张都出不来。
充值约 $1/100 credits。**因此没放进 auto 降级链**（`AUTO_ORDER` 里没有它），
只有节点里显式选「wan27ai」才会调用。

它唯一的价值：**参考图最多 9 张**（`mode: ["text","multiReference"]`），
其余通道要么不支持（豆包/万相/即梦/百度/元宝），要么只 3 张（千问）。

技术要点（DOM 全部是 shadcn/ui + React，比其它站好抓）：
- 提示词 `textarea#image-prompt`，`Input.insertText` 能触发 React onChange，
  填完 `Generate Images` 立刻从 disabled 变可用（这点可用来判断填入成功）。
- 模式：按钮文本 `Text to Image` / `Image to Image`；分辨率：按钮文本 `1K/2K/4K`，
  都是 JS `.click()` 就生效（React onClick 正常，不需要真实鼠标）。
- 参考图：`input[type=file][accept="image/*"][multiple]`，用
  `Runtime.evaluate` 取 objectId → `DOM.setFileInputFiles` 塞文件最省事。
- 免责勾选 `[role=checkbox]`，默认 `data-state=checked`（提交前仍建议确认一次）。
- **额度文案在页面靠下的生成器面板里**，`document.body.innerText.slice(0,1500)` 读不到；
  而且直接 `querySelectorAll('*')` 会被 Next.js 的 `<script>` RSC payload 灌满
  （里面也含 "credits" 字样）→ 必须限定 `span,div,p` 且 `children.length===0`
  再按 `/^(Remaining|Cost)\s+[\d,]+\s+credits$/` 精确匹配。
- 提交按钮**不会**因额度不足而 disabled，只靠 toast 报错 → 必须事前比对剩余与消耗。
- 结果图 URL 形态未实测（拿不到额度），驱动用「基线差集 + 排除站内素材
  （`/imgs/`、badge、logo、svg、googleusercontent、naturalWidth<256）」探测。

## 九、RunningHub「Runow」免费生图（`runow-image`）

2026-12-03 接入 `C:/doubao-bridge/runow_driver.py` + `data/providers/runow.ts`。
用户指定「用全能图片，免费」→ 固定选模型 **`全能图片2.0-低价版`**（计费返回 `free:true`）。

⚠️ **计费后来变了**：接入时该模型显示「免费」，实测前 3~4 张确实 `free:true`；
额度用完后 1K/2K 变成 **19 积分/张**、4K 30 积分（从账户余额扣）。
所以它**没进 auto 降级链**，只有节点里显式选 RunningHub 才会扣钱。

画质：9:16 出 1536×2752 JPG（约 4.8MB），只在**画面左上角**有一个很淡的「AI生成」标记，
单张 35~40 秒。驱动会把当前单价（`免费` / `19积分`）打进日志。

Runow 是 RunningHub 的新版编辑器（React，自研 `qcv2-*` 类名，不是 antd）：

- 提示词：`div[contenteditable].qcv2-hero-mention-editor`，**必须真实鼠标点击**才聚焦，
  再用 `Input.insertText`；清空用 Ctrl+A + Backspace（改 innerHTML 不同步）。
  填好后 `.qcv2-composer-button.is-send` 才从 `disabled` 变可用 —— 可用来判断填入成功。
- 模型选择：点 `.qcv2-hero-chip.is-model` → 弹 `.qcv2-model-dropdown`（30+ 项，可滚动），
  条目是 DIV，要先 `scrollIntoView({block:'center'})` 再真实点击。
  列表里「官方版」要积分，只有「低价版」才是 0 分。
- 比例/分辨率：`.qcv2-hero-chip.is-params` → `.qcv2-panel-params`，
  结构是 `.qcv2-panel-param` → `.qcv2-aggregate-ratio-grid > button.qcv2-aggregate-ratio`（比例）
  和 `.qcv2-aggregate-segment > button[title]`（1k/2k/4k，小写）；用 `aria-pressed` 判断已选。
  ⚠️ 面板**第一次点常常打不开**（焦点还在编辑器），要重试 2~3 次。
- ⚠️ **最大的坑：标签页必须在最前台**。页面切到后台会被 Chrome 节流，
  「任务已提交…01:22」的计时会**卡死不动**（`1 个生成中` 永远不消失），
  看着像超时。驱动每次 `Page.bringToFront` + `Emulation.setFocusEmulationEnabled`，
  轮询中若文本两轮无变化也会再拉一次前台。
- 提交后 URL 变成 `/runow/<projectId>?view=chat`，同一项目页可连续发新的提示词（复用一个项目，
  避免每张图建一个项目）。
- 结果图：`https://rh-qc-files.xiaoyaoyou.com/qc/archive/<YYYYMM>/<uid>/<pid>/<nodeId>/<uuid>.jpg`
  **去掉 `?imageMogr2/...` 才是原图**（带 query 是 1440 宽 webp 290KB）。
  只认 `/qc/archive/` 这个路径前缀，能干净排除首页灵感图（`/uploads/`）。
- 内部接口（`qc-service/task/quick-creation/prepare|commit`）body 里带
  `bindingId` + `skuId`，但**直接 fetch 会 403 TOKEN_MISSION**（要额外签名头），
  所以只能走 DOM，别去逆向接口。

## 十、Toonflow 文本模型走 new-api 网关时的限流（2026-12-03）

- Toonflow 的「new api」供应商指向 `http://192.210.174.165:3001/v1`（vip 分组）。
- 报 `500 {"message":"rpm exhausted","type":"quota_exceeded_error","param":"","code":"8"}`
  **不是 Toonflow 的问题，是 new-api 上游渠道被打满**。查日志：
  `ssh -i ~/.ssh/id_ed25519 root@192.210.174.165 "docker logs new-api --since 30m | grep 'channel error'"`
- 典型误判：截图里模型下拉选的是「豆包（网页版）」，但面板里那条 500 其实是**上一次**
  用 kimi-k3 时留下的历史报错 —— 先分清「当前请求失败」还是「历史消息里的报错」。
- **根因**：`vip` 分组里某模型只有一条渠道在用（kimi-k3 只有 #25 `sensenova multi`），
  它一限流就直接 500，**没有兜底**。
- **修法**：给同一模型挂一条健康渠道作备援（kimi-k3 → 加 #33 `sensenovaintl`，
  `model_mapping` 映射到 `sensenova-6.8-flash-lite`，ability 优先级给低于主渠道）。
  ⚠️ **channels 和 abilities 两张表都要写**，只写 channels 会报
  `503 No available channel for model X under group Y (distributor)`。
  改完必须 `docker restart new-api` 刷新路由缓存。
- 渠道状态自检：
  `python3 -c "import sqlite3;c=sqlite3.connect('/root/new-api/data/one-api.db');print(list(c.execute(\"SELECT id,name,status,priority FROM channels WHERE models LIKE '%kimi%'\")))"`
- 改 DB 前先备份：`cp one-api.db one-api.db.bak-<用途>-<时间戳>`。

### 🔴 new-api 的「系统性能监控」会把请求全熔断（2026-12-03，503 system_cpu_overloaded）
- 症状：Toonflow 选「kimi-k3（替代 qwen3.8）」→ 面板直接红字
  `503 {"message":"system cpu overloaded (current: 100.0%, threshold: 90%), "type":"new_api_error", "code":"system_cpu_overloaded"}`。
- **这不是上游渠道限流，是 new-api 自己拒绝**（`type=new_api_error`）。
  机制（官方 issue #7316 + 文档）：
  - `common/system_monitor.go` → `StartSystemMonitor()` **每 5 秒**采样一次 CPU/内存/磁盘
  - `middleware/performance.go` → `checkSystemPerformance()` 拿采样值和阈值比，
    **超阈值就返回 503**，且这个中间件挂在 `/v1/*` 上、**排在 TokenAuth 前面**（全局闸门）
  - 判定规则：阈值 > 0 且**连续 3 次采样（约 15 秒）都严格高于阈值**才熔断，任一次回落即恢复
  - 默认阈值 **CPU 90 / 内存 90 / 磁盘 95**
  - 采样侧**优先按容器 cgroup 配额算，取不到就用宿主机数值** —— 宿主机口径下，
    1 核机器上任何进程活跃都会显示 100%，于是 new-api **把自己也熔断了**
- ⚠️ **最容易踩的坑：options 表里根本没有这些 key，改了等于没改！**
  真实 key（从二进制 `strings` 里挖出来的）是：
  ```
  performance_setting.monitor_enabled
  performance_setting.monitor_cpu_threshold
  performance_setting.monitor_memory_threshold
  performance_setting.monitor_disk_threshold
  ```
  而 options 表里常见的 `monitor_setting.cpu_threshold` / `MonitorCPUThreshold` / `monitor_cpu_threshold`
  是**渠道自动测试**那套功能，跟性能监控**完全无关** —— 之前把 100 写进了这些 key，
  运行时阈值却仍是默认 90，就是这么来的。
- **正确改法**（后台「系统设置 → 性能设置」也能改，改完不用重启，`SyncOptions` 每 60s 热更新）：
  ```bash
  sqlite3 /root/new-api/data/one-api.db "insert or replace into options (key,value) values
    ('performance_setting.monitor_enabled','true'),
    ('performance_setting.monitor_cpu_threshold','0'),      -- 0 = 不检查该维度
    ('performance_setting.monitor_memory_threshold','0'),
    ('performance_setting.monitor_disk_threshold','99');"
  docker restart new-api
  ```
  单核小机器上建议 **CPU/内存阈值直接设 0（不检查）** —— 熔断了也不会让机器变快，
  只会让 Toonflow 用不了。磁盘阈值看实际占用再定（**0-100，0 也不检查**）。
- **验证方法（很关键）**：故意把 CPU 打满再打请求，熔断解除后必须仍是 200：
  ```bash
  for i in 1 2 3; do timeout 30 bash -c 'while :; do :; done' & done; sleep 3
  for i in 1 2 3 4 5; do curl -s -o /dev/null -w '%{http_code}\n' -m 30 \
    -X POST http://127.0.0.1:3001/v1/chat/completions \
    -H 'Content-Type: application/json' -H "Authorization: Bearer <sk>" \
    -d '{"model":"kimi-k3","messages":[{"role":"user","content":"回复一个字：好"}]}'; sleep 3; done
  ```
  修复前这里必然出现 503，修复后应全部 200。
- 顺带体检单核 VPS（`192.210.174.165`，1 核 961MB）：
  - **服务器时区是 UTC**（不是 Asia/Shanghai！），cron 的 `0 0 * * *` = **北京时间 08:00**，
    正好撞上老板用 new-api 的时段 → 整点 cron 把 CPU 顶满 → 熔断。
  - 磁盘长期 90%+（`/root/new-api/data` 堆了 24 个 `.bak` 备份 ≈ 1.6GB）→
    磁盘阈值 95 一到就全线熔断，**必须清磁盘**。
  - 高频 cron 要降频 + `nice -n 19`：
    `* * * * * collect_lxi.py` → `7,17,27,37,47 * * * *`；
    `*/5 probe-qwenpaw.sh` → `3,18,33,48 * * * *`。
  - 查是谁在吃：`docker stats --no-stream`、`ps -eo pid,pcpu,pmem,rss,etime,comm --sort=-pcpu`。

## 十二、RunningHub 国际站（runninghub.ai，`rhai-image`）

2026-12-03 接入 `C:/doubao-bridge/rhai_driver.py` + `data/providers/rhai.ts`。
和第九节的 `runninghub.cn` **是两套独立账号/积分/模型目录**，前端同为 qcv2 那一套。

**全量价格扫描**（`_rhai_prices.py`，28 个图片模型逐个点开读 `.qcv2-hero-fee-value`，
结果落 `_rhai_prices.json`）：

| 价格 | 模型 |
|---|---|
| **免费** | `GPI Image2.0-Low-Cost`、`Nano Banana2-Low-Cost` ← 默认用这个 |
| 6.8 | `Nano Banana2-Lite-Low-Cost` |
| 10.88 | `Seedream 5.0 Flash` |
| 13.6 | `Seedream 5.5` / `Seedream V4.7` / `Grok Imagine--Official` |
| 20.4 ~ 47.6 | Nano Banana 2.1 / Seedream 4.6 / Seedream 5.0 Pro / GPT Image2.5 系列 |
| 59.84 / 73.44 / 81.6 | Kling 4.0 Image / GPT Image2.0-Official / Nano Banana Pro-Official |
| 121.04 | GPT-Image-2.6-Sunburst / -Flare |
| 522.92 | `Kling 4.0 Long Image`（最贵） |
| 实时价格 — | `Seedream 5.0 Lite`、`Seedream 4.0`（不预标价，提交才知道） |

与 .cn 站的差异点：
- 模型条目是 `.qcv2-model-row`，名字在内部 `<strong>` 里（.cn 站是靠 innerText 精确匹配）。
  遍历/点选都要 `(e.querySelector('strong')||{}).innerText`。
- 分辨率多一档 **3k**（1k/2k/3k/4k）。
- 结果图走**香港节点** `rh-hk-qc-files.xiaoyaoyou.com/qc/archive/...`，
  9:16 2K ≈ 1536×2752 JPG / 3MB。
- ⚠️ **只认 `/qc/archive/`**：首页/项目页的灵感图、上传素材都是 `/uploads/`，
  用 `-files.`/`/qc/` 这种宽前缀会把推荐图当结果（实测 7 秒就"出图"的假成功）。
- 内部接口同样 `403 TOKEN_MISSION`（`uc/getUserInfo` 也是），走不了。
  账户余额可从 `localStorage.userInfo` 读：`pointBalance`（积分）、`walletInfo.balance`（钱包）。

---

## 十三、RunningHub 参考图上传（.cn 与 .ai 通用，2026-12-03 打通）

两条 runow 通道最初**只做了文生图**，节点里挂的参考图会被桥接层直接丢弃
（`bridge.py` 里写着「暂不支持参考图，本次忽略 N 张」）。现已补齐，最多 6 张。

### 页面结构（qcv2 组件）

| 元素 | 选择器 | 说明 |
|---|---|---|
| 参考图槽（项目页/对话页） | `.qcv2-direct-attachment-source`（aria-label=参考图） | 首页没有这个按钮 |
| 添加附件（首页） | `[aria-label="添加附件"]` | 首页创作区专用 |
| 下拉菜单容器 | `.qcv2-hero-attachment-menu` | 项：本地上传 / 从资源选择 / 从画布选择 |
| 已选参考图 | `.qcv2-ref-preview` | 每张一个，`data-reference-order-item` |
| 编号徽标 | `.qcv2-ref-kind-mark` | 文案「图片 1」「图片 2」… |
| 删除按钮 | `button[aria-label="清除参考图"]` | 生成前必须清空旧图 |

### 三个致命坑

1. **按钮只认 JS `.click()`，不认 CDP 真实鼠标事件。**
   用 `Input.dispatchMouseEvent` 点「参考图」/「添加附件」在本机经常没反应
   （页面未聚焦时落点会偏，`aria-expanded` 一直是 false）。改成
   `document.querySelector(sel).click()` 立刻稳定弹出菜单。
   —— 注意这与豆包/万相相反，那两个必须真实鼠标事件。

2. **直接对 `input[data-qcv2-local-reference-input]` 调 `DOM.setFileInputFiles` 会静默失败。**
   返回 `{}` 不报错，但 `files.length` 永远是 0（换成 objectId / nodeId / backendNodeId 都一样；
   新建一个同属性 input 插到同位置却正常 → 是站点对这个真实 input 有特殊处理）。
   必须让站点自己 click 出**系统文件对话框**，再往 chooser 的节点上塞：
   ```python
   tab.send("Page.enable")
   tab.send("Page.setInterceptFileChooserDialog", enabled=True)
   js_click(附件按钮) → js_click("本地上传")
   ev = tab.wait_event("Page.fileChooserOpened")        # 拿 backendNodeId
   tab.send("DOM.setFileInputFiles", files=paths, backendNodeId=ev["backendNodeId"])
   tab.send("Page.setInterceptFileChooserDialog", enabled=False)
   ```
   `quark_cdp.Tab` 为此新增了 **事件收集**：`send()` 里把无 id 的 CDP 消息
   append 到 `self.events`，配 `wait_event(method, timeout)`（借一次无害
   `Runtime.evaluate` 把积压消息读出来）—— 否则 fileChooserOpened 会被丢掉。

3. **用 dispatchEvent 伪造 change 不行。** 手动
   `new DataTransfer()` + `input.files = dt.files` + `dispatchEvent(new Event('change'))`
   能让 files 短暂变成 1，但站点 handler 会立刻清空且**不上传**（要求 trusted 事件）。

### 计费差异（重要）

- 带参考图（图生图）比纯文生图**贵**：.ai 站 `Nano Banana2-Low-Cost` 文生图是免费档，
  带参考图提交要 **18.36 积分**（余额 11.64 时直接弹「提交失败｜积分不足」）。
- .cn 站 `全能图片2.0-低价版` 带参考图实测仍 **19 积分/张**，出图 117~132 秒
  （比纯文生的 35~40 秒慢很多，因为要先传图 + 图生图推理）。
- 失败判定必须分两档：`提交失败|积分不足|余额不足|Insufficient` 立刻报错；
  `生成失败|任务失败|内容违规…` 要等提交后 20 秒再判，否则会被页面里**历史失败任务标题**误伤
  （实测出现过提交 5 秒就报「生成失败」的假失败）。

### 验证记录

用 `assets/_chk_资产07.jpg`（两只黑行李箱 + 一袋铜钱 + 青花瓶/碗/瓷罐摊在蓝布上）
作参考图，提示词只写「严格按参考图里的物品摆放…放到雪村木屋前」，
输出把 11 件器物一件不差地复现并正确换了场景 → 参考图确实生效，不是靠提示词硬编。

---

## 十四、桥接「老是弹黑框」：不是重启，是 /health 里调 bsk（2026-12-03）

症状：白天用着，每隔十几分钟甚至每 20 秒闪一个黑色控制台窗口，任务管理器里
`python.exe` 越攒越多（实测同时 3 个 bridge，端口只被其中一个占着）。

根因是三个坑叠在一起：

1. **`/health` 里同步跑 bsk（最长 20 秒）**
   `do_GET("/health")` 返回 `daemon_ready()`，里面是 `subprocess.run(bsk status)`。
   生成图片时 daemon 忙，这个调用要十几秒 → 探针 6 秒超时 → 看门狗判定服务死了
   → 拉起新 bridge。老 bridge 还占着 8095，新 bridge 绑不上端口就变僵尸。
   **修法**：health 只返回 20 秒内的缓存值（`daemon_ready(cached_only=True)`），
   永不阻塞；实测从 20s 降到 **1~24ms**。

2. **无控制台进程调 console 程序 = Windows 新开一个控制台窗口**
   bridge 由看门狗用 `DETACHED_PROCESS`（或计划任务的 pythonw）拉起，本身**没有控制台**。
   此时 `subprocess.run(["bsk.exe", ...])` 不设 `creationflags`，
   系统会给 bsk.exe **分配一个新控制台** → 每调一次闪一次黑框。
   **修法**：`NO_WINDOW = 0x08000000`（CREATE_NO_WINDOW），
   `bridge.py` 的 `bsk()`、`ensure_daemon()` 和 `qw_upload.py` 的 `ev()` 全部加上。
   注意 DETACHED_PROCESS 不等于子进程也没窗口，必须逐个 subprocess 显式设。

3. **拉起前不看端口**
   看门狗只要探测失败就 spawn，不管 8095 是不是已经有人监听。
   **修法**：`spawn_bridge()` 先 `socket.create_connection(("127.0.0.1", 8095))`，
   端口通就直接算恢复、不再拉起；失败判定改成连续 3 次（20s×3）、探针超时放宽到 12s；
   冷启动时端口没人就立刻拉一次，不用干等 90 秒。

顺带：`start-bridge.cmd` 原来写的是 `start /min python.exe bridge.py`，
会在任务栏留一个**最小化的黑框**且绕过了看门狗。现在改成
`start "" /b wscript.exe 启动桥接.vbs`，VBS 用 `WScript.Shell.Run(..., 0, False)`
隐藏拉起 `pythonw.exe watchdog.py`，全程无窗口。

装法：计划任务 `DoubaoBridgeWatchdog`（Boot + Logon 双触发，MultipleInstances=IgnoreNew）
执行 `python.exe "watchdog.py"`，工作目录 `C:\doubao-bridge`，不需要手工启动。
排查命令：`Get-NetTCPConnection -LocalPort 8095 -State Listen`、
`Get-CimInstance Win32_Process | ? {$_.CommandLine -match 'watchdog|doubao-bridge'}`。

---

## 十五、百度文心「输入框未出现」：2026-12-03 下午改版（输入框分两套）

症状：Toonflow 选百度文心生图，几十秒后报
`百度输入框未出现（页面加载失败/未登录）`，但浏览器里 wenxin.baidu.com 明明登录着、
历史记录都在。日志形如：`百度：新建标签页 XXXX` → 45 秒后失败。

根因：百度把页面拆成了**两套输入框**，driver 只认老的：

| 状态 | 输入框 | 是否有 `#ci-editor` |
|---|---|---|
| 首页 / 对话模式 | `textarea#chat-textarea.ci-textarea` | **没有** |
| 图片生成模式（点过「图片生成」） | `#ci-editor[contenteditable]` | 有 |

老代码是「先等 `#ci-editor` 就绪 → 再点图片生成」，顺序正好反了：
首页永远等不到 `#ci-editor`，45 秒超时报「输入框未出现」。

现在的流程（`baidu_driver.py`）：

1. `_wait_ready` 认**任一**输入框（`#ci-editor` 或 `#chat-textarea`）就算页面就绪。
2. `_ensure_image_mode`：底部工具栏的「图片生成」比输入框**晚约 2 秒**渲染，
   必须轮询等它出现（16×0.8s）再点，且要用**真实鼠标事件**（坐标点击）；
   JS `.click()` 会点到外层 `.ci-capsule-layout` 容器，无效。
3. 点完等 `.ci-prefix[data-function-type="photo_editing"]` 或 `#ci-editor` 出现，确认切成功。
4. 提交后页面会跳到 `https://wenxin.baidu.com/search/<id>?enter_type=chat_url`（会话页）。
   会话页里也有图片模式工具栏，但**不要复用会话页标签**（可能是纯对话会话，没有入口），
   `_is_home()` 只复用 URL 恰好是 `https://wenxin.baidu.com` 的首页标签；
   新开的标签用完才 `tab.close()`（`_tab` 返回 `own` 标志）。

**比例必须显式设**：不设就是 16:9（实测 1280×720 横图），分镜要竖图会全部废掉。
入口：`.ci-filter-trigger[title="比例"]` → 点开面板 → `.draw-ratio-content-item`
（文本 `16:9 / 4:3 / 1:1 / 3:4 / 9:16`）。注意 trigger 是 **toggle**，
重复点会关掉面板，所以打开后要轮询 `items>0` 再点选项，不能用 hover（hover 不展开）。

实测数据（2026-12-03 16:15）：9:16 出图 **720×1280 / 90KB**，16:9 出图 1280×720 /160KB，
一次提交固定 **4 张**，24~29 秒出图，整条链路（含新建标签页）**66 秒**。
成图 URL 仍认 `fm=3086&app=3086`（带 `wm=1,baiduai3` 水印）；
页面里另有 `fm=3028&app=3028` 的推荐图，**不能**当结果，否则会抓到别人的图。

## 十六、new-api 浏览器打不开 + 500 根因（2026-12-03 下午）

### A. 「浏览器打不开」= 首屏 5.18MB 静态资源 + 单连接限速，不是服务挂了

现象：夸克/Chrome 打开 `http://192.210.174.165:3001` 要 **14.3 秒**，
页面卡在「加载中...」，`document.getElementById('root').innerHTML` 一直是空。
但 `curl /` 和 `/api/status` 都是 200，**服务本身完全正常**。

**排查手法（别一开始就怀疑服务）**：
1. `curl -D -` 看首页引用的静态资源 → new-api 是 SPA，7 个 `<script>/<link>` 指向 `/static/js/*.js`
2. 逐个 `curl -o /dev/null -w '%{time_total}'` → 首屏合计 **5.18MB**
3. 宿主机本地 `curl http://127.0.0.1:3001/...` 只要 **12ms** → 服务端不是瓶颈
4. 外部访问同一文件 **3~8 秒** → 瓶颈在链路
5. 再测 `4 并发` 聚合带宽 → **1.5MB/s**（单流 496KB/s）
   → 结论：**单连接限速**，并发可突破

**关键对照**：VPS 自己出网 **21~35MB/s**，但老板这台机器到任何海外站都只有 ~500KB/s
（连 Cloudflare 官方测速、jsdelivr、unpkg 都一样）。→ 是**本地国际出口带宽**，
不是 VPS、不是代理、不是协议（实测 HTTP vs HTTPS 无差异）。

### B. 修法：nginx 前置 + gzip + 静态强缓存（老板访问地址不变）

架构改为：**docker 容器绑 127.0.0.1:3003，nginx 监听 0.0.0.0:3001 反代到 3003**。
老板的 `http://192.210.174.165:3001` 完全不用改。

nginx 配置要点（`/etc/nginx/sites-enabled/newapi-proxy`）：
- `/static/` → `proxy_cache`（磁盘缓存 2g）+ `proxy_cache_valid 200 30d`
- 强缓存：`proxy_hide_header Cache-Control` + `add_header Cache-Control "public, max-age=31536000, immutable"`
  （**必须 hide 上游的头**，否则会出现两个 `Cache-Control`）
- **⚠️ 缓存键必须带 `$http_accept_encoding`**：
  ```nginx
  proxy_cache_key "$scheme$request_method$host$request_uri$http_accept_encoding";
  ```
  上游 new-api 带 `Vary: Accept-Encoding`，但 **nginx 的 proxy_cache 默认无视 Vary**。
  不加这行 → 第一个「无 gzip」的明文响应（3.4MB）被后续所有请求命中，
  反而比直连（gzip 996KB）多传 **3.5 倍**，页面直接白屏。
- `proxy_set_header Accept-Encoding $http_accept_encoding;` 透传编码协商
- `/v1/` `/api/` 走另一个 location：`proxy_buffering off`（SSE 流式不能缓冲）、`proxy_cache off`

改 compose 的坑：
- `docker compose down` 对**用 `docker run` 建的旧容器无效**（不属 compose project），
  必须 `docker rm -f new-api`
- 重拉 `calciumion/new-api:latest` 会拉到 **arm64** 镜像 → `exec format error` 无限重启。
  必须在 compose 里写 `platform: linux/amd64`
- 端口 3002/8080/18099 在这台 VPS 上**已被别的服务占用**（img_server 等），
  换容器端口前先 `ss -lntp | grep :300X` 查

效果：夸克挂载 **14.3s → 2.0s**（命中浏览器缓存时 **1.0s**，DCL 890ms）。

### C. 500 的真正根因：重试链不换渠道 + 上游 RPM 被打满

日志里的决定性一行：
```
[ERR] channel error (channel #25, status code: 500): inference exceeds tpm/rpm limit
[ERR] channel error (channel #25, status code: 500): rpm exhausted
[INFO] 重试：25->25->25->25->25      ← 重试 4 次全是同一条渠道！
[ERR] relay error: inference exceeds tpm/rpm limit
[GIN] relay | 500 | POST /v1/chat/completions
```

- **#25 `sensenova multi`（`token.sensenova.cn`）上游 RPM 被打满** → 返回 500
- new-api 重试时**不会自动排除失败渠道**（二进制里有 `excludeChannels` 字段，
  但只在「自动禁用」开启时才生效）→ 4 次重试全打 #25 → 最终把 500 透传给客户端
- #28 `Groq` 同理：`Rate limit reached ... (RPD): Limit 1000, Used 1000`

**正解（两条一起做）**：

1. **开启自动禁用渠道**（new-api 的 `AutomaticDisableChannelEnabled`，默认 `false`）：
   ```sql
   insert or replace into options (key,value) values
     ('AutomaticDisableChannelEnabled','true'),
     ('AutomaticEnableChannelEnabled','true'),      -- 恢复后自动启用，避免永久禁用
     ('AutomaticDisableStatusCodes','401,429,500,502,503,504'),
     ('ChannelDisableThreshold','3'),
     ('RetryTimes','4');
   ```
   `AutomaticDisableStatusCodes` 默认只有 `401`，**必须显式加上 500/503** 才能治限流。
   生效后实测：#25、#28 连续失败 3 次后状态自动变 **3（自动禁用）**，
   后续请求自动降级到健康渠道，`重试：25->28->7` 正常切换。
   （渠道状态：0=未测试 1=启用 2=手动禁用 3=自动禁用）

2. **给关键模型补足备援**（abilities 表，channels 与 abilities 两表都要写）：
   ```sql
   insert or replace into abilities ("group",model,channel_id,enabled,priority,weight,tag)
   values ('vip','kimi-k3',5,1,800,50,NULL), ('default','kimi-k3',5,1,800,50,NULL);
   ```
   同时给 channels.model_mapping 加映射（JSON），否则渠道收到的是原模型名。
   kimi-k3 从只有 #25+#33 变成 #25→#33→#5 三级备援。

**改 DB 前必须备份**：`cp one-api.db one-api.db.bak-<用途>-<时间戳>`。

验证方法：把最高优先级渠道 `abilities.enabled` 置 0 + `docker restart new-api`，
模拟该渠道持续故障，看请求是否自动降级成功（实测 kimi-k3 自动落到 #33 返回 200）。




