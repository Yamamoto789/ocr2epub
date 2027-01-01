// Run with `node --test src/correction.test.mjs`. Node 22.18 or later reads the TypeScript directly.
import assert from "node:assert/strict"
import test from "node:test"
import { correctable, explainScores, isApplied, remaining, settle, summarizeCorrection } from "./correction.ts"

const glyph = { status: "applied", reason: "", originalScore: 0.4125, candidateScore: 0.9 }

test("corrections need a Chinese proof", () => {
  for (const language of ["zh-Hant", "zh-Hans"]) {
    assert(correctable({ language, proof: true }))
    assert(!correctable({ language, proof: false }))
  }
  assert(!correctable({ language: "en", proof: true }))
})

test("a choice that stops applying does not come back", () => {
  const chosen = { language: "zh-Hant", proof: true, autoCorrect: true, title: "書" }
  assert.deepEqual(settle(chosen), chosen)
  for (const change of [{ proof: false }, { language: "en" }]) {
    const off = settle({ ...chosen, ...change })
    assert.equal(off.autoCorrect, false)
    assert.equal(settle({ ...off, proof: true, language: "zh-Hant" }).autoCorrect, false)
  }
  assert.equal(settle({ ...chosen, autoCorrect: false }).autoCorrect, false)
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

test("missing scores are left out", () => {
  assert.equal(explainScores(glyph), "字形相似度　原字 41.3%、候選字 90.0%")
  assert.equal(explainScores({ ...glyph, originalScore: null }), "字形相似度　候選字 90.0%")
  assert.equal(explainScores({ ...glyph, originalScore: 0, candidateScore: null }), "字形相似度　原字 0.0%")
  assert.equal(explainScores({ ...glyph, originalScore: null, candidateScore: null }), "")
})

test("the summary only promises a copy that exists", () => {
  const file = "/job/corrected.epub"
  assert.match(summarizeCorrection({ checked: 1200, applied: 3, file }), /自動修正 3 處，比對 1,200 處/)
  for (const checked of [0, 8])
    assert.doesNotMatch(summarizeCorrection({ checked, applied: 0, file: null }), /已另存/)
})
