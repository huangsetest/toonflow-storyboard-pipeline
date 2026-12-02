/**
 * 豆包生图（浏览器直连）媒体供应商
 *
 * 不调用豆包官方 API，而是通过本机桥接服务 http://127.0.0.1:8095
 * 驱动已登录豆包的 Chrome（bsk 扩展实例 e599e111）在网页上出图。
 *
 * 依赖：C:\doubao-bridge\bridge.py 正在运行，且 Chrome 里豆包保持登录。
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

const version = "2.0.0";

function withRatio(prompt: string, ratio?: string) {
  if (!ratio) return prompt;
  return `${prompt}（画面比例 ${ratio}）`;
}

export default {
  id: "doubao",
  label: "豆包（浏览器直连）",
  icon: "data:image/svg+xml;base64,PHN2ZyB4bWxucz0iaHR0cDovL3d3dy53My5vcmcvMjAwMC9zdmciIHZpZXdCb3g9IjAgMCA2NCA2NCIgd2lkdGg9IjY0IiBoZWlnaHQ9IjY0Ij48ZGVmcz48bGluZWFyR3JhZGllbnQgaWQ9ImciIHgxPSIwIiB5MT0iMCIgeDI9IjEiIHkyPSIxIj48c3RvcCBvZmZzZXQ9IjAiIHN0b3AtY29sb3I9IiMyQkU0QzgiLz48c3RvcCBvZmZzZXQ9IjEiIHN0b3AtY29sb3I9IiMzQTdCRkQiLz48L2xpbmVhckdyYWRpZW50PjwvZGVmcz48cmVjdCB3aWR0aD0iNjQiIGhlaWdodD0iNjQiIHJ4PSIxNiIgZmlsbD0idXJsKCNnKSIvPjxwYXRoIGQ9Ik0yMCAyMmgyNGE0IDQgMCAwIDEgNCA0djEzYTQgNCAwIDAgMS00IDRIMzFsLTggN3YtN2gtM2E0IDQgMCAwIDEtNC00VjI2YTQgNCAwIDAgMSA0LTR6IiBmaWxsPSIjZmZmIiBvcGFjaXR5PSIuOTUiLz48Y2lyY2xlIGN4PSIyNiIgY3k9IjMyIiByPSIyLjYiIGZpbGw9IiMzQTdCRkQiLz48Y2lyY2xlIGN4PSIzMiIgY3k9IjMyIiByPSIyLjYiIGZpbGw9IiMzQTdCRkQiLz48Y2lyY2xlIGN4PSIzOCIgY3k9IjMyIiByPSIyLjYiIGZpbGw9IiMzQTdCRkQiLz48L3N2Zz4=",
  version,
  readme: `用本机已登录的豆包网页出图，不消耗 API 额度。
 \n 需要先运行桥接服务：\`python C:\\doubao-bridge\\bridge.py\`（默认监听 127.0.0.1:8095），
 并保持 Chrome 里 doubao.com 处于登录状态。
 \n 出图为豆包原生分辨率（约 2K），右下角带「豆包 AI 生成」水印。`,
  rules,
  models: [
    {
      id: "doubao-image",
      label: "豆包生图（浏览器）",
      type: "image",
      mode: ["text"],
      imageRatios: ["1:1", "4:3", "3:4", "16:9", "9:16"],
    },
  ] satisfies ProviderModel[],
  async generateImage(request: ImageRequest): Promise<MediaAsset[]> {
    const baseUrl = (this.config.baseUrl?.trim() || "http://127.0.0.1:8095").replace(/\/$/, "");
    // 单张图通常 20~60 秒，给足 10 分钟
    const signal = AbortSignal.any([AbortSignal.timeout(10 * 60_000), ...(this.signal ? [this.signal] : [])]);

    const response = await this.tool.fetch(`${baseUrl}/v1/images/generations`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        model: "doubao-image",
        prompt: withRatio(request.prompt, request.ratio),
        n: request.n ?? 1,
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
        /* 忽略解析失败 */
      }
      throw new Error(`豆包生图失败：${message}`);
    }

    const data = (await response.json()) as { data?: { url?: string }[] };
    const urls = (data?.data ?? [])
      .map((item) => item?.url)
      .filter((url): url is string => typeof url === "string" && url.length > 0);
    if (!urls.length) throw new Error("豆包未返回图片地址");

    return urls.map((url) => ({ mediaType: "image", type: "url", url }) as MediaAsset);
  },
} satisfies ProviderDefinition<typeof rules>;
