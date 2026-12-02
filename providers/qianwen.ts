/**
 * 千问生图（浏览器直连）
 *
 * 通过本机桥接 http://127.0.0.1:8095 驱动已登录千问的 Chrome，
 * 在 create.qianwen.com 的「图片生成」里出图，消耗千问积分而非 API 额度。
 * 支持参考图：连到节点上的图片会作为「参考内容」上传到千问页面。
 *
 * 依赖：C://doubao-bridge//bridge.py 运行中，且 Chrome 里 create.qianwen.com 已登录。
 */

const rules = [
  {
    type: "input",
    field: "baseUrl" as const,
    title: "桥接服务地址",
    value: "http://127.0.0.1:8095",
    props: { placeholder: "http://127.0.0.1:8095" },
  },
] as const;

const version = "2.1.0";

function withRatio(prompt: string, ratio?: string) {
  if (!ratio) return prompt;
  return `${prompt}（画面比例 ${ratio}）`;
}

function toBase64(data: Uint8Array): string {
  let binary = "";
  const chunk = 0x8000;
  for (let i = 0; i < data.length; i += chunk) {
    const slice = data.subarray(i, i + chunk);
    binary += String.fromCharCode.apply(null, Array.from(slice) as unknown as number[]);
  }
  return btoa(binary);
}

function splitDataUrl(value: string): { mimeType: string; payload: string } {
  const comma = value.indexOf(",");
  if (comma < 0) return { mimeType: "image/png", payload: value };
  const head = value.slice(0, comma);
  const mime = head.slice(5).split(";")[0] || "image/png";
  return { mimeType: mime, payload: value.slice(comma + 1) };
}

async function toDataUrl(context: { tool: { fetch: typeof fetch } }, input: MediaInput): Promise<string> {
  if (input.type === "base64") {
    const split = splitDataUrl(input.data);
    return `data:${input.mimeType || split.mimeType};base64,${split.payload}`;
  }
  if (input.type === "binary") {
    return `data:${input.mimeType || "image/png"};base64,${toBase64(input.data)}`;
  }
  const url = (input.url || "").trim();
  if (!/^https?:/i.test(url)) {
    throw new Error("参考素材地址无效，只支持 HTTP(S) 地址或素材数据");
  }
  const res = await context.tool.fetch(url);
  if (!res.ok) throw new Error(`读取参考素材失败，HTTP ${res.status}`);
  const buf = new Uint8Array(await res.arrayBuffer());
  const ct = res.headers.get("content-type") || input.mimeType || "image/png";
  return `data:${ct.split(";")[0]};base64,${toBase64(buf)}`;
}

export default {
  id: "qianwen",
  label: "千问（浏览器直连）",
  icon: "data:image/svg+xml;base64,PHN2ZyB4bWxucz0iaHR0cDovL3d3dy53My5vcmcvMjAwMC9zdmciIHZpZXdCb3g9IjAgMCA2NCA2NCIgd2lkdGg9IjY0IiBoZWlnaHQ9IjY0Ij48ZGVmcz48bGluZWFyR3JhZGllbnQgaWQ9ImciIHgxPSIwIiB5MT0iMCIgeDI9IjEiIHkyPSIxIj48c3RvcCBvZmZzZXQ9IjAiIHN0b3AtY29sb3I9IiM3QjVDRkYiLz48c3RvcCBvZmZzZXQ9IjEiIHN0b3AtY29sb3I9IiMzRkE5RkYiLz48L2xpbmVhckdyYWRpZW50PjwvZGVmcz48cmVjdCB3aWR0aD0iNjQiIGhlaWdodD0iNjQiIHJ4PSIxNiIgZmlsbD0idXJsKCNnKSIvPjxwYXRoIGQ9Ik0zMiAxM2w0LjYgMTEuNEw0OCAyOWwtMTEuNCA0LjZMMzIgNDVsLTQuNi0xMS40TDE2IDI5bDExLjQtNC42eiIgZmlsbD0iI2ZmZiIgb3BhY2l0eT0iLjk1Ii8+PGNpcmNsZSBjeD0iNDciIGN5PSI0NyIgcj0iNCIgZmlsbD0iI2ZmZiIgb3BhY2l0eT0iLjgiLz48L3N2Zz4=",
  version,
  readme: `用本机已登录的千问创作页出图（Qwen-Image 3.0），不走 API。
 需要桥接服务运行（127.0.0.1:8095），并保持 Chrome 里 create.qianwen.com 处于登录状态。
 支持连入参考图：最多 3 张，会作为「参考内容」上传到千问页面。
 默认 1K 分辨率；每次生成消耗千问积分。`,
  rules,
  models: [
    {
      id: "qianwen-image",
      label: "千问生图（Qwen-Image 3.0·支持参考图）",
      type: "image",
      mode: ["text", "multiReference"],
      imageRatios: ["1:1", "4:3", "3:4", "16:9", "9:16", "2:3", "3:2"],
    },
  ] satisfies ProviderModel[],
  async generateImage(request: ImageRequest): Promise<MediaAsset[]> {
    const baseUrl = (this.config.baseUrl?.trim() || "http://127.0.0.1:8095").replace(/\/$/, "");
    const signal = AbortSignal.any([AbortSignal.timeout(10 * 60_000), ...(this.signal ? [this.signal] : [])]);

    const refs: string[] = [];
    for (const image of (request.images ?? []).slice(0, 3)) {
      refs.push(await toDataUrl(this, image));
    }

    const response = await this.tool.fetch(`${baseUrl}/v1/images/generations`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        model: "qianwen-image",
        prompt: withRatio(request.prompt, request.ratio),
        n: request.n ?? 1,
        images: refs,
      }),
      signal,
    });

    if (!response.ok) {
      let message = `HTTP ${response.status}`;
      try {
        const body = (await response.json()) as { error?: { message?: string } | string };
        const err = body?.error;
        message = (typeof err === "string" ? err : err?.message) || message;
      } catch {
        /* 忽略 */
      }
      throw new Error(`千问生图失败：${message}`);
    }

    const data = (await response.json()) as { data?: { url?: string }[] };
    const urls = (data?.data ?? [])
      .map((item) => item?.url)
      .filter((url): url is string => typeof url === "string" && url.length > 0);
    if (!urls.length) throw new Error("千问未返回图片地址");

    return urls.map((url) => ({ mediaType: "image", type: "url", url }) as MediaAsset);
  },
} satisfies ProviderDefinition<typeof rules>;
