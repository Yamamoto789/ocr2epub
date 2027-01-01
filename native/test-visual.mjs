// Run with an installed engine. Only the bundled synthetic PDF reaches this loopback stub.
import assert from 'node:assert/strict'
import {execFile} from 'node:child_process'
import {promisify} from 'node:util'
import {createServer} from 'node:http'
import {mkdtempSync,readFileSync,readdirSync,writeFileSync} from 'node:fs'
import {join, resolve} from 'node:path'
import {tmpdir} from 'node:os'

const root=mkdtempSync(join(tmpdir(),'visual-verify-'))
const engine=resolve(process.argv[2])
const key='synthetic-secret'
async function run(args) {
  const child=promisify(execFile)(engine,[],{timeout:90000,env:{...process.env,OMP_THREAD_LIMIT:'1'}})
  child.child.stdin.end(JSON.stringify(args))
  const {stdout}=await child
  assert(!stdout.includes(key))
  const r=JSON.parse(stdout.trim().split('\n').at(-1).slice(9))
  assert.equal(r.kind,'result')
  return r
}
const {path}=await run({action:'sample',folder:join(root,'sample')})
const options={language:'en',engine:'tesseract',pages:'all',force:true,proof:true,title:'Test'}
const args={action:'convert',path,cache:join(root,'cache'),folder:join(root,'output'),options}
const baseline=await run(args)
const source=JSON.parse(readFileSync(join(baseline.folder,'pages.json')))
let count=0,active=0,peak=0
const server=createServer(async(req,res)=>{
  const chunks=[]
  for await (const part of req) chunks.push(part)
  const data=JSON.parse(Buffer.concat(chunks))
  assert.equal(req.url,'/v1/chat/completions')
  assert.equal(req.headers.authorization,'Bearer '+key)
  const [image,text]=data.messages[0].content
  assert.match(image.image_url.url,/^data:image\/png;base64,/)
  assert.equal(text.text,'Free OCR.')
  const page=count++%2
  peak=Math.max(++active,peak)
  await new Promise(r=>setTimeout(r,100))
  active--
  if(data.model.endsWith('redirect')){
    res.writeHead(302,{Location:'/wrong'});res.end();return
  }
  const bad=data.model.endsWith('bad')
  const content=bad?'As an AI, I cannot read this':source[page][1].replaceAll(/\s+/g,' ').replace('chapter','chapler')
  res.end(JSON.stringify({choices:[{message:{content},finish_reason:'stop'}],usage:{prompt_tokens:20,completion_tokens:10}}))
})
await new Promise(r=>server.listen(0,'127.0.0.1',r))
try {
  const visual={provider:'compatible',model:'deepseek-ocr-test',scope:'all',workers:2,limit:2,apiKey:key,consent:true,
    endpoint:'http://127.0.0.1:'+server.address().port+'/v1/chat/completions'}
  async function check(change={}){
    const r=await run({...args,options:{...options,visual:{...visual,...change}}})
    assert.equal(r.epubHash,baseline.epubHash)
    const report=readFileSync(join(r.folder,'proof/proof.json'),'utf8')
    assert(!report.includes(key))
    assert.deepEqual(JSON.parse(report).summary.visual,r.visual)
    return r.visual
  }
  assert((await check({consent:false})).error)
  assert.equal(count,0)
  const a=await check()
  assert.equal(a.completed,2,JSON.stringify(a))
  assert.equal(peak,2)
  assert.equal(a.inputTokens,40)
  assert.equal(a.outputTokens,20)
  assert.equal((await check()).cached,2)
  assert.equal(count,2)
  const folder=join(args.cache,'visual-v1')
  const file=join(folder,readdirSync(folder)[0])
  assert(!readFileSync(file,'utf8').includes(key))
  writeFileSync(file,'{}')
  assert.equal((await check()).requests,1)
  const bad=await check({model:'deepseek-ocr-bad',limit:1})
  assert.equal(bad.requests,2)
  assert.equal(bad.failed,1)
  assert.equal(bad.skipped,1)
  assert.equal((await check({model:'deepseek-ocr-redirect',limit:1})).failed,1)
  assert.equal(count,6)
  console.log('Visual review passed: consent, concurrency, accounting, retry, redirect refusal, cache repair, unchanged EPUB')
} finally {server.close()}
