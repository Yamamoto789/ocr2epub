import { useEffect, useRef, useState } from "react"
import { createRoot } from "react-dom/client"
import { Channel, invoke } from "@tauri-apps/api/core"
import { getCurrentWebview } from "@tauri-apps/api/webview"
import {
  ArrowRight,
  BookOpen,
  Check,
  ChevronLeft,
  ChevronRight,
  CircleAlert,
  Cloud,
  FileText,
  FolderOpen,
  HardDrive,
  LoaderCircle,
  ScanLine,
  ShieldCheck,
  Square,
  Upload,
} from "lucide-react"
import "./style.css"
import icon from "../src-tauri/icons/book.svg"
import {
  correctable,
  explainBook,
  explainScores,
  isApplied,
  remaining,
  settle,
  summarizeBook,
  summarizeCorrection,
  type BookGlyph,
  type Correction,
  type Glyph,
} from "./correction"
import {
  explainPosition,
  frame,
  locate,
  pngSize,
  surroundings,
  type Box,
  type Mark,
  type Size,
} from "./position"
import {
  destination,
  explainEvidence,
  off,
  problem,
  request,
  services,
  sources,
  summarize,
  type Evidence,
  type Problem,
  type Provider,
  type Visual,
  type VisualResult,
} from "./visual"

type Boot = { folder: string; mac: boolean; sample: string | null; capacity: number; novitaKey: boolean }
type Book = { title: string; pages: number; page: number; path: string; bytes: number; image: string }
type Options = {
  language: string
  engine: string
  title: string
  pages: string
  workers: number
  acceleration: "auto" | "cpu" | "hardware" | "ane" | "tiny4" | "tiny6" | "hybrid"
  batch: number
  proof: boolean
  autoCorrect: boolean
  bookGlyphs: boolean
  force: boolean
  smartLayer: boolean
  autoToc: boolean
  visual: Visual
}
type Change = Partial<Omit<Options, "visual">> & { visual?: Partial<Visual> }
type Progress = { stage: string; current: number; total: number; page?: number }
type Result = {
  file: string
  folder: string
  pages: number
  textOk: boolean
  structural: boolean
  review: number | null
  warning: string | null
  navigation?: { count: number; pdf: boolean; warning?: string }
  layerSwitches?: number
  imagePages: number[]
  visual?: VisualResult | null
  correction?: Correction | null
}
/** A result together with the document it came from. */
type Finished = Result & { source: Book }
const labels: Record<string, string> = {
  primary: "多程序文字辨識",
  parallel: "並行校對",
  validate: "檢查校對資料",
  ocr: "轉換頁面",
  bert: "中文模型校對",
  tesseract: "文字辨識",
  vision: "Vision 比對",
  detail: "高解析度比對",
  zoom: "Vision 放大比對",
  compare: "整理校對報告",
  visual: "視覺模型複查",
  learnGlyphs: "學習本書字形",
  glyph: "比對字形",
}
const defaults: Options = {
  language: "zh-Hant",
  engine: "tesseract",
  title: "",
  pages: "all",
  proof: false,
  autoCorrect: false,
  bookGlyphs: true,
  workers: 0,
  acceleration: "auto",
  batch: 1,
  force: false,
  smartLayer: true,
  autoToc: true,
  visual: off,
}
const nameOf = (path: string) => path.split(/[\\/]/).pop()
const explain = (error: unknown) =>
  String(error) === "CANCELLED" ? "已停止處理。下次轉換可重用已辨識的頁面。" : String(error)

type Difference = {
  category: string
  page: number
  before: string
  original: string
  after: string
  candidate: string
  options?: Record<string, string>
  lm?: { top?: string; signal?: string } | null
  visual?: Evidence
  glyph?: Glyph
}
/** A place from one report on one loaded page. Loading anything else makes it outdated. */
type Selection = { item: Difference; book: Book; result: Finished }
type Preview = { src: string; size?: Size }

function VisualSettings({
  value: v,
  savedKey,
  issue,
  change,
}: {
  value: Visual
  savedKey: boolean
  issue?: Problem
  change: (visual: Partial<Visual>) => void
}) {
  const { url, external, cloud } = destination(v)
  const invalid = (field: Problem["field"]) =>
    issue?.field === field ? { "aria-invalid": true, "aria-describedby": "visual-problem" } : {}
  const plainInput = { spellCheck: false, autoCapitalize: "off", autoCorrect: "off", autoComplete: "off" } as const
  return (
    <div className="visual" role="group" aria-label="視覺模型複查">
      <label>
        視覺模型複查（選用）
        <select
          value={v.provider}
          onChange={(e) => {
            const provider = e.target.value as Provider
            // A key belongs to one service and never follows the user to another.
            change({ provider, ...services[provider], apiKey: undefined })
          }}
        >
          <option value="off">關閉</option>
          <option value="ollama">Ollama · 本機</option>
          <option value="vllm">vLLM · 本機</option>
          <option value="novita">Novita AI · 雲端</option>
          <option value="compatible">其他 OpenAI 相容服務</option>
        </select>
      </label>
      {v.provider === "off" ? (
        <small>用獨立的視覺模型重讀頁面影像，協助判斷 OCR 分歧。只提供佐證，不修改正文。</small>
      ) : (
        <>
          {v.provider === "novita" ? (
            <small>固定連線至 {url?.host}，使用 {v.model}</small>
          ) : (
            <>
              <label>
                服務位址
                <input
                  type="url"
                  {...plainInput}
                  {...invalid("endpoint")}
                  value={v.endpoint}
                  placeholder="https://example.com/v1/chat/completions"
                  onChange={(e) => change({ endpoint: e.target.value, apiKey: undefined })}
                />
              </label>
              <label>
                模型名稱
                <input
                  {...plainInput}
                  {...invalid("model")}
                  value={v.model}
                  placeholder="服務提供的模型名稱"
                  onChange={(e) => change({ model: e.target.value })}
                />
              </label>
            </>
          )}
          {!external && <small>請先啟動服務並下載模型。頁面影像只會送到這部電腦上的服務。</small>}
          <label>
            複查範圍
            <select value={v.scope} onChange={(e) => change({ scope: e.target.value as Visual["scope"] })}>
              <option value="smart">智慧選擇 · 優先複查疑點較多的頁面</option>
              <option value="all">整本書 · 依頁序複查到上限</option>
            </select>
          </label>
          <div className="row">
            <label>
              複查頁數上限
              <input
                type="number"
                min={1}
                max={5000}
                step={1}
                {...invalid("limit")}
                value={v.limit || ""}
                onChange={(e) => change({ limit: Number(e.target.value) })}
              />
            </label>
            <label>
              同時請求數
              <select value={v.workers} onChange={(e) => change({ workers: Number(e.target.value) })}>
                <option value={1}>1 · 依序執行</option>
                {[2, 3, 4].map((n) => <option key={n} value={n}>{n}</option>)}
              </select>
            </label>
          </div>
          <label className="switch">
            <span>
              自動裁切疑點區域
              <small>
                {v.scope === "all"
                  ? "整本書複查一律使用整頁影像"
                  : v.crop
                    ? "無法定位疑點時仍會使用整頁影像"
                    : "每次都使用整頁影像"}
              </small>
            </span>
            <input
              type="checkbox"
              disabled={v.scope === "all"}
              checked={v.crop && v.scope !== "all"}
              onChange={(e) => change({ crop: e.target.checked })}
            />
          </label>
          {cloud && (
            <label>
              API 金鑰
              <input
                type="password"
                {...plainInput}
                aria-invalid={issue?.field === "key"}
                aria-describedby={issue?.field === "key" ? "visual-problem visual-key" : "visual-key"}
                value={v.apiKey ?? ""}
                placeholder={v.provider !== "novita" ? "服務不需要時可留空" : savedKey ? "留空則使用 NOVITA_API_KEY" : "必填"}
                onChange={(e) => change({ apiKey: e.target.value })}
              />
              <small id="visual-key">不會存檔。更換服務、修改位址或關閉程式後需重新輸入。</small>
            </label>
          )}
          {external && (
            <label className="consent">
              <input
                type="checkbox"
                {...invalid("consent")}
                checked={v.consent}
                onChange={(e) => change({ consent: e.target.checked })}
              />
              <span>
                我同意將這本書的頁面影像傳送至 <bdi>{url?.host || "上方的服務"}</bdi>
                <small>
                  影像可能包含完整書頁內容，傳出後無法收回，並可能產生費用。同意只適用於下一次轉換，變更設定後需重新確認。
                </small>
              </span>
            </label>
          )}
        </>
      )}
    </div>
  )
}

function BookEvidence({ value }: { value: BookGlyph }) {
  const { verdict, scores, incomplete } = explainBook(value)
  return (
    <>
      <span>
        <strong className={value.decision}>{verdict}</strong>
      </span>
      <span>{scores}</span>
      {incomplete && <span className="warn">{incomplete}</span>}
    </>
  )
}

const rect = ([x, y, width, height]: Box) => ({ x, y, width, height })

/** The compared character, magnified from the page that is on display. */
function Place({ glyph, mark, preview }: { glyph: Glyph; mark?: Mark; preview: Preview }) {
  const panel = useRef<HTMLDivElement>(null)
  useEffect(() => {
    panel.current?.scrollIntoView({ block: "nearest" })
  }, [])
  const { method, legend, note } = explainPosition(glyph, mark)
  return (
    <div className="place" ref={panel}>
      {mark && preview.size && (
        <svg viewBox={surroundings(mark, preview.size).join(" ")} role="img" aria-label="選取字附近的放大影像">
          <image href={preview.src} width={preview.size[0]} height={preview.size[1]} />
          {(mark.moved || !mark.final) && <rect className="raw" {...rect(mark.raw)} />}
          {mark.final && <rect className="final" {...rect(mark.final)} />}
        </svg>
      )}
      {legend.length > 0 && (
        <div className="legend">
          {legend.map(({ kind, label }) => (
            <span key={kind}>
              <i className={kind} />
              {label}
            </span>
          ))}
        </div>
      )}
      {method && <div>{method}</div>}
      <div>{note}</div>
    </div>
  )
}

function Review({
  page,
  selected,
  select,
  mark,
  preview,
  busy,
  learned,
}: {
  page: number
  selected?: Difference
  /** Show the page of a place and mark it there. Without a place, remove the mark. */
  select: (item?: Difference) => void
  mark?: Mark
  preview: Preview
  busy: boolean
  /** Whether this conversion also compared shapes from the book itself. */
  learned: boolean
}) {
  const [items, setItems] = useState<Difference[]>()
  const [error, setError] = useState("")
  const [offset, setOffset] = useState(0)
  const [view, setView] = useState<"applied" | "review">("applied")
  const size = 30
  useEffect(() => {
    invoke<Difference[]>("differences")
      .then(setItems)
      .catch((e) => setError(explain(e)))
  }, [])
  if (error) return <p className="review warn">{error}</p>
  if (!items) return <p className="review">正在讀取校對報告…</p>
  const applied = items.filter(isApplied)
  const changed = applied.length > 0 && view === "applied"
  const shown = changed ? applied : items.filter((i) => !isApplied(i))
  // A mark on the page belongs to a place that the list still shows.
  const show = (next: typeof view, start = 0) => {
    setView(next)
    setOffset(start)
    select()
  }
  return (
    <div className="review">
      {applied.length > 0 && (
        <div className="tabs" role="group" aria-label="差異類別">
          <button aria-pressed={changed} onClick={() => show("applied")}>
            已自動修正 {applied.length}
          </button>
          <button
            aria-pressed={!changed}
            disabled={applied.length === items.length}
            onClick={() => show("review")}
          >
            待確認 {items.length - applied.length}
          </button>
        </div>
      )}
      <div className="stat">
        <span>{changed ? "只寫入校正版，原檔維持原樣。請按下差異對照原頁" : shown.some(i => i.visual) ? "多個來源一致的疑點優先，按下對照原頁" : shown.some(i => i.lm?.signal) ? "OCR 與模型一致的疑點優先，按下對照原頁" : "按下差異可對照原頁，正文維持原樣"}</span>
        <div className="tabs">
          <button
            aria-label="上一批差異"
            disabled={offset === 0}
            onClick={() => show(view, offset - size)}
          >
            <ChevronLeft size={14} />
          </button>
          <button
            aria-label="下一批差異"
            disabled={offset + size >= shown.length}
            onClick={() => show(view, offset + size)}
          >
            <ChevronRight size={14} />
          </button>
        </div>
      </div>
      {shown.some((i) => i.glyph) && (
        <small className="note">
          相似度只比較字形，不是正確率。
          {learned && "本書樣本取自其他頁高把握的辨識結果，也可能有誤。"}
        </small>
      )}
      <div className="snippets" key={view + offset}>
        {shown.slice(offset, offset + size).map((item, i) => (
          <div key={offset + i}>
            <button
              aria-current={page === item.page}
              aria-expanded={item.glyph && item === selected}
              disabled={busy}
              onClick={() => select(item === selected ? undefined : item)}
            >
              <small>
                {offset + i + 1} · 第 {item.page} 頁{"　"}
                {changed ? (
                  <strong>
                    已自動修正「{item.original || "∧"}」→「{item.candidate || "刪除"}」
                  </strong>
                ) : item.category === "footnote" ? (
                  <strong>註腳小字「{item.original}」· 放大讀為「{item.candidate}」{item.options?.fine && " · 精讀「" + item.options.fine + "」"}</strong>
                ) : item.category === "visual" ? (
                  <strong>僅視覺模型提出「{item.candidate || "刪除"}」</strong>
                ) : item.category === "model" ? (
                  <strong>
                    {item.visual?.verdict === "candidate" ? "模型推測" : "僅模型推測"}「{item.candidate}」
                  </strong>
                ) : (
                  <>候選「{item.candidate || "刪除"}」{item.lm?.top && <strong> · 模型「{item.lm.top}」</strong>}</>
                )}
                {item.lm?.signal === "supports_original" && " · 模型支持原文"}
              </small>
              <span>
                {item.before}
                {changed ? (
                  <>
                    <del>{item.original}</del>
                    <ins>{item.candidate}</ins>
                  </>
                ) : (
                  <mark>{item.original || "∧"}</mark>
                )}
                {item.after}
              </span>
              <small className="evidence">
                {sources(item).length > 0 && <>候選來源　{sources(item).join("、")}</>}
                {item.visual && <span>{explainEvidence(item.visual)}</span>}
                {item.glyph && (
                  <>
                    <span>
                      {changed ? "修正依據" : "未自動修正"}　{item.glyph.reason}
                    </span>
                    <span>{explainScores(item.glyph)}</span>
                    {item.glyph.book ? (
                      <BookEvidence value={item.glyph.book} />
                    ) : (
                      learned && <span>這處沒有比對本書字形</span>
                    )}
                  </>
                )}
              </small>
            </button>
            {item.glyph && item === selected && <Place glyph={item.glyph} mark={mark} preview={preview} />}
          </div>
        ))}
      </div>
    </div>
  )
}

function App() {
  const [setup, setSetup] = useState<Boot>()
  const [book, setBook] = useState<Book>()
  const [opt, setOpt] = useState<Options>(defaults)
  const [range, setRange] = useState(false)
  const [busy, setBusy] = useState<"loading" | "running" | "stopping" | null>(null)
  const [drag, setDrag] = useState(false)
  const [message, setMessage] = useState("")
  const [progress, setProgress] = useState<Progress>()
  const [result, setResult] = useState<Finished>()
  const [selection, setSelection] = useState<Selection>()
  const [seconds, setSeconds] = useState(0)
  const [pageText, setPageText] = useState("")
  const busyRef = useRef(false)
  const set = ({ visual, ...change }: Change) => {
    // Consent covers one conversion with exactly these settings, so any other change revokes it.
    setOpt((old) => settle({ ...old, ...change, visual: { ...old.visual, consent: false, ...visual } }))
    setMessage("")
    setResult(undefined)
  }

  async function load(path: string, page = 1, navigate = false) {
    if (busyRef.current) return
    busyRef.current = true
    setBusy("loading")
    setMessage("")
    try {
      const b = await invoke<Book>("preview", { path, page })
      setBook(b)
      setPageText(String(b.page))
      if (!navigate) {
        // Automatic corrections are chosen for one book at a time.
        set({ title: b.title, pages: "all", autoCorrect: false })
        setRange(false)
        setSeconds(0)
      }
      return b
    } catch (e) {
      setMessage(explain(e))
    } finally {
      busyRef.current = false
      setBusy(null)
    }
  }
  async function select(item?: Difference) {
    setSelection(undefined)
    if (!item || !book || !result) return
    const shown = item.page === book.page ? book : await load(book.path, item.page, true)
    if (shown) setSelection({ item, book: shown, result })
  }
  async function pick() {
    try {
      const path = await invoke<string | null>("pick_pdf")
      if (path) await load(path)
    } catch (e) {
      setMessage(explain(e))
    }
  }
  async function folder() {
    try {
      const selected = await invoke<string | null>("pick_folder")
      if (selected && setup) {
        setSetup({ ...setup, folder: selected })
        setResult(undefined)
      }
    } catch (e) {
      setMessage(explain(e))
    }
  }
  async function start(input: Book, options: Options) {
    if (busyRef.current) return
    busyRef.current = true
    setBusy("running")
    setMessage("")
    setProgress(undefined)
    setResult(undefined)
    setSeconds(0)
    const begin = performance.now()
    const tick = () => setSeconds(Math.floor((performance.now() - begin) / 1000))
    const timer = window.setInterval(tick, 1000)
    const channel = new Channel<Progress>()
    channel.onmessage = (p) => setProgress(p)
    try {
      // Startup costs outweigh parallelism on short documents and single-page samples.
      const short = input.pages < 8 || /^\d+$/.test(options.pages.trim())
      const settings: Options = {
        ...settle(options),
        workers: options.workers === 0 && short ? 1 : options.workers,
        visual: request(options.visual, options.proof),
      }
      const output = await invoke<Result>("convert", { path: input.path, options: settings, progress: channel })
      setResult({ ...output, source: input })
      return output
    } catch (e) {
      setMessage(explain(e))
    } finally {
      clearInterval(timer)
      tick()
      setOpt((old) => ({ ...old, visual: { ...old.visual, consent: false } }))
      busyRef.current = false
      setBusy(null)
    }
  }
  async function stop() {
    setBusy("stopping")
    try {
      await invoke("cancel")
    } catch (e) {
      setMessage(explain(e))
    } finally {
      if (busyRef.current) setBusy("running")
    }
  }

  useEffect(() => {
    let disposed = false,
      unlisten: (() => void) | undefined
    invoke<Boot>("boot")
      .then(async (data) => {
        if (disposed) return
        setSetup(data)
        setOpt((old) => ({ ...old, engine: data.mac ? "apple-vision" : "tesseract" }))
        if (data.sample) {
          const sample = await load(data.sample)
          const testOptions = { ...defaults, title: "Local reading", language: "en", proof: true, workers: 2 }
          setOpt(testOptions)
          const out = sample && (await start(sample, testOptions))
          const ok = Boolean(
            sample?.image &&
            out?.pages === 2 &&
            out.structural &&
            out.review !== null &&
            !out.warning &&
            (await invoke<Difference[]>("differences")).length === out.review,
          )
          await invoke("test_done", { ok })
        }
      })
      .catch((e) => {
        setMessage(explain(e))
        void invoke("test_done", { ok: false })
      })
    getCurrentWebview()
      .onDragDropEvent(({ payload }) => {
        if (disposed || busyRef.current) return
        setDrag(payload.type === "enter" || payload.type === "over")
        if (payload.type === "drop") {
          if (payload.paths.length !== 1 || !/\.pdf$/i.test(payload.paths[0]))
            setMessage("一次請選擇一個 PDF 檔。")
          else void load(payload.paths[0])
        }
      })
      .then((fn) => {
        if (disposed) fn()
        else unlisten = fn
      })
      .catch(() => setDrag(false))
    return () => {
      disposed = true
      unlisten?.()
    }
  }, [])

  const running = busy === "running" || busy === "stopping"
  const percent = progress?.total ? Math.round((progress.current * 100) / progress.total) : 0
  const status = !progress
    ? "正在準備轉換"
    : progress.stage === "validate"
      ? labels.validate
      : (labels[progress.stage] ?? progress.stage) +
        (["primary","parallel"].includes(progress.stage) ? "　"+percent+"%" : "　"+progress.current+" / "+progress.total)
  const visual = request(opt.visual, opt.proof)
  const target = destination(visual)
  const issue = problem(visual, setup?.novitaKey)
  const summary = result?.visual && summarize(result.visual, target.external)
  const correction = result?.correction
  const preview: Preview = {
    src: "data:image/png;base64," + (book?.image ?? ""),
    size: book && pngSize(book.image),
  }
  // Every loaded page and every conversion is a new object, so an old mark cannot reappear on them.
  const selected =
    selection && selection.book === book && selection.result === result ? selection.item : undefined
  const unchanged = !!book && book.path === result?.source.path && book.bytes === result.source.bytes
  const mark =
    selected?.glyph && preview.size && unchanged ? locate(selected.glyph, preview.size) : undefined
  const resetPage = () => setPageText(String(book?.page ?? ""))
  const changePage = () => {
    const n = Number(pageText)
    if (book && Number.isInteger(n) && n >= 1 && n <= book.pages && n !== book.page)
      void load(book.path, n, true)
    resetPage()
  }
  return (
    <div className="app">
      <header>
        <img src={icon} />
        <h1>
          OCR2EPUB <em>Next</em>
        </h1>
        <span className="version">0.5 α2</span>
        {target.external ? (
          <span className="private external">
            <Cloud size={17} />
            <span>視覺複查會傳送頁面影像至 {target.url?.host || "指定服務"}</span>
          </span>
        ) : (
          <span className="private">
            <ShieldCheck size={17} />
            僅在本機處理
          </span>
        )}
      </header>
      <main>
        <section className="pane viewer">
          <div className="bar">
            <FileText size={17} />
            <b title={book?.path}>{book ? nameOf(book.path) : "原始文件"}</b>
            {book && (
              <button className="subtle" disabled={!!busy} onClick={pick}>
                更換 PDF
              </button>
            )}
          </div>
          <div className={"paper" + (drag ? " dragging" : "")}>
            {busy === "loading" ? (
              <div className="empty">
                <LoaderCircle className="spin" />
                正在讀取文件…
              </div>
            ) : book && !drag ? (
              <>
                <img className="page" alt={"第 " + book.page + " 頁"} src={preview.src} />
                {mark && preview.size && (
                  // The same natural size and limits as the image, so both always cover the same area.
                  <svg
                    key={[book.page, ...frame(mark, preview.size)].join()}
                    className="mark"
                    width={preview.size[0]}
                    height={preview.size[1]}
                    viewBox={"0 0 " + preview.size.join(" ")}
                    aria-hidden="true"
                  >
                    <rect className={mark.final ? "final" : "raw"} {...rect(frame(mark, preview.size))} />
                  </svg>
                )}
              </>
            ) : (
              <div className="empty">
                <div className="art" aria-hidden="true">
                  <div className="sheet">
                    <i />
                    <i />
                    <i />
                    <i />
                    <i />
                  </div>
                  <div className="scan">
                    <ScanLine size={26} />
                  </div>
                </div>
                <h2>{drag ? "放開來載入文件" : "將 PDF 拖曳到這裡"}</h2>
                <p>支援掃描書籍與含文字的 PDF</p>
                <button className="choose" onClick={pick} disabled={!setup || !!busy}>
                  <Upload size={16} />
                  選擇 PDF
                </button>
              </div>
            )}
          </div>
          <div className="pages">
            {book ? (
              <>
                <small>{(book.bytes / 1048576).toFixed(1)} MB</small>
                <button
                  aria-label="上一頁"
                  disabled={!!busy || book.page <= 1}
                  onClick={() => load(book.path, book.page - 1, true)}
                >
                  <ChevronLeft size={16} />
                </button>
                <input
                  aria-label="預覽頁碼"
                  disabled={!!busy}
                  value={pageText}
                  onChange={(e) => setPageText(e.target.value)}
                  onBlur={changePage}
                  onKeyDown={(e) => {
                    if (e.key === "Enter") e.currentTarget.blur()
                  }}
                />{" "}
                / {book.pages}
                <button
                  aria-label="下一頁"
                  disabled={!!busy || book.page >= book.pages}
                  onClick={() => load(book.path, book.page + 1, true)}
                >
                  <ChevronRight size={16} />
                </button>
              </>
            ) : (
              <span>選擇文件後即可翻頁預覽</span>
            )}
          </div>
        </section>
        <section className="pane controls">
          <div className="bar">
            <b>{result?.review ? "校對差異" : "轉換設定"}</b>
            <span className="format">EPUB 3</span>
          </div>
          {result?.review && book ? (
            <Review
              page={book.page}
              busy={!!busy}
              learned={!!correction?.book}
              selected={selected}
              select={(item) => void select(item)}
              mark={mark}
              preview={preview}
            />
          ) : (
            <fieldset disabled={!!busy || !setup}>
              <label>
                書名
                <input
                  value={opt.title}
                  placeholder="預設使用原始書名"
                  onChange={(e) => set({ title: e.target.value })}
                />
              </label>
              <div className="row">
                <label>
                  主要語言
                  <select value={opt.language} onChange={(e) => set({ language: e.target.value })}>
                    <option value="zh-Hant">繁體中文</option>
                    <option value="zh-Hans">簡體中文</option>
                    <option value="en">英文</option>
                  </select>
                </label>
                <label>
                  辨識引擎
                  <select value={opt.engine} onChange={(e) => set({ engine: e.target.value })}>
                    {setup?.mac && <option value="apple-vision">Apple Vision</option>}
                    <option value="tesseract">Tesseract</option>
                  </select>
                </label>
              </div>
              <div className="group">
                頁面範圍
                <div className="tabs">
                  <button
                    aria-pressed={!range}
                    onClick={() => {
                      setRange(false)
                      set({ pages: "all" })
                    }}
                  >
                    整本書
                  </button>
                  <button
                    aria-pressed={range}
                    onClick={() => {
                      if (range) return
                      setRange(true)
                      set({ pages: book && book.pages >= 5 ? "1-5" : "1", proof: false })
                    }}
                  >
                    指定頁碼
                  </button>
                </div>
                {range && (
                  <input
                    aria-label="指定頁碼"
                    placeholder="例如 1-5, 8, 12"
                    value={opt.pages}
                    onChange={(e) => set({ pages: e.target.value })}
                  />
                )}
              </div>
              <label className="switch">
                <span>
                  強制重新辨識<small>忽略 PDF 原有文字層</small>
                </span>
                <input
                  type="checkbox"
                  checked={opt.force}
                  onChange={(e) => set({ force: e.target.checked })}
                />
              </label>
              {!opt.force && opt.language !== "en" && (
                <label className="switch">
                  <span>智慧選擇文字層<small>逐頁比對 OCR，關閉時優先保留原文</small></span>
                  <input type="checkbox" checked={opt.smartLayer} onChange={(e) => set({ smartLayer: e.target.checked })} />
                </label>
              )}
              <label className="switch">
                <span>目錄自動對版<small>{range ? "僅為選取頁面建立 EPUB 目錄" : "同步 EPUB 章節與 PDF 書籤副本"}</small></span>
                <input type="checkbox" checked={opt.autoToc} onChange={(e) => set({ autoToc: e.target.checked })} />
              </label>
              <label className="switch">
                <span>
                  多輪校對報告
                  <small>
                    {range
                      ? "僅支援整本書"
                      : opt.language === "en"
                        ? "比對多輪 OCR 結果，耗時較長"
                        : "加入本機中文 BERT，耗時較長"}
                  </small>
                </span>
                <input
                  type="checkbox"
                  disabled={range}
                  checked={opt.proof}
                  onChange={(e) => set({ proof: e.target.checked })}
                />
              </label>
              <label className="switch">
                <span>
                  自動修正高把握錯字（選用）
                  <small>
                    {correctable(opt) ? "依原頁字形判斷，另存校正版，原檔不變" : "僅支援中文，需先開啟多輪校對報告"}
                  </small>
                </span>
                <input
                  type="checkbox"
                  disabled={!correctable(opt)}
                  checked={opt.autoCorrect}
                  onChange={(e) => set({ autoCorrect: e.target.checked })}
                />
              </label>
              {opt.autoCorrect && (
                <>
                  <label className="switch nested">
                    <span>
                      參考本書字形
                      <small>
                        {opt.bookGlyphs
                          ? "學習本書其他頁高把握的字形，與系統字型一併比對，耗時較長"
                          : "只與系統字型比對"}
                      </small>
                    </span>
                    <input
                      type="checkbox"
                      checked={opt.bookGlyphs}
                      onChange={(e) => set({ bookGlyphs: e.target.checked })}
                    />
                  </label>
                  <small className="warn">
                    仍可能改錯，請逐處對照原頁。校正版 corrected.epub 與紀錄 corrections.json 會放在原檔旁。更換 PDF 後需重新勾選。
                  </small>
                </>
              )}
              <label>
                校對模型與加速
                <select value={opt.acceleration} onChange={(e) => {
                  const acceleration = e.target.value as Options["acceleration"]
                  set({ acceleration, batch: acceleration === "hardware" || acceleration === "ane" ? 1 : opt.batch })
                }}>
                  <option value="auto">{setup?.mac ? "自動 · SIMD 影像與 Accelerate 校對" : "自動 · SIMD 影像處理"}</option>
                  <option value="hybrid">中文混合 · 6 層初篩 + 12 層複查（實驗）</option>
                  <option value="tiny6">中文 RoBERTa · 6 層（實驗）</option>
                  <option value="tiny4">中文 RoBERTa · 4 層（實驗）</option>
                  <option value="hardware">{setup?.mac ? "Core ML · CPU / GPU" : "DirectML"}（實驗）</option>
                  {setup?.mac && <option value="ane">Core ML · CPU / ANE（實驗）</option>}
                  <option value="cpu">相容模式 · 標準 CPU 校對</option>
                </select>
              </label>
              {(opt.proof || (opt.engine === "tesseract" && opt.force)) && (
                <div className="row">
                  <label>
                    並行程序上限
                    <select value={opt.workers} onChange={(e) => set({ workers: Number(e.target.value) })}>
                      <option value={0}>自動（{setup?.capacity ?? 1}）</option>
                      <option value={1}>1 · 依序執行</option>
                      {[2, 3, 4].map((n) => <option key={n} value={n}>{n}</option>)}
                    </select>
                  </label>
                  {opt.proof && opt.language !== "en" && (
                    <label>
                      BERT 批次大小
                      <select disabled={opt.acceleration === "hardware" || opt.acceleration === "ane"} value={opt.batch} onChange={(e) => set({ batch: Number(e.target.value) })}>
                        <option value={1}>1 · 標準</option>
                        {[2, 3, 4].map((n) => <option key={n} value={n}>{n} · 實驗</option>)}
                      </select>
                    </label>
                  )}
                </div>
              )}
              {(opt.acceleration === "tiny4" || opt.acceleration === "tiny6") && (
                <small className="warn">小模型僅用於中文多輪校對，可能漏掉錯字或誤報人名。只提示候選，不修改正文。</small>
              )}
              {opt.acceleration === "hybrid" && (
                <small className="warn">
                  僅用於中文多輪校對。6 層模型先看全文，12 層模型再複查不確定與 OCR 判讀不一致的位置，並抽查其他位置。仍可能漏掉錯字。只提示候選，不修改正文。
                </small>
              )}
              {(opt.acceleration === "hardware" || opt.acceleration === "ane") && (
                <small className="warn">
                  僅用於中文多輪校對。速度可能較慢，預測結果可能改變。{setup?.mac ? "Core ML 自動分配運算裝置。" : "需要支援 DirectML 的顯示卡和驅動程式。"}若無法執行，請改選自動。
                </small>
              )}
              {opt.proof && opt.language !== "en" && opt.batch > 1 && (
                <small className="warn">批次模式可能改變模型分數與校對提示。要與舊版比較，請選相容模式和批次 1。</small>
              )}
              {opt.proof && (
                <VisualSettings
                  value={opt.visual}
                  savedKey={!!setup?.novitaKey}
                  issue={issue}
                  change={(visual) => set({ visual })}
                />
              )}
              <div className="group">
                輸出資料夾
                <button className="path" title={setup?.folder} onClick={folder}>
                  <FolderOpen size={17} />
                  <span>
                    <bdi dir="ltr">{setup?.folder}</bdi>
                  </span>
                  <ChevronRight size={16} />
                </button>
              </div>
            </fieldset>
          )}
          <div className="actions">
            <div aria-live="polite">
              {message && (
                <p className="warn">
                  <CircleAlert size={16} />
                  {message}
                </p>
              )}
              {running && (
                <>
                  <div className="stat">
                    <b>{status}</b>
                    <span>{seconds} 秒</span>
                  </div>
                  <progress max="100" value={progress ? percent : undefined} />
                </>
              )}
              {result && (
                <>
                  <div className="stat">
                    <b>
                      <Check size={16} />
                      已輸出 {result.pages} 頁
                    </b>
                    <span>{seconds} 秒</span>
                  </div>
                  {!!result.layerSwitches && <p>{result.layerSwitches} 頁已換用 OCR</p>}
                  {result.navigation && <p>{result.navigation.count ? `目錄 ${result.navigation.count} 項` : "未找到可靠章節，保留頁碼導航"}{result.navigation.pdf && " · 同資料夾內已建立 indexed.pdf"}{result.navigation.warning && " · " + result.navigation.warning}</p>}
                  <p title={result.file}>
                    {correction?.file && "原檔 "}
                    {nameOf(result.file)}
                    {result.review !== null && " · " + remaining(result.review, correction) + " 處待比對"}
                  </p>
                  {correction && (correction.file || !correction.error) && (
                    <div className="stat copy">
                      <span title={correction.file ?? undefined}>{summarizeCorrection(correction)}</span>
                      {correction.file && (
                        <button
                          className="subtle"
                          onClick={() => invoke("open_corrected").catch((e) => setMessage(explain(e)))}
                        >
                          <BookOpen size={14} />
                          開啟校正版
                        </button>
                      )}
                    </div>
                  )}
                  {correction?.book && !correction.error && <p>{summarizeBook(correction)}</p>}
                  {correction?.error && (
                    <p className="warn">自動修正未完成，原檔不受影響。{correction.error}</p>
                  )}
                  {(result.warning || !result.structural || !result.textOk) && (
                    <p className="warn">
                      {result.warning ||
                        (!result.structural
                          ? "結構檢查未通過，請查看驗收報告"
                          : "有頁面或符號需要核對，請查看驗收報告")}
                    </p>
                  )}
                  {summary && (
                    <p>
                      <span>
                        {summary.work}
                        <br />
                        {summary.usage}
                      </span>
                    </p>
                  )}
                  {result.visual && (result.visual.error || result.visual.failed > 0) && (
                    <p className="warn">
                      視覺複查未全部完成，其他校對結果仍可使用。{result.visual.error}
                    </p>
                  )}
                </>
              )}
              {issue && !busy && !result && (
                <p className="warn" id="visual-problem">
                  <CircleAlert size={16} />
                  {issue.text}
                </p>
              )}
              {!book && !message && !target.external && (
                <p>
                  <HardDrive size={14} />
                  轉換與快取都留在這部電腦
                </p>
              )}
            </div>
            {running ? (
              <button className="primary stop" disabled={busy === "stopping"} onClick={stop}>
                <Square size={15} />
                停止處理
              </button>
            ) : result ? (
              <div className="row">
                <button
                  onClick={() => {
                    setResult(undefined)
                    setMessage("")
                  }}
                >
                  返回設定
                </button>
                <button
                  className="primary"
                  onClick={() => invoke("reveal").catch((e) => setMessage(explain(e)))}
                >
                  <FolderOpen size={16} />
                  開啟資料夾
                </button>
              </div>
            ) : (
              <button
                className="primary"
                disabled={!book || !!busy || !opt.pages.trim() || !!issue}
                onClick={() => book && start(book, opt)}
              >
                開始轉換
                <ArrowRight size={17} />
              </button>
            )}
          </div>
        </section>
      </main>
    </div>
  )
}
createRoot(document.getElementById("root")!).render(<App />)
