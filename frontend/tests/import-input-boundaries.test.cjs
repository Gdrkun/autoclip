const { test } = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm'), ts = require('typescript')
const defaults = { goal:'auto', language:'source', aspect:null, duration:null, instruction:'', auto_render_limit:3 }
function load(name, mocks, globals = {}) {
  const exports = {}
  const source = fs.readFileSync(path.join(__dirname, '../src/features/studio', name), 'utf8')
  vm.runInNewContext(ts.transpileModule(source, { compilerOptions: {
    module:ts.ModuleKind.CommonJS, target:ts.ScriptTarget.ES2020,
  } }).outputText, { exports, require:id=>mocks[id] || assert.fail(id), ...globals })
  return exports
}
function storage(initial = null) {
  let value = initial
  return { getItem:()=>value, setItem:(_key,next)=>{value=next}, removeItem:()=>{value=null} }
}

test('restored import background is bounded to the API limit without changing other preferences', () => {
  const old = { version:1, source:'link', url:'https://youtube.com/watch?v=fixture', platforms:['bilibili'],
    options:{...defaults,background_query:'x'.repeat(201),instruction:'keep my instructions',quick_preview:true} }
  const api=load('importDraft.ts',{'./types':{defaultImportOptions:defaults}}, {sessionStorage:storage(JSON.stringify(old))})
  const value=api.loadImportDraft()
  assert.equal(value.options.background_query,'x'.repeat(200))
  assert.equal(value.options.instruction,old.options.instruction)
  assert.equal(value.options.quick_preview,true)
  assert.equal(value.url,old.url)
  assert.equal(old.options.background_query.length,201)
})

test('production preset recovery and saving apply the same background limit', () => {
  const draft=load('importDraft.ts',{'./types':{defaultImportOptions:defaults}})
  const original={id:'saved',name:'preset',platforms:['douyin'],options:{...defaults,background_query:'x'.repeat(1000)}}
  const local=storage(JSON.stringify([original]))
  const presets=load('productionPresetStorage.ts',{'./importDraft':draft},{localStorage:local})
  assert.equal(presets.readProductionPresets()[0].options.background_query,'x'.repeat(200))
  presets.storeProductionPreset([],original)
  assert.equal(JSON.parse(local.getItem())[0].options.background_query,'x'.repeat(200))
  assert.equal(original.options.background_query.length,1000)
})

test('same-tab draft saves are bounded while file references stay in memory', () => {
  const session=storage(),video={name:'original.mp4'},subtitle={name:'original.srt'}
  const api=load('importDraft.ts',{'./types':{defaultImportOptions:defaults}},{sessionStorage:session})
  const original={source:'file',url:'',options:{...defaults,background_query:'x'.repeat(201)},browser:'',platforms:['douyin'],
    file:video,subtitle,fileName:video.name,subtitleName:subtitle.name}
  api.saveImportDraft(original)
  const value=api.loadImportDraft()
  assert.equal(value.options.background_query.length,200)
  assert.equal(value.file,video)
  assert.equal(value.subtitle,subtitle)
  const saved=JSON.parse(session.getItem())
  assert.equal(saved.options.background_query.length,200)
  assert.ok(!('file' in saved) && !('subtitle' in saved))
  assert.equal(original.options.background_query.length,201)
})

test('restored background limits never leave an incomplete Unicode character', () => {
  const api=load('importDraft.ts',{'./types':{defaultImportOptions:defaults}})
  assert.equal(api.normalizeImportOptions({background_query:'a'.repeat(199)+'😀rest'}).background_query,'a'.repeat(199))
  assert.equal(api.normalizeImportOptions({background_query:'a'.repeat(198)+'😀rest'}).background_query,'a'.repeat(198)+'😀')
})
