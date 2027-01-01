// Stage only explicit native resources. No shell expansion and no copied runtime tree.
import { execFileSync } from 'node:child_process'
import { copyFileSync, chmodSync, existsSync, mkdirSync, readFileSync, readdirSync, writeFileSync } from 'node:fs'
import { resolve, join, dirname, basename } from 'node:path'
import { fileURLToPath } from 'node:url'
import { createHash } from 'node:crypto'

const here = dirname(fileURLToPath(import.meta.url))
const [platform, uiPath, enginePath, depsPath, dest] = process.argv.slice(2)
if (!['macos', 'windows'].includes(platform) || !dest)
  throw Error('Usage: node package.mjs macos|windows UI_BINARY ENGINE_BINARY DEPENDENCIES OUTPUT')
const mac = platform === 'macos'
const out = resolve(dest), deps = resolve(depsPath)
const app = 'OCR2EPUB Next' + (mac ? '.app' : '')
const root = join(out, app)
const resources = mac ? join(root, 'Contents/Resources') : root
const engine = join(resources, 'engine')
const archive = join(out, 'OCR2EPUB-Next-' + (mac ? 'macOS-arm64' : 'Windows-x64') + '.zip')
if (existsSync(root) || existsSync(archive)) throw Error('Choose a fresh output path')
const run = (cmd,args) => execFileSync(cmd,args,{encoding:'utf8'})
function copy(from,to) {
  mkdirSync(dirname(to),{recursive:true})
  copyFileSync(from,to)
}
const licenses=join(engine,'licenses')
function notices(from,to) {
  for(const e of readdirSync(from,{withFileTypes:true})){
    if(e.isDirectory()) notices(join(from,e.name),join(to,e.name))
    else if(e.isFile() && /\.(txt|md|rst|html)$|^LICENSE$|^COPYING$/i.test(e.name)) copy(join(from,e.name),join(to,e.name))
  }
}
notices(join(deps,'licenses'),licenses)
copy(join(here,'../LICENSE'),join(licenses,'OCR2EPUB-LICENSE'))
copy(join(here,'../THIRD_PARTY_LICENSES/Apache-2.0'),join(licenses,'Apache-2.0.txt'))
copy(join(here,'NOTICES.md'),join(licenses,'NOTICES.md'))
for (const name of ["Unicode-3.0.txt","Leptonica.txt","lopdf-MIT.txt"]) copy(join(here,"../THIRD_PARTY_LICENSES",name),join(licenses,name))
for (const lang of ['eng','chi_tra','chi_sim']) {
  const f = lang + '.traineddata'
  copy(join(here,'../resource/tessdata_fast',f),join(engine,'tessdata',f))
}
for (const f of ['model_quantized.onnx','vocab.txt'])
  copy(join(here,'../.models/bert-base-chinese',f),join(engine,'bert-base-chinese',f))
for (const family of ['uer4','uer6'])
  copy(join(here,'../.models',family,'model.onnx'),join(engine,family,'model.onnx'))
const worker = join(engine,'ocr2epub-engine'+(mac?'':'.exe'))
copy(enginePath,worker)
const files=mac ? ['libpdfium.dylib','libonnxruntime.dylib'] :
  ['pdfium.dll','onnxruntime.dll','onnxruntime-directml.dll','DirectML.dll','onnxruntime_providers_shared.dll','tesseract50.dll','leptonica-1.82.0.dll']
for(const f of files) copy(join(deps,f),join(engine,f))

if (mac) {
  const copied=new Map()
  function dylib(source,name=basename(source)){
    if(copied.has(source))return copied.get(source)
    copied.set(source,name)
    const dst=join(engine,name)
    copy(source,dst)
    chmodSync(dst,0o755)
    const args=['-id','@loader_path/'+name]
    const brew=dirname(dirname(source))
    for(const f of readdirSync(brew).filter(x=>/^(license|copying|copyright)/i.test(x)))
      copy(join(brew,f),join(licenses,basename(brew)+'-'+f))
    for(const line of run('otool',['-L',source]).trim().split('\n').slice(2)){
      const dep=line.trim().split(' (compatibility')[0]
      if(dep.startsWith('/usr/lib/')||dep.startsWith('/System/'))continue
      const resolved=dep.startsWith('@rpath/') ? join(dirname(source),basename(dep)) : dep
      if(!resolved.startsWith('/'))throw Error('Unresolved dependency '+dep)
      args.push('-change',dep,'@loader_path/'+dylib(resolved))
    }
    run('install_name_tool',[...args,dst])
    return name
  }
  dylib(process.env.TESSERACT_DYLIB || '/opt/homebrew/opt/tesseract/lib/libtesseract.5.dylib','libtesseract.dylib')
  const binary=join(root,'Contents/MacOS/ocr2epub-native')
  copy(uiPath,binary)
  for(const f of [binary,worker,...files.map(f=>join(engine,f)),...[...copied.values()].map(f=>join(engine,f))]){
    chmodSync(f,0o755)
    const links=run('otool',['-L',f]).split('\n').slice(f.endsWith('.dylib')?2:1)
    if(links.some(l=>l.trim()&&!/^\s*(\/usr\/lib\/|\/System\/|@loader_path\/)/.test(l)))throw Error('Non-portable library '+f)
    run('codesign',['--force','--sign','-','--timestamp=none',f])
  }
  const props={CFBundleName:'OCR2EPUB Next',CFBundleIdentifier:'com.yamamoto789.ocr2epub.next',CFBundleExecutable:'ocr2epub-native',
    CFBundlePackageType:'APPL',CFBundleVersion:'0.5.0',CFBundleShortVersionString:'0.5.0',CFBundleIconFile:'Next.icns',LSMinimumSystemVersion:'15.8'}
  writeFileSync(join(root,'Contents/Info.plist'),'<?xml version="1.0"?><plist version="1.0"><dict>'+Object.entries(props).map(([k,v])=>'<key>'+k+'</key><string>'+v+'</string>').join('')+'<key>NSHighResolutionCapable</key><true/></dict></plist>')
  const icon=readFileSync(join(here,'src-tauri/icons/icon.png'))
  const header=Buffer.from('icns....ic09....')
  header.writeUInt32BE(icon.length+16,4)
  header.writeUInt32BE(icon.length+8,12)
  writeFileSync(join(resources,'Next.icns'),Buffer.concat([header,icon]))
  run('codesign',['--force','--sign','-','--timestamp=none',root])
  run('codesign',['--verify','--deep','--strict',root])
} else {
  copy(uiPath,join(root,'OCR2EPUB Next.exe'))
  if(readFileSync(uiPath).toString('latin1').toLowerCase().includes('webview2loader.dll'))
    copy(join(dirname(uiPath),'WebView2Loader.dll'),join(root,'WebView2Loader.dll'))
}
if(process.platform==='win32')execFileSync('tar',['-a','-cf',archive,app],{cwd:out})
else execFileSync('zip',['-q','-r',archive,app],{cwd:out})
console.log(createHash('sha256').update(readFileSync(archive)).digest('hex')+'  '+basename(archive))
