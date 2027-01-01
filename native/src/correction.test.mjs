// Run with `node --test src/correction.test.mjs`. Node 22.18 or later reads the TypeScript directly.
import assert from "node:assert/strict"
import test from "node:test"
import {
  correctable,
  explainBook,
  explainScores,
  isApplied,
  remaining,
  settle,
  summarizeBook,
  summarizeCorrection,
} from "./correction.ts"

const glyph = { status: "applied", reason: "", originalScore: 0.4125, candidateScore: 0.9 }

test("corrections need a Chinese proof", () => {
  for (const language of ["zh-Hant", "zh-Hans"]) {
    assert(correctable({ language, proof: true }))
    assert(!correctable({ language, proof: false }))
  }
  assert(!correctable({ language: "en", proof: true }))
})

test("a choice that stops applying does not come back", () => {
  const chosen = { language: "zh-Hant", proof: true, autoCorrect: true, bookGlyphs: true, title: "書" }
  assert.deepEqual(settle(chosen), chosen)
  for (const change of [{ proof: false }, { language: "en" }]) {
    const off = settle({ ...chosen, ...change })
    assert.equal(off.autoCorrect, false)
    assert.equal(settle({ ...off, proof: true, language: "zh-Hant" }).autoCorrect, false)
  }
  assert.equal(settle({ ...chosen, autoCorrect: false }).autoCorrect, false)
})

test("shapes from the book can be left out of one choice only", () => {
  const fontOnly = { language: "zh-Hant", proof: true, autoCorrect: true, bookGlyphs: false }
  assert.deepEqual(settle(fontOnly), fontOnly)
  // Another PDF clears the choice, and so does anything that makes it impossible.
  for (const change of [{ autoCorrect: false }, { proof: false }, { language: "en" }]) {
    const off = settle({ ...fontOnly, ...change })
    assert.equal(off.autoCorrect, false)
    const again = settle({ ...off, proof: true, language: "zh-Hant", autoCorrect: true })
    assert.equal(again.bookGlyphs, true)
  }
})

test("only applied places count as corrected", () => {
  assert(isApplied({ glyph }))
  assert(!isApplied({ glyph: { ...glyph, status: "review" } }))
  assert(!isApplied({}))
  const correction = { checked: 9, applied: 2, file: "/job/corrected.epub" }
  assert.equal(remaining(5, correction), 3)
  assert.equal(remaining(1, correction), 0)
  assert.equal(remaining(5, { ...correction, file: null }), 5)
  assert.equal(remaining(5), 5)
  assert.equal(remaining(5, null), 5)
})

test("missing font scores are left out", () => {
  assert.equal(explainScores(glyph), "系統字型相似度　原字 41.3%、候選字 90.0%")
  assert.equal(explainScores({ ...glyph, originalScore: null }), "系統字型相似度　候選字 90.0%")
  assert.equal(explainScores({ ...glyph, originalScore: 0, candidateScore: null }), "系統字型相似度　原字 0.0%")
  assert.equal(explainScores({ ...glyph, originalScore: null, candidateScore: null }), "")
})

test("the summary only promises a copy that exists", () => {
  const file = "/job/corrected.epub"
  assert.match(summarizeCorrection({ checked: 1200, applied: 3, file }), /自動修正 3 處，比對 1,200 處/)
  for (const checked of [0, 8])
    assert.doesNotMatch(summarizeCorrection({ checked, applied: 0, file: null }), /已另存/)
})

const book = {
  originalSamples: 12,
  candidateSamples: 1,
  originalScore: 0.4125,
  candidateScore: 0.9,
  decision: "support",
}

test("evidence from the book stays apart from the system font", () => {
  const { verdict, scores, incomplete } = explainBook(book)
  assert.equal(verdict, "本書字形支持候選字")
  assert.equal(scores, "本書字形相似度　原字 41.3%（12 個樣本）、候選字 90.0%（1 個樣本）")
  assert.equal(incomplete, "")
  assert.doesNotMatch(explainScores({ ...glyph, book }), /本書/)
  const verdicts = ["support", "veto", "inconclusive"].map((decision) => explainBook({ ...book, decision }).verdict)
  assert.equal(new Set(verdicts).size, 3)
})

test("incomplete samples are pointed out whatever the decision", () => {
  for (const decision of ["support", "veto", "inconclusive"]) {
    const none = explainBook({ ...book, decision, candidateSamples: 0, candidateScore: null })
    assert.match(none.scores, /原字 41\.3%（12 個樣本）、候選字沒有樣本$/)
    assert.match(none.incomplete, /缺少候選字的/)
    const unscored = explainBook({ ...book, decision, originalScore: null })
    assert.match(unscored.scores, /原字未評分（12 個樣本）/)
    assert.match(unscored.incomplete, /缺少原字的/)
  }
  const empty = { originalSamples: 0, candidateSamples: 0, originalScore: null, candidateScore: null }
  const { scores, incomplete } = explainBook({ ...empty, decision: "inconclusive" })
  assert.doesNotMatch(scores, /%/)
  assert.match(incomplete, /缺少原字與候選字的/)
})

test("the summary of the book reports counts and never an accuracy", () => {
  const learned = { samples: 12345, characters: 678, compared: 9, applied: 2, vetoed: 1 }
  const correction = { checked: 14, applied: 3, file: "/job/corrected.epub", book: learned }
  const text = summarizeBook(correction)
  assert.match(text, /樣本 12,345 個，涵蓋 678 個不同的字/)
  assert.match(text, /14 處疑點中，9 處有足夠樣本可比對，支持 2 處修正，阻止 1 處/)
  assert.doesNotMatch(text, /%|正確|準確/)
  assert.match(summarizeBook({ ...correction, file: null }), /支持 0 處修正/)
  assert.match(summarizeBook({ ...correction, book: { ...learned, compared: 0 } }), /沒有疑點能完成比對/)
  assert.match(summarizeBook({ ...correction, book: { ...learned, samples: 0 } }), /沒有收集到可用/)
  for (const missing of [undefined, null]) assert.equal(summarizeBook({ ...correction, book: missing }), "")
})
