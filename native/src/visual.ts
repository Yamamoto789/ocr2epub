// Rules for the optional vision model check. The desktop process validates the same settings again.
export type Provider = "off" | "ollama" | "vllm" | "novita" | "compatible"
export type Visual = {
  provider: Provider
  endpoint: string
  model: string
  scope: "smart" | "all"
  crop: boolean
  limit: number
  workers: number
  consent: boolean
  apiKey?: string
}
export type VisualResult = {
  selected: number
  completed: number
  failed: number
  cached: number
  requests: number
  inputTokens: number
  outputTokens: number
  estimatedUsd: number | null
  unknownUsage: number
  skipped: number
  error?: string | null
}
export type Evidence = {
  reading: string
  verdict: "candidate" | "original" | "other" | "new"
  weight: number
}
type Reading = { candidate: string; options?: Record<string, string>; visual?: Evidence }

export const off: Visual = {
  provider: "off",
  endpoint: "",
  model: "",
  scope: "smart",
  crop: true,
  limit: 20,
  workers: 1,
  consent: false,
}
export const services: Record<Provider, { endpoint: string; model: string }> = {
  off: { endpoint: "", model: "" },
  ollama: { endpoint: "http://127.0.0.1:11434/v1/chat/completions", model: "deepseek-ocr:3b" },
  vllm: { endpoint: "http://127.0.0.1:8000/v1/chat/completions", model: "deepseek-ai/DeepSeek-OCR-2" },
  novita: { endpoint: "https://api.novita.ai/openai/chat/completions", model: "deepseek/deepseek-ocr-2" },
  compatible: { endpoint: "", model: "" },
}

/** Where the images go. A compatible service may forward them, so it always counts as external. */
export function destination(v: Visual) {
  let url: URL | undefined
  try {
    url = new URL(v.endpoint.trim())
  } catch {
    // Incomplete input. `problem` tells the user.
  }
  const local = !!url && ["localhost", "127.0.0.1", "[::1]"].includes(url.hostname)
  const external = v.provider === "novita" || v.provider === "compatible"
  return { url, local, external, cloud: external && !local && url?.protocol === "https:" }
}

export type Problem = { field: "endpoint" | "model" | "limit" | "key" | "consent"; text: string }

/** The first thing that prevents a conversion. `savedKey` tells whether NOVITA_API_KEY is set. */
export function problem(v: Visual, savedKey = false): Problem | undefined {
  if (v.provider === "off") return
  const { url, local, external, cloud } = destination(v)
  const plainLocal = local && /^https?:$/.test(url!.protocol)
  if (!(cloud || plainLocal))
    return {
      field: "endpoint",
      text: external
        ? "請輸入完整的視覺服務位址。外部服務須使用 HTTPS"
        : "本機視覺服務的位址須指向這部電腦，例如 127.0.0.1",
    }
  if (url!.username || url!.password || /[?#]/.test(url!.href) || !url!.pathname.endsWith("/chat/completions"))
    return { field: "endpoint", text: "視覺服務位址須以 /chat/completions 結尾，且不含帳號或參數" }
  const model = v.model.trim()
  if (!model) return { field: "model", text: "請輸入視覺模型名稱" }
  if (v.provider === "ollama" && /[-:]cloud$/.test(model))
    return { field: "model", text: "Ollama 的雲端模型會把影像傳到網路，請改用本機模型" }
  if (!Number.isInteger(v.limit) || v.limit < 1 || v.limit > 5000)
    return { field: "limit", text: "複查頁數上限請輸入 1 到 5000 的整數" }
  if (v.provider === "novita" && !v.apiKey?.trim() && !savedKey)
    return { field: "key", text: "請輸入 Novita API 金鑰" }
  if (external && !v.consent)
    return { field: "consent", text: "開始前，請先確認是否同意傳送頁面影像" }
}

/** Settings to send. The check depends on proofreading, and keys stay out of local requests. */
export function request(v: Visual, proof: boolean): Visual {
  if (!proof || v.provider === "off") return off
  const { apiKey, ...rest } = v
  const key = destination(v).cloud && apiKey?.trim()
  return { ...rest, endpoint: v.endpoint.trim(), model: v.model.trim(), ...(key ? { apiKey: key } : {}) }
}

const families: Record<string, string> = {
  vision: "Apple Vision",
  zoom: "Apple Vision",
  tesseract: "Tesseract",
  detail: "Tesseract",
  visual: "視覺模型",
  bert: "中文模型",
  dash_check: "排版規則",
}
// The report counts readings as equal when they differ only in width or spacing.
const plain = (text: string) => text.normalize("NFKC").replace(/\s/g, "")

/** Engines that suggested the candidate. Two passes of the same engine count once. */
export function sources({ candidate, options = {}, visual }: Reading) {
  const names = Object.entries(options)
    .filter(([, text]) => plain(text) === plain(candidate))
    .map(([name]) => families[name] ?? name)
  if (visual?.verdict === "candidate") names.push(families.visual)
  return [...new Set(names)]
}

export function explainEvidence({ reading, verdict, weight }: Evidence) {
  if (verdict === "new" && weight <= 1) return "只有視覺模型提出這項差異，請對照原頁"
  // The report lists readings that differ, so agreement with the text may go uncounted.
  if (verdict === "original" && weight <= 1) return "視覺模型支持原文"
  const finding = {
    candidate: "視覺模型支持候選讀法",
    original: "視覺模型支持原文",
    other: reading ? `視覺模型另讀作「${reading}」` : "視覺模型認為此處沒有文字",
    new: "視覺模型提出的新差異",
  }[verdict]
  return finding + (weight > 1 ? `，${weight} 類獨立 OCR 來源一致` : "，沒有其他 OCR 佐證")
}

export function summarize(v: VisualResult, external: boolean) {
  const count = (n: number) => n.toLocaleString("en-US")
  const work = [`視覺複查完成 ${count(v.completed)} / ${count(v.selected)} 頁`]
  if (v.cached) work.push(`快取 ${count(v.cached)}`)
  if (v.failed) work.push(`失敗 ${count(v.failed)}`)
  if (v.skipped) work.push(`超出上限未複查 ${count(v.skipped)}`)
  if (!v.requests) return { work: work.join(" · "), usage: "沒有送出新的請求" }
  const usage = [
    `請求 ${count(v.requests)} 次`,
    `Token 輸入 ${count(v.inputTokens)}、輸出 ${count(v.outputTokens)}`,
  ]
  if (v.unknownUsage) usage.push(`${count(v.unknownUsage)} 次未回報用量`)
  if (external)
    usage.push(
      v.estimatedUsd == null
        ? "費用未知，請以服務帳單為準"
        : `估計${v.unknownUsage ? "至少" : "約"} US$${v.estimatedUsd.toFixed(4)}`,
    )
  return { work: work.join(" · "), usage: usage.join(" · ") }
}
