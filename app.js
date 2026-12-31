"use strict";
const el = (id) => document.getElementById(id);
const preview = el('preview');
const fileInput = el('file');
const lang = el('lang');
const content = el('text');
const save = el('save');
const page = el('page');
const message = (text) => { el('status').textContent = text; };
const asset = (name) => new URL('lib/' + name, document.baseURI).href;
let pdf;
let busy = false;
function update() {
    el('count').textContent = Array.from(content.value.trim()).length + ' 字';
    save.disabled = busy || !content.value.trim();
}
function lock(value) {
    busy = value;
    for (const id of ['pick', 'run', 'sample', 'lang', 'page'])
        el(id).disabled = value;
    content.readOnly = value;
    update();
}
function replaceImage(canvas, name) {
    preview.width = canvas.width;
    preview.height = canvas.height;
    preview.getContext('2d').drawImage(canvas, 0, 0);
    el('name').textContent = name;
    el('paging').hidden = !pdf;
    content.value = '';
    update();
}
function sample() {
    void pdf?.destroy();
    pdf = undefined;
    lang.value = 'eng';
    const c = document.createElement('canvas');
    c.width = 960;
    c.height = 1140;
    const ctx = c.getContext('2d');
    ctx.fillStyle = '#fffcf2';
    ctx.fillRect(0, 0, c.width, c.height);
    ctx.fillStyle = '#232b29';
    ctx.font = 'bold 67px Georgia, serif';
    ctx.fillText('The Harbor Library', 82, 167);
    ctx.fillRect(84, 221, 785, 3);
    ctx.font = '43px Georgia, serif';
    const lines = ['Every morning, before the first ferry', 'reaches the pier, the librarian opens', 'the tall windows facing the water.', '', 'On a small table by the door sits a', 'blue notebook. Visitors write down', 'the title of a book they would like', 'to find on their next visit.'];
    lines.forEach((line, i) => ctx.fillText(line, 84, 328 + i * 78));
    replaceImage(c, '合成範例');
    message('已載入英文範例。首次辨識會下載引擎和語言包。');
}
function resize(width, height) {
    if (!(width > 0 && height > 0 && Number.isFinite(width + height)))
        throw Error();
    const scale = Math.min(3000 / Math.max(width, height), Math.sqrt(5000000 / (width * height)));
    const canvas = document.createElement('canvas');
    canvas.width = Math.max(1, Math.round(scale * width));
    canvas.height = Math.max(1, Math.round(scale * height));
    return { canvas, scale };
}
async function pdfPage(doc, n) {
    const p = await doc.getPage(n);
    const dims = p.getViewport({ scale: 1 });
    const { canvas, scale } = resize(dims.width, dims.height);
    await p.render({ canvas, canvasContext: canvas.getContext('2d'), viewport: p.getViewport({ scale }) }).promise;
    p.cleanup();
    return canvas;
}
function mayReplace() {
    return !content.value.trim() || confirm('這會清除目前的校對文字，確定要繼續嗎？');
}
el('pick').onclick = () => fileInput.click();
el('sample').onclick = () => { if (mayReplace())
    sample(); };
let current = 1;
fileInput.onchange = async () => {
    const file = fileInput.files?.[0];
    fileInput.value = '';
    if (!file || !mayReplace())
        return;
    if (file.size > 30 * 1024 * 1024)
        return message('檔案超過 30 MB，請改用較小的檔案。');
    lock(true);
    message('正在讀取檔案…');
    let doc;
    try {
        let canvas;
        if (file.type === 'application/pdf' || /\.pdf$/i.test(file.name)) {
            const url = asset('pdf.min.mjs');
            const api = await import(url);
            api.GlobalWorkerOptions.workerSrc = asset('pdf.worker.min.mjs');
            doc = await api.getDocument({ data: await file.arrayBuffer(), isEvalSupported: false, wasmUrl: asset('wasm/') }).promise;
            if (!doc)
                throw Error();
            canvas = await pdfPage(doc, 1);
            page.value = '1';
            current = 1;
            page.max = el('pages').textContent = String(doc.numPages);
        }
        else {
            if (!['image/jpeg', 'image/png'].includes(file.type))
                throw Error();
            const img = await createImageBitmap(file);
            canvas = resize(img.width, img.height).canvas;
            const context = canvas.getContext('2d');
            context.fillStyle = 'white';
            context.fillRect(0, 0, canvas.width, canvas.height);
            context.drawImage(img, 0, 0, canvas.width, canvas.height);
            img.close();
        }
        void pdf?.destroy();
        pdf = doc;
        replaceImage(canvas, file.name);
        message('請選擇原稿語言，再按「開始辨識」。');
    }
    catch {
        void doc?.destroy();
        message('無法讀取。請使用未加密的 PDF 或有效的 JPG、PNG。');
    }
    finally {
        lock(false);
    }
};
page.onchange = async () => {
    if (!pdf)
        return;
    const n = Math.round(Math.min(pdf.numPages, Math.max(1, Number(page.value) || 1)));
    page.value = String(current);
    if (n === current || !mayReplace())
        return;
    lock(true);
    try {
        replaceImage(await pdfPage(pdf, n), el('name').textContent);
        page.value = String(current = n);
        message('已切換頁面，請重新辨識。');
    }
    catch {
        message('無法顯示指定頁面。');
    }
    finally {
        lock(false);
    }
};
el('run').onclick = async () => {
    if (!mayReplace())
        return;
    lock(true);
    message('正在載入本機辨識引擎與語言包…');
    let worker;
    try {
        worker = await Tesseract.createWorker(lang.value, 1, {
            workerPath: asset('worker.min.js'), corePath: asset(''), langPath: asset(''),
            workerBlobURL: false, gzip: false, cacheMethod: 'none',
            logger: ({ status, progress }) => {
                if (status === 'recognizing text')
                    message('正在辨識　' + Math.round(progress * 100) + '%');
            },
        });
        const result = await worker.recognize(preview);
        content.value = result.data.text.trim();
        message(content.value ? '辨識完成。可直接校對，然後下載單頁 EPUB。' : '未辨識到文字，請檢查原稿和語言。');
    }
    catch {
        message('辨識未完成，請確認網路可載入引擎及語言包後重試。');
    }
    finally {
        lock(false);
        void worker?.terminate();
    }
};
content.oninput = update;
save.onclick = () => {
    const enc = (s) => new TextEncoder().encode(s);
    const text = content.value.replace(/[\x00-\x08\x0B\x0C\x0E-\x1F\uFFFE\uFFFF]/g, '').replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;');
    const body = text.split(/\r?\n/).filter(l => l.trim()).map(l => '<p>' + l + '</p>').join('');
    const language = lang.value === 'eng' ? 'en' : lang.value.startsWith('chi_tra') ? 'zh-Hant' : 'zh-Hans';
    const title = 'OCR2EPUB';
    const html = (data) => enc(`<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" xml:lang="${language}"><head><title>${title}</title></head><body>${data}</body></html>`);
    const bytes = fflate.zipSync({
        'mimetype': enc('application/epub+zip'),
        'META-INF/container.xml': enc('<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles><rootfile full-path="book.opf" media-type="application/oebps-package+xml"/></rootfiles></container>'),
        'book.opf': enc(`<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="id"><metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:identifier id="id">urn:uuid:${crypto.randomUUID()}</dc:identifier><dc:title>${title}</dc:title><dc:language>${language}</dc:language><meta property="dcterms:modified">${new Date().toISOString().slice(0, 19)}Z</meta></metadata><manifest><item id="nav" properties="nav" href="nav.xhtml" media-type="application/xhtml+xml"/><item id="page" href="page.xhtml" media-type="application/xhtml+xml"/></manifest><spine><itemref idref="page"/></spine></package>`),
        'nav.xhtml': html('<nav epub:type="toc"><h1>OCR2EPUB</h1><ol><li><a href="page.xhtml">1</a></li></ol></nav>'),
        'page.xhtml': html(body),
    }, { level: 0 });
    const a = document.createElement('a');
    a.href = URL.createObjectURL(new Blob([bytes], { type: 'application/epub+zip' }));
    a.download = 'OCR2EPUB.epub';
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 60000);
};
sample();
