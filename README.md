# toonflow-storyboard-pipeline

把 **Toonflow**（Electrobun + bun 的 AI 分镜工具）变成一条可编程的流水线：
**剧本 → 分镜节点 → 资产节点 → 资产图 → 参考图连线 → 分镜图 → 验收页**，
全部通过本地 MCP 驱动，生图走**已登录的网页版千问/豆包**（不烧 API 额度）。

> 实测产出：一部 3000 字盗墓题材剧本，16 个分镜 + 8 个资产，27 节点 / 26 条参考图连线，
> 16 张 2K 竖屏分镜图全自动跑完，人物与场景在镜头间保持一致。

## 它解决什么问题

| 痛点 | 这里的做法 |
|---|---|
| Toonflow 端口、令牌、`connectionId` 每次重启都变 | `tfctl.py` 全部自动发现，脚本里没有硬编码 |
| 节点太多，一个个手点 | `build_canvas.py` 按一份 `plan.json` 批量建节点 + 写提示词 + 设模型 + 连线 |
| 资产图连进去了，人物还是不像 | `wire_refs.py` 同时写 `{{ref N}}` 占位符和 `referenceOrder`，锁死「第几张图是谁」 |
| 网页版生图点不动按钮、取不到图 | `bridge.py` + `qwen_driver.py` 处理 overlay、事件派发、懒加载基线、参考图上传 |
| 批量跑一半挂了要重来 | `run_shots.py` 断点续跑，单镜超时自动取消，失败重试一轮 |
| 跑完不知道哪张有问题 | `gallery.py` 出一页总览，每格标注该镜 @ 了哪些资产 |

## 快速开始

```bash
# 1. 供应商文件
cp providers/*.ts "$LOCALAPPDATA/local.toonflow.desktop/stable/data/providers/"
#    settings.json -> settings.mcp.enabled = true

# 2. 启动 Toonflow（必须用 bun，点 launcher.exe 会崩）
cd "$LOCALAPPDATA/local.toonflow.desktop/stable/app/bin" && ./bun.exe ../Resources/main.js &

# 3. 启动生图桥接（需 bsk + 已登录的 Chrome）
bsk browsers                      # 找到已登录千问/豆包的实例 ID
BSK_INSTANCE=<id> python scripts/bridge.py &

# 4. 建画布 / 写参考图 / 批量出图 / 验收
python scripts/build_canvas.py references/plan.example.json
python scripts/run_shots.py --canvas 第1章分镜.json --only 分镜01 --force   # 先验一张
python scripts/run_shots.py --canvas 第1章分镜.json --prefix 分镜
python scripts/gallery.py  --canvas 第1章分镜.json --dir "$PWD/项目目录"
```

> ⚠️ `wire_refs.py` 要在 **Toonflow 关闭状态**下跑（应用会用内存状态覆盖画布文件）。
> 完整顺序：`build_canvas` → 关应用 → `wire_refs` → 开应用 → `run_shots`。

## 架构

```
                       ┌──────────────────────────────┐
   剧本 / plan.json ──▶ │ build_canvas.py  (MCP)       │──▶ 画布：资产节点 + 分镜节点 + 连线
                       └──────────────────────────────┘
                       ┌──────────────────────────────┐
                       │ wire_refs.py     (画布 JSON) │──▶ {{ref N}} + referenceOrder
                       └──────────────────────────────┘
                       ┌──────────────────────────────┐        ┌─────────────────────┐
                       │ run_shots.py     (MCP)       │──HTTP─▶│ bridge.py :8095     │
                       └──────────────────────────────┘        │  ├ 千问（多参考图） │
                                                               │  └ 豆包（无参考图） │
                                                               └──────────┬──────────┘
                                                                          │ bsk
                                                                  Chrome（已登录）
```

- `providers/qianwen.ts` 把 Toonflow 节点的连线图片转成 dataURI POST 给桥接，
  桥接再通过 `qw_upload.py` 把图塞进千问页面的上传框，实现「参考图真正参与生成」。
- 桥接对外是 OpenAI 兼容接口，所以任何支持 `/v1/images/generations` 的客户端都能用。

## 能力边界（诚实说明）

- 网页版出图有额度：千问消耗积分，豆包每天有免费张数。耗尽后接口会**快速报错**而不是超时。
- 豆包不支持参考图（换脸严重），人物一致性必须用千问通道。
- 千问后端会切换模型（`Qwen-Image 3.0` ↔ `Wan 2.7-Image`），尺寸与水印会随之变化。
- AI 画中文牌匾容易乱序，提示词里建议写「牌匾文字虚化」。

更多坑与实测结论见 [`references/pitfalls.md`](references/pitfalls.md)。

## 依赖

- Python 3.10+（标准库为主，参考图上传需 `Pillow`）
- `bsk` CLI + Chrome `browser-skill` 扩展（已登录千问 / 豆包）
- Toonflow 桌面版

## License

MIT
