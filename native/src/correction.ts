// Rules for the optional glyph-based corrections. The desktop process applies the same rules again.
import type { Position } from "./position"

export type Correction = {
  checked: number
  applied: number
  /** The separate corrected copy. The converted book itself never changes. */
  file: string | null
  error?: string | null
  /** Present when the engine also learned shapes from the book itself. */
  book?: BookSummary | null
}
export type BookSummary = {
  /** Stored shapes and the number of distinct characters among them. */
  samples: number
  characters: number
  /** Places with enough samples for a score. The others stay without evidence from the book. */
  compared: number
  /** Edits in the copy that the shapes of the book support. */
  applied: number
  /** Edits that the system font alone would have made. */
  vetoed: number
}
export type Glyph = Position & {
  status: "applied" | "review"
  reason: string
  /** Similarity to the system font from 0 to 1, not a probability of being correct. */
  originalScore: number | null
  candidateScore: number | null
  book?: BookGlyph | null
}
/** Comparison with the same characters on other pages of this book. */
export type BookGlyph = {
  originalSamples: number
  candidateSamples: number
  originalScore: number | null
  candidateScore: number | null
  decision: "support" | "veto" | "inconclusive"
}
type Place = { glyph?: Glyph }

/** Only a proof of a Chinese book compares printed shapes. */
export const correctable = (options: { proof: boolean; language: string }) =>
  options.proof && options.language.startsWith("zh-")

type Choice = { proof: boolean; language: string; autoCorrect: boolean; bookGlyphs: boolean }

/**
 * Turn the choice off as soon as it does not apply, so that it never comes back unasked.
 * Shapes from the book are part of that choice, so each new choice starts with them on.
 */
export const settle = <T extends Choice>(options: T): T => {
  const autoCorrect = options.autoCorrect && correctable(options)
  return { ...options, autoCorrect, bookGlyphs: !autoCorrect || options.bookGlyphs }
}

export const isApplied = ({ glyph }: Place) => glyph?.status === "applied"

/** Places that still need a decision. The report also lists those changed in the copy. */
export const remaining = (review: number, correction?: Correction | null) =>
  Math.max(0, review - (correction?.file ? correction.applied : 0))

const count = (n: number) => n.toLocaleString("en-US")
const percent = (score: number) => (score * 100).toFixed(1) + "%"

export function explainScores({ originalScore, candidateScore }: Glyph) {
  const scores = [
    ["原字", originalScore],
    ["候選字", candidateScore],
  ] as const
  const known = scores.flatMap(([name, score]) => (score == null ? [] : `${name} ${percent(score)}`))
  return known.length ? "系統字型相似度　" + known.join("、") : ""
}

const decisions: Record<BookGlyph["decision"], string> = {
  support: "本書字形支持候選字",
  veto: "本書字形不支持這項修正",
  inconclusive: "本書字形無法判定",
}

/** Keep sample counts next to the scores, because a few samples are weak evidence. */
export function explainBook(book: BookGlyph) {
  const sides = [
    { name: "原字", samples: book.originalSamples, score: book.originalScore },
    { name: "候選字", samples: book.candidateSamples, score: book.candidateScore },
  ]
  const missing = sides.filter(({ samples, score }) => !samples || score == null)
  const scores = sides.map(({ name, samples, score }) =>
    !samples
      ? `${name}沒有樣本`
      : score == null
        ? `${name}未評分（${count(samples)} 個樣本）`
        : `${name} ${percent(score)}（${count(samples)} 個樣本）`,
  )
  return {
    verdict: decisions[book.decision],
    scores: "本書字形相似度　" + scores.join("、"),
    incomplete: missing.length
      ? `本書樣本不完整，缺少${missing.map(({ name }) => name).join("與")}的比對結果`
      : "",
  }
}

export function summarizeBook({ checked, file, book }: Correction) {
  if (!book) return ""
  if (!book.samples) return "沒有收集到可用的本書字形樣本"
  const learned = `本書字形樣本 ${count(book.samples)} 個，涵蓋 ${count(book.characters)} 個不同的字`
  if (!book.compared) return learned + "。樣本不足，沒有疑點能完成比對"
  const applied = file ? book.applied : 0
  const compared = `${count(checked)} 處疑點中，${count(book.compared)} 處有足夠樣本可比對`
  return `${learned}。${compared}，支持 ${count(applied)} 處修正，阻止 ${count(book.vetoed)} 處`
}

export function summarizeCorrection({ checked, applied, file }: Correction) {
  if (file) return `校正版已另存 · 自動修正 ${count(applied)} 處，比對 ${count(checked)} 處`
  return checked
    ? `比對 ${count(checked)} 處字形，沒有達到自動修正標準的錯字`
    : "沒有適合比對字形的疑點，未產生校正版"
}
