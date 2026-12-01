const { test } = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm'), ts = require('typescript')
const output = {}
const mocks = {
  '../../analytics/posthog': {}, '../../analytics/workflow': {},
  '../../analytics/studio': {}, '../../analytics/observer': {}, '../../services/api': { default: {} },
}
vm.runInNewContext(ts.transpileModule(fs.readFileSync(path.join(__dirname, '../src/features/studio/api.ts'), 'utf8'), {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
}).outputText, { exports: output, require: id => mocks[id] || assert.fail(id) })
const { errorText } = output
const error = detail => ({ message: 'Request failed with status code 422', response: { data: { detail } } })
const countMessage = '优先生成数量只能选择 1、3 或 10 条。'

test('render-count validation has an actionable message in every UI locale', () => {
  assert.equal(errorText(error([{ loc: ['body', 'auto_render_limit'], msg: 'Input should be 1, 3 or 10' }])), countMessage)
  for (const lang of ['zh', 'en', 'ja', 'ko', 'es', 'pt', 'ru', 'fr']) {
    const catalog = JSON.parse(fs.readFileSync(path.join(__dirname, `../src/i18n/locales/${lang}.json`), 'utf8'))
    assert.ok(catalog[countMessage], lang)
    if (lang !== 'zh') assert.notEqual(catalog[countMessage], countMessage, lang)
  }
})

test('other validation errors show fields and reasons without echoing rejected input', () => {
  const result = errorText(error([
    { loc: ['body', 'instruction'], msg: 'String should have at most 1000 characters', input: 'private input' },
    { loc: ['body', 'reaction_budget'], msg: 'Input should be less than or equal to 12' },
  ]))
  assert.match(result, /instruction: String should have at most 1000 characters/)
  assert.match(result, /reaction_budget: Input should be less than or equal to 12/)
  assert.ok(!result.includes('private input'))
})

test('existing subtitle and server errors remain readable', () => {
  assert.equal(errorText(error([{ loc: ['body', 'speaker_subtitles'], msg: 'Value error, Subtitle needs text and start_ms < end_ms' }])), '字幕文字不能为空，结束时间必须晚于开始时间。')
  assert.equal(errorText(error('视频文件为空，请重新选择')), '视频文件为空，请重新选择')
  assert.equal(errorText(error([null, {}, { msg: 'Invalid value' }])) , 'Invalid value')
  assert.equal(errorText(error([])), 'Request failed with status code 422')
  assert.equal(errorText(new Error('Network Error')), 'Network Error')
})
