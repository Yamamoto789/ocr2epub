// Rules for the optional glyph-based corrections. The desktop process applies the same rules again.
export type Correction = {
  checked: number
  applied: number
  /** The separate corrected copy. The converted book itself never changes. */
  file: string | null
  error?: string | null
}
export type Glyph = {
  status: "applied" | "review"
  reason: string
  /** Similarity from 0 to 1, not a probability of being correct. */
  originalScore: number | null
  candidateScore: number | null
}
type Place = { glyph?: Glyph }

/** Only a proof of a Chinese book compares printed shapes. */
export const correctable = (options: { proof: boolean; language: string }) =>
  options.proof && options.language.startsWith("zh-")

/** Turn the choice off as soon as it does not apply, so that it never comes back unasked. */
export const settle = <T extends { proof: boolean; language: string; autoCorrect: boolean }>(options: T): T => ({
  ...options,
  autoCorrect: options.autoCorrect && correctable(options),
})

export const isApplied = ({ glyph }: Place) => glyph?.status === "applied"

/** Places that still need a decision. The report also lists those changed in the copy. */
export const remaining = (review: number, correction?: Correction | null) =>
  Math.max(0, review - (correction?.file ? correction.applied : 0))

export function explainScores({ originalScore, candidateScore }: Glyph) {
  const scores = [
    ["原字", originalScore],
    ["候選字", candidateScore],
  ] as const
  const known = scores.flatMap(([name, score]) => (score == null ? [] : `${name} ${(score * 100).toFixed(1)}%`))
  return known.length ? "字形相似度　" + known.join("、") : ""
}

export function summarizeCorrection({ checked, applied, file }: Correction) {
  const count = (n: number) => n.toLocaleString("en-US")
  if (file) return `校正版已另存 · 自動修正 ${count(applied)} 處，比對 ${count(checked)} 處`
  return checked
    ? `比對 ${count(checked)} 處字形，沒有達到自動修正標準的錯字`
    : "沒有適合比對字形的疑點，未產生校正版"
}
