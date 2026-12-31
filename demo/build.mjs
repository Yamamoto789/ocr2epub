import {copyFileSync as cp, mkdirSync as mkdir, writeFileSync, cpSync, readFileSync} from 'node:fs'
import {execFileSync} from 'node:child_process'
import {resolve, join} from 'node:path'
import {fileURLToPath} from 'node:url'
const here = fileURLToPath(new URL('.', import.meta.url))
const modules = resolve(process.argv[2] ?? join(here,'node_modules'))
const dest = resolve(process.argv[3] ?? join(here,'dist'))
mkdir(dest,{recursive:true})
mkdir(join(dest,'lib'),{recursive:true})
for (const name of ['index.html','style.css']) cp(join(here,name),join(dest,name))
execFileSync(process.execPath,[join(modules,'typescript/bin/tsc'),join(here,'app.ts'),'--outDir',dest,'--target','ES2022','--module','esnext','--strict'],{stdio:'inherit'})
const assets = {
 'fflate/umd/index.js':'zip.js',
 'tesseract.js/dist/tesseract.min.js':'tesseract.min.js',
 'tesseract.js/dist/worker.min.js':'worker.min.js',
 'tesseract.js/dist/worker.min.js.LICENSE.txt':'worker.min.js.LICENSE.txt',
 'tesseract.js/dist/tesseract.min.js.LICENSE.txt':'tesseract.min.js.LICENSE.txt',
 'pdfjs-dist/build/pdf.min.mjs':'pdf.min.mjs',
 'pdfjs-dist/build/pdf.worker.min.mjs':'pdf.worker.min.mjs',
}
for(const file of ['tesseract-core-lstm.wasm.js','tesseract-core-simd-lstm.wasm.js']) assets['tesseract.js-core/'+file]=file
for(const [src, name] of Object.entries(assets)) cp(join(modules,src),join(dest,'lib',name))
cpSync(join(modules,'pdfjs-dist/wasm'),join(dest,'lib/wasm'),{recursive:true})
for(const lang of ['chi_tra','chi_sim','eng']) cp(join(here,'../resource/tessdata_fast',lang+'.traineddata'),join(dest,'lib',lang+'.traineddata'))
let notices='OCR2EPUB Demo • Tesseract tessdata_fast (chi_tra, chi_sim, eng) • Apache-2.0\n'
for(const license of ['tesseract.js/LICENSE.md','tesseract.js-core/LICENSE','fflate/LICENSE','pdfjs-dist/LICENSE']){
 notices+='\n'+license+'\n'+readFileSync(join(modules,license),'utf8')+'\n'
}
writeFileSync(join(dest,'notices.txt'),notices)
writeFileSync(join(dest,'.nojekyll'),'')
