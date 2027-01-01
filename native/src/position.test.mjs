// Run with `node --test src/position.test.mjs`. Node 22.18 or later reads the TypeScript directly.
import assert from "node:assert/strict"
import test from "node:test"
import { explainPosition, frame, locate, pngSize, surroundings } from "./position.ts"

// A5 at 400 DPI and the same page in the preview, both rounded up to full pixels.
const pageSize = [2332, 3307]
const image = [762, 1080]
const rawBox = [1166, 1653, 180, 60]
const box400dpi = [1226, 1655, 58, 56]
const segment = { method: "refined", pageSize, rawBox, reason: "依墨跡間隙切分" }
const near = (actual, expected) =>
  actual.forEach((n, i) => assert(Math.abs(n - expected[i]) < 0.01, `${actual} is not ${expected}`))
const contains = ([x, y, w, h], [left, top, width, height]) =>
  x <= left && y <= top && x + w >= left + width && y + h >= top + height

test("the size comes from the image itself", () => {
  const png = (width, height) => {
    const header = Buffer.from("89504e470d0a1a0a0000000d494844520000000000000000080200000000000000", "hex")
    header.writeUInt32BE(width, 16)
    header.writeUInt32BE(height, 20)
    return header.toString("base64")
  }
  assert.deepEqual(pngSize(png(762, 1080)), image)
  assert.deepEqual(pngSize(png(1080, 65537)), [1080, 65537])
  for (const bad of ["", "iVBORw0KGgo=", "不是影像", png(0, 1080), Buffer.alloc(40, 65).toString("base64")])
    assert.equal(pngSize(bad), undefined)
})

test("both rectangles follow the page to the size of the preview", () => {
  const mark = locate({ box400dpi, segment }, image)
  near(mark.raw, [381, 539.84, 58.82, 19.59])
  near(mark.final, [400.61, 540.49, 18.95, 18.29])
  assert(mark.moved)
  // Every edge of the page stays an edge of the image.
  const whole = locate({ box400dpi: [0, 0, ...pageSize], segment }, image)
  near(whole.final, [0, 0, ...image])
  assert.equal(locate({ box400dpi: rawBox, segment }, image).moved, false)
})

test("landscape pages and pages below 400 DPI use their own size", () => {
  // The engine limits the longest side to 6400 pixels, so a fixed resolution would be wrong.
  const wide = { ...segment, pageSize: [6400, 3200], rawBox: [3200, 1600, 64, 64] }
  near(locate({ segment: wide }, [1080, 540]).raw, [540, 270, 10.8, 10.8])
  const tiny = { ...segment, pageSize: [56, 112], rawBox: [28, 56, 7, 7] }
  near(locate({ segment: tiny }, [540, 1080]).raw, [270, 540, 67.5, 67.5])
})

test("reports without a page size have no mark", () => {
  for (const glyph of [{}, { box400dpi }, { box400dpi, segment: null }]) {
    assert.equal(locate(glyph, image), undefined)
    const { method, legend, note } = explainPosition(glyph)
    assert.equal(method, "")
    assert.deepEqual(legend, [])
    assert.match(note, /沒有字框位置資料/)
  }
})

test("numbers outside of the page are never drawn", () => {
  const wrong = [
    [-1, 0, 20, 20],
    [0, -1, 20, 20],
    [0, 0, 0, 20],
    [0, 0, 20, -5],
    [2320, 0, 20, 20],
    [0, 3300, 20, 20],
    [NaN, 0, 20, 20],
    [0, 0, Infinity, 20],
  ]
  for (const box of wrong) {
    assert.equal(locate({ box400dpi, segment: { ...segment, rawBox: box } }, image), undefined)
    // The rectangle from OCR can still be shown under its own name.
    const mark = locate({ box400dpi: box, segment }, image)
    assert.equal(mark.final, undefined)
    assert.deepEqual(explainPosition({ segment }, mark).legend.map(({ kind }) => kind), ["raw"])
  }
  for (const size of [[0, 0], [-2332, -3307], [NaN, 3307], [Infinity, Infinity]])
    assert.equal(locate({ box400dpi, segment: { ...segment, pageSize: size } }, image), undefined)
})

test("a page with other proportions is not the compared page", () => {
  for (const other of [[1080, 762], [810, 1080], [762, 1000]]) {
    const glyph = { box400dpi, segment }
    assert.equal(locate(glyph, other), undefined)
    assert.match(explainPosition(glyph, locate(glyph, other)).note, /與目前的預覽不符/)
  }
  for (const rounded of [[763, 1080], [762, 1081]]) assert(locate({ segment }, rounded))
})

test("the frame surrounds the final rectangle and stays small", () => {
  const mark = locate({ box400dpi, segment }, image)
  const box = frame(mark, image)
  assert(contains(box, mark.final))
  near([box[0] + box[2] / 2, box[1] + box[3] / 2], [410.09, 549.63])
  assert(box[2] < 40 && box[3] < 40)
  const uncertain = locate({ segment }, image)
  assert(contains(frame(uncertain, image), uncertain.raw))
})

test("the magnified part shows both rectangles and never leaves the image", () => {
  const places = [[0, 0], [2274, 0], [0, 3251], [2274, 3251], [1226, 1655]]
  for (const [x, y] of places) {
    const box = [x, y, 58, 56]
    for (const raw of [box, [0, y, 2332, 56], [x, Math.min(y, 3000), 58, 300]]) {
      const mark = locate({ box400dpi: box, segment: { ...segment, rawBox: raw } }, image)
      const part = surroundings(mark, image)
      near([Math.min(0, part[0], part[1])], [0])
      assert(part[0] + part[2] <= image[0] + 0.01 && part[1] + part[3] <= image[1] + 0.01)
      const slack = [part[0] - 0.01, part[1] - 0.01, part[2] + 0.02, part[3] + 0.02]
      assert(contains(slack, mark.raw) && contains(slack, mark.final))
    }
  }
  // A single character gets enlarged together with a few neighbours.
  const mark = locate({ box400dpi, segment: { ...segment, rawBox: box400dpi } }, image)
  const [, , width, height] = surroundings(mark, image)
  assert(width > mark.final[2] * 4 && width < mark.final[2] * 12 && height > mark.final[3] * 2)
})

test("labels describe the method without any claim about correctness", () => {
  const names = ["refined", "fallback", "uncertain"].map((method) => {
    const glyph = { box400dpi, segment: { ...segment, method } }
    const text = explainPosition(glyph, locate(glyph, image))
    assert.match(text.method, /依墨跡間隙切分$/)
    assert.deepEqual(text.legend.map(({ kind }) => kind), ["final", "raw"])
    assert.match(text.note, /不代表定位或判斷正確/)
    assert.doesNotMatch(JSON.stringify(text), /%|信心|把握|機率/)
    return text.method
  })
  assert.equal(new Set(names).size, 3)
  const silent = { segment: { ...segment, reason: "" } }
  assert.equal(explainPosition(silent).method, "重新定位字框")
  const same = { box400dpi: rawBox, segment }
  const { legend } = explainPosition(same, locate(same, image))
  assert.equal(legend.length, 1)
  assert.match(legend[0].label, /相同/)
  assert.match(explainPosition({ segment }, locate({ segment }, image)).note, /只標出 OCR 原始字框/)
})
