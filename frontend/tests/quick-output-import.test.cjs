const {test}=require('node:test')
const assert=require('node:assert/strict')
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm'),ts=require('typescript')
class FormDataMock { constructor(){this.rows=[]} append(key,value){this.rows.push([key,value])} get(key){const row=this.rows.find(item=>item[0]===key);return row&&row[1]} entries(){return this.rows.values()} }

function loadReadiness(){
 const exports={}
 const source=fs.readFileSync(path.join(__dirname,'../src/features/studio/importReadiness.ts'),'utf8')
 vm.runInNewContext(ts.transpileModule(source,{compilerOptions:{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2020}}).outputText,{exports,require(){throw new Error('importReadiness')}})
 return exports
}
function load(mocks){
 const exports={}
 const source=fs.readFileSync(path.join(__dirname,'../src/features/studio/CreativeImport.tsx'),'utf8')
 vm.runInNewContext(ts.transpileModule(source,{compilerOptions:{module:ts.ModuleKind.CommonJS,jsx:ts.JsxEmit.ReactJSX,target:ts.ScriptTarget.ES2020}}).outputText,{AbortController,FormData:FormDataMock,exports,require:id=>{assert.ok(id in mocks,id);return mocks[id]}})
 return exports.default
}
function nodes(value){return !value||typeof value!=='object'?[]:Array.isArray(value)?value.flatMap(nodes):[value,...nodes(value.props?.children)]}

const importCases = [
 { label:'link', sourceKind:'link' },
 { label:'file', sourceKind:'file', filename:'recording.FLV', projectName:'recording' },
 { label:'Zhijiang file', sourceKind:'file', filename:'recording.FLV', projectName:'recording', memes:true },
 { label:'Zhijiang link', sourceKind:'link', memes:true },
 { label:'long filename', sourceKind:'file', filename:'a'.repeat(201)+'.mp4', projectName:'a'.repeat(200) },
 { label:'unicode filename', sourceKind:'file', filename:'a'.repeat(199)+'😀rest.mp4', projectName:'a'.repeat(199)+'😀' },
 { label:'padded filename', sourceKind:'file', filename:'  recording  .MP4', projectName:'recording' },
]
for (const entry of importCases) test(`quick ${entry.label} import submits platform targets, branding and auto-starts to results`,async()=>{
 const sourceKind=entry.sourceKind
 const file=sourceKind==='file'?{name:entry.filename,size:1024,lastModified:1}:null
 const calls=[],navigations=[];let index=0
 const ready={analysis_mode:'auto',ready:true,checks:{analysis:{ok:true,code:'configured',repair:'none'},transcription:{ok:true,code:'whisper_installed',repair:'none'},visual:{ok:true,code:'optional',repair:'none'},ffmpeg:{ok:true,code:'available',repair:'none'}}}
 const states=[[sourceKind,()=>{}],['https://youtube.com/watch?v=video',()=>{}],[file,()=>{}],[null,()=>{}],[{goal:'auto',language:'source',aspect:null,duration:null,instruction:'优先唱歌和搞笑互动',visual_reactions:true,reaction_budget:4,zhijiang_memes:entry.memes,zhijiang_replay:'https://www.bilibili.com/video/BV1sw4m1a7pT/?p=2'},()=>{}],['',()=>{}],[['douyin'],()=>{}],[false,()=>{}],[false,()=>{}],['',()=>{}],[ready,()=>{}],[true,()=>{}],[false,()=>{}]]
 const component=load({
  'react-i18next':{useTranslation:()=>{}},'../../i18n':{t:x=>x},
  react:{useState:value=>states[index++]||[typeof value==='function'?value():value,()=>{}],useEffect:()=>{},useRef:current=>({current})},antd:{Select:'select'},'react-router-dom':{useNavigate:()=>path=>navigations.push(path)},
  'react/jsx-runtime':{jsx:(type,props)=>({type,props}),jsxs:(type,props)=>({type,props}),Fragment:'fragment'},
  '../../ui':{Btn:'button',Segmented:'segmented',Dialog:'dialog',StatusDot:'status'},'./PlatformPicker':{default:'platform-picker'},
  './api':{studioApi:{import:async body=>{calls.push(body);return {project_id:'project-1'}},readiness:async()=>ready},errorText:String},'../../analytics/studio':{trackQuickOutputPlatforms(){}},'../../analytics/experience':{trackExperience(){}},
  '../../analytics/flags':{useFlag:()=>false,featureSnapshot:()=>({pkg_templates_v1:false})},
  './TemplatePicker':{default:'template-picker',templateImportFields:()=>({})},
  './StyleProbeLine':{default:'style-probe'},
  './editingStyleSession':{readStyle:()=>({key:'',status:'idle',result:null,latencyMs:0})},
  './importDraft':{loadImportDraft:()=>null,saveImportDraft(){},clearImportDraft(){}},
  './uploadProgress':{uploadProgress:()=>({bytes:0,percent:0,transferred:false})},'./ProductionPresets':{default:'presets'},
  './types':{defaultImportOptions:{goal:'auto',language:'source',aspect:null,duration:null,instruction:''}},
  './ImportPreferences':{default:'preferences'}, './CreatorLibrary':{default:'creator-library'}, './SingingOptions':{default:'singing-options'}, './ReactionOptions':{default:'reaction-options'}, './SelectionPreferences': { default: 'selection-preferences' },'../../services/api':{speechApi:{installRuntime:async()=>({started:true,message:''})}},
  './importReadiness':loadReadiness(),'./studio.css':{},'./quick-output.css':{},
 })
 const tree=nodes(component({onImported:async()=>{}}))
 await tree.find(node=>node.type==='button'&&node.props?.variant==='cta').props.onClick()
 assert.equal(calls.length,1)
 assert.deepEqual([...calls[0].entries()].filter(([key])=>key==='platforms'),[['platforms','douyin']])
 assert.equal(calls[0].get('auto_start'),'true')
 assert.equal(calls[0].get('instruction'),'优先唱歌和搞笑互动')
 assert.equal(calls[0].get('visual_reactions'),'true')
 assert.equal(calls[0].get('reaction_budget'),'4')
 assert.equal(calls[0].get('zhijiang_memes'), entry.memes ? 'true' : undefined)
 assert.equal(calls[0].get('zhijiang_replay'), entry.memes && sourceKind==='file' ? 'https://www.bilibili.com/video/BV1sw4m1a7pT/?p=2' : undefined)
 assert.equal(calls[0].get('portrait_style'),'auto')
 assert.equal(calls[0].get('brand_outro_enabled'),undefined, 'the backend uses the saved application setting')
 assert.deepEqual(navigations,['/project/project-1'])
 if(sourceKind==='file'){
  const input=tree.find(node=>node.type==='input'&&node.props?.['aria-label']==='视频文件')
  assert.ok(input.props.accept.split(',').includes('.flv'), 'file chooser must expose FLV')
  assert.equal(calls[0].get('name'),entry.projectName)
  assert.equal(calls[0].get('video'),file)
  assert.equal(file.name,entry.filename)
  assert.equal(calls[0].get('url'),undefined)
 }
})

test('quick import source no longer tells users to confirm a plan',()=>{
 const source=fs.readFileSync(path.join(__dirname,'../src/features/studio/CreativeImport.tsx'),'utf8')
 assert.match(source,/直接生成可发布成片/)
 assert.match(source,/PlatformPicker/)
 assert.doesNotMatch(source,/navigate\(`\/import\/\$\{result\.project_id\}`\)/)
})
