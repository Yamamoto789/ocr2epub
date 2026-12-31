// This test is also runnable against the unpacked Windows and macOS archives.
import assert from 'node:assert/strict'
import {readFileSync, writeFileSync, readdirSync, mkdtempSync, existsSync} from 'node:fs'
import {tmpdir} from 'node:os'
import {dirname,join,resolve} from 'node:path'
import {spawnSync} from 'node:child_process'
const binary=resolve(process.argv[2])
const root=mkdtempSync(join(tmpdir(),'next-verify-'))
console.log('Test directory',root)
const files=readdirSync(dirname(binary),{recursive:true})
assert(!files.some(name=>/python|\.py[cd]?$|\.pyd$|site-packages/i.test(name)))
function request(input,kind='result'){
  const proc=spawnSync(binary,[],{encoding:'utf8',input:JSON.stringify(input),timeout:120000,
    maxBuffer:16*1024*1024,env:{...process.env,PATH:'',OMP_THREAD_LIMIT:'1'}})
  const response=proc.stdout.split('\n').filter(l=>l.startsWith('OCR2EPUB:')).map(l=>JSON.parse(l.slice(9))).at(-1)
  assert.equal(response?.kind,kind,JSON.stringify(response)||proc.stderr)
  assert.equal(proc.status,kind==='result'?0:1)
  return response
}
const {path}=request({action:'sample',folder:join(root,'中文 sample')})
const preview=request({action:'preview',path,page:2})
assert.equal(preview.pages,2)
assert.equal(Buffer.from(preview.image,'base64').subarray(1,4).toString(),'PNG')
request({action:'preview',path,page:3},'error')
const options={language:'en',engine:'tesseract',pages:'all',title:'A&B <local>',force:true,proof:true,workers:1,batch:1}
const args={action:'convert',path,cache:join(root,'cache'),folder:join(root,'books'),options}
for(const change of [{pages:'2'},{engine:'remote'},{pages:'3-1'}])
  request({...args,options:{...options,...change}},'error')
assert(!existsSync(args.folder))
const first=request(args)
assert(first.structural && first.pages===2 && first.review!==null && !first.warning && !first.imagePages.length)
const base=JSON.parse(readFileSync(join(first.folder,'pages.json')))
assert.match(base[0][1],/First chapter/i)
assert.match(base[1][1],/Second chapter/i)
assert.equal(JSON.parse(readFileSync(join(first.folder,'proof/proof.json'))).issues.length,first.review)
assert.equal(request(args).cacheHits,2)
const cacheFile=join(args.cache,'native-v1',first.pdfHash,'en-primary-1.json')
const bad=JSON.parse(readFileSync(cacheFile))
bad.reading.text='corrupt entry'
writeFileSync(cacheFile,JSON.stringify(bad))
const fixed=request({...args,deferProof:true})
assert.equal(fixed.cacheHits,1)
assert.equal(fixed.epubHash,first.epubHash)
const finish={...args,action:'finish',epub:fixed.file,epubHash:fixed.epubHash,pdfHash:fixed.pdfHash,textHash:fixed.textHash}
for(const key of ['pdfHash','epubHash','textHash'])request({...finish,[key]:'bad'},'error')
assert.equal(request(finish).review,first.review)
const one=request({...args,options:{...options,pages:'2',proof:false,force:false}})
assert.deepEqual(one.embeddedPages,[2])
assert.equal(one.pages,1)
console.log('Native preview, selection, OCR, proof, cache repair and deferred validation passed')
