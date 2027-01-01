import { useEffect, useRef, useState } from "react"
import { createRoot } from "react-dom/client"
import { Channel, invoke } from "@tauri-apps/api/core"
import { getCurrentWebview } from "@tauri-apps/api/webview"
import {
  ArrowRight,
  Check,
  ChevronLeft,
  ChevronRight,
  CircleAlert,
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

type Boot = { folder: string; mac: boolean; sample: string | null; capacity: number }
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
  force: boolean
}
type Progress = { stage: string; current: number; total: number; page?: number }
type Result = {
  file: string
  folder: string
  pages: number
  textOk: boolean
  structural: boolean
  review: number | null
  warning: string | null
  imagePages: number[]
}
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
}
const defaults = {
  language: "zh-Hant",
  engine: "tesseract",
  title: "",
  pages: "all",
  proof: false,
  workers: 0,
  acceleration: "auto" as const,
  batch: 1,
  force: true,
}
const nameOf = (path: string) => path.split(/[\\/]/).pop()
const explain = (error: unknown) =>
  String(error) === "CANCELLED" ? "已停止處理。下次轉換可重用已辨識的頁面。" : String(error)

type Difference = { category: string; page: number; before: string; original: string; after: string; candidate: string; lm?: {top?: string; signal?: string} | null }

function Review({
  page,
  navigate,
  busy,
}: {
  page: number
  navigate: (n: number) => void
  busy: boolean
}) {
  const [items, setItems] = useState<Difference[]>()
  const [error, setError] = useState("")
  const [offset, setOffset] = useState(0)
  const size = 30
  useEffect(() => {
    invoke<Difference[]>("differences")
      .then(setItems)
      .catch((e) => setError(explain(e)))
  }, [])
  if (error) return <p className="review warn">{error}</p>
  if (!items) return <p className="review">正在讀取校對報告…</p>
  return (
    <div className="review">
      <div className="stat">
        <span>{items.some(i => i.lm?.signal) ? "OCR 與模型一致的疑點優先，按下對照原頁" : "按下差異可對照原頁，正文維持原樣"}</span>
        <div className="tabs">
          <button
            aria-label="上一批差異"
            disabled={offset === 0}
            onClick={() => setOffset(offset - size)}
          >
            <ChevronLeft size={14} />
          </button>
          <button
            aria-label="下一批差異"
            disabled={offset + size >= items.length}
            onClick={() => setOffset(offset + size)}
          >
            <ChevronRight size={14} />
          </button>
        </div>
      </div>
      <div className="snippets" key={offset}>
        {items.slice(offset, offset + size).map((item, i) => (
          <button
            key={offset + i}
            aria-current={page === item.page}
            disabled={busy}
            onClick={() => navigate(item.page)}
          >
            <small>
              {offset + i + 1} · 第 {item.page} 頁{"　"}
              {item.category === "model" ? (
                <strong>僅模型推測「{item.candidate}」</strong>
              ) : (
                <>候選「{item.candidate || "刪除"}」{item.lm?.top && <strong> · 模型「{item.lm.top}」</strong>}</>
              )}
              {item.lm?.signal === "supports_original" && " · 模型支持原文"}
            </small>
            <span>
              {item.before}
              <mark>{item.original || "∧"}</mark>
              {item.after}
            </span>
          </button>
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
  const [result, setResult] = useState<Result>()
  const [seconds, setSeconds] = useState(0)
  const [pageText, setPageText] = useState("")
  const busyRef = useRef(false)
  const set = (change: Partial<Options>) => {
    setOpt((old) => ({ ...old, ...change }))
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
        set({ title: b.title, pages: "all" })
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
      const settings = options.workers === 0 && short ? { ...options, workers: 1 } : options
      const output = await invoke<Result>("convert", { path: input.path, options: settings, progress: channel })
      setResult(output)
      return output
    } catch (e) {
      setMessage(explain(e))
    } finally {
      clearInterval(timer)
      tick()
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
  const percent = progress ? Math.round((progress.current * 100) / progress.total) : 0
  const status = !progress
    ? "正在準備轉換"
    : progress.stage === "validate"
      ? labels.validate
      : (labels[progress.stage] ?? progress.stage) +
        (["primary","parallel"].includes(progress.stage) ? "　"+percent+"%" : "　"+progress.current+" / "+progress.total)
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
        <span className="private">
          <ShieldCheck size={17} />
          僅在本機處理
        </span>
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
              <img
                className="page"
                alt={"第 " + book.page + " 頁"}
                src={"data:image/png;base64," + book.image}
              />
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
              navigate={(n) => {
                if (n !== book.page) void load(book.path, n, true)
              }}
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
                  重新辨識文字<small>關閉時優先保留可用的 PDF 文字</small>
                </span>
                <input
                  type="checkbox"
                  checked={opt.force}
                  onChange={(e) => set({ force: e.target.checked })}
                />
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
                  <p title={result.file}>
                    {nameOf(result.file)}
                    {result.review !== null && " · " + result.review + " 處待比對"}
                  </p>
                  {(result.warning || !result.structural || !result.textOk) && (
                    <p className="warn">
                      {result.warning ||
                        (!result.structural
                          ? "結構檢查未通過，請查看驗收報告"
                          : "有頁面或符號需要核對，請查看驗收報告")}
                    </p>
                  )}
                </>
              )}
              {!book && !message && (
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
                disabled={!book || !!busy || !opt.pages.trim()}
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
