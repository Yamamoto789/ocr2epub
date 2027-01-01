// Where a compared character sits on the page, and how to draw that place over the preview image.

/** Pixels from the top left corner: x, y, width, height. */
export type Box = [number, number, number, number]
/** Width and height in pixels. */
export type Size = [number, number]
export type Segment = {
  method: "refined" | "fallback" | "uncertain"
  /** The whole page at 400 DPI, in the same pixels as both rectangles. */
  pageSize: Size
  /** Rectangle reported by OCR. */
  rawBox: Box
  reason: string
}
export type Position = {
  /** Final rectangle around the character, if the engine settled on one. */
  box400dpi?: Box | null
  /** Older reports have none. Without a page size nothing can be placed. */
  segment?: Segment | null
}
/** The same rectangles in pixels of the preview image. */
export type Mark = { raw: Box; final?: Box; moved: boolean }

/** Read the size from the PNG header, so that a mark always belongs to the image it is drawn on. */
export function pngSize(base64: string): Size | undefined {
  let header = ""
  try {
    header = atob(base64.slice(0, 32))
  } catch {
    // Not an image. It gets no mark.
  }
  if (header.length < 24 || !header.startsWith("\x89PNG\r\n\x1a\n")) return
  const read = (at: number) => [0, 1, 2, 3].reduce((n, i) => n * 256 + header.charCodeAt(at + i), 0)
  const size: Size = [read(16), read(20)]
  return size.every((n) => n > 0) ? size : undefined
}

const inside = ([x, y, w, h]: Box, [width, height]: Size) =>
  x >= 0 && y >= 0 && w > 0 && h > 0 && x + w <= width && y + h <= height

/** Both images show the whole page, so their proportions only differ by rounding up to full pixels. */
function samePage([width, height]: Size, image: Size) {
  const scale = Math.max(...image) / Math.max(width, height)
  const close = (a: number, b: number) => Math.abs(a * scale - b) <= scale + 2
  return close(width, image[0]) && close(height, image[1])
}

/** Find the place on a preview image. Numbers that do not fit give no mark instead of a wrong one. */
export function locate({ box400dpi, segment }: Position, image: Size): Mark | undefined {
  if (!segment) return
  const { pageSize, rawBox } = segment
  if (!inside(rawBox, pageSize) || !samePage(pageSize, image)) return
  const [sx, sy] = [image[0] / pageSize[0], image[1] / pageSize[1]]
  const scale = ([x, y, w, h]: Box): Box => [x * sx, y * sy, w * sx, h * sy]
  const raw = scale(rawBox)
  if (!box400dpi || !inside(box400dpi, pageSize)) return { raw, moved: false }
  return { raw, final: scale(box400dpi), moved: box400dpi.some((n, i) => n !== rawBox[i]) }
}

/** Frame for the whole page. The margin keeps it visible and off the ink of a small character. */
export function frame({ raw, final }: Mark, image: Size): Box {
  const [x, y, w, h] = final ?? raw
  const margin = Math.max(...image) / 180
  return [x - margin, y - margin, w + margin * 2, h + margin * 2]
}

/** Part of the image to magnify: both rectangles and some of the text around them. */
export function surroundings({ raw, final }: Mark, [width, height]: Size): Box {
  const boxes = final ? [raw, final] : [raw]
  const left = Math.min(...boxes.map(([x]) => x))
  const top = Math.min(...boxes.map(([, y]) => y))
  const right = Math.max(...boxes.map(([x, , w]) => x + w))
  const bottom = Math.max(...boxes.map(([, y, , h]) => y + h))
  const h = Math.min(height, Math.max((bottom - top) * 2.4, (right - left) * 0.4))
  const w = Math.min(width, Math.max(h * 3, (right - left) * 1.2))
  const start = (center: number, length: number, limit: number) =>
    Math.min(Math.max(center - length / 2, 0), limit - length)
  return [start((left + right) / 2, w, width), start((top + bottom) / 2, h, height), w, h]
}

const methods: Record<Segment["method"], string> = {
  refined: "重新定位字框",
  fallback: "沿用原有定位",
  uncertain: "字框範圍不確定",
}

/** Say what was compared and where. A rectangle is never evidence that the result is right. */
export function explainPosition({ segment }: Position, mark?: Mark) {
  const legend: { kind: "final" | "raw"; label: string }[] = []
  if (mark?.final)
    legend.push({ kind: "final", label: mark.moved ? "比對用字框" : "比對用字框，與 OCR 原始字框相同" })
  if (mark && (mark.moved || !mark.final)) legend.push({ kind: "raw", label: "OCR 原始字框" })
  return {
    method: segment ? [methods[segment.method], segment.reason].filter(Boolean).join("　") : "",
    legend,
    note: !segment
      ? "這處沒有字框位置資料，請對照整頁。"
      : !mark
        ? "字框資料無效或與目前的預覽不符，沒有標示位置。請對照整頁。"
        : (mark.final ? "標示只代表比對的位置，不代表定位或判斷正確。" : "沒有可用的比對字框，只標出 OCR 原始字框供參考。") +
          "放大影像取自預覽，細部筆畫請對照原始 PDF。",
  }
}
