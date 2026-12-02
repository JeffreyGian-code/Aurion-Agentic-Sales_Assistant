import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'
import ts from 'typescript'
import { renderToStaticMarkup } from 'react-dom/server'
import { createElement } from 'react'

const asModule = source => `data:text/javascript;base64,${Buffer.from(source).toString('base64')}`
const compile = path => ts.transpileModule(readFileSync(new URL(path, import.meta.url), 'utf8'), {
  compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX },
}).outputText
const types = asModule(compile('../src/api/types.ts'))

test('send refreshes an exhausted cached production budget before applying it', async () => {
  // Run the real hook with a minimal hook scheduler; effects are disabled so
  // this exercises the send guard independently of the background refresh.
  const hooksUrl = asModule(`
    let slots = [], cursor = 0
    export const render = fn => { cursor = 0; return fn() }
    export const useState = initial => {
      const i = cursor++
      if (!(i in slots)) slots[i] = typeof initial === 'function' ? initial() : initial
      return [slots[i], value => { slots[i] = typeof value === 'function' ? value(slots[i]) : value }]
    }
    export const useRef = initial => {
      const i = cursor++
      return slots[i] ??= { current: initial }
    }
    export const useCallback = fn => fn
    export const useEffect = () => {}
  `)
  const clientUrl = asModule(`
    export const USE_MOCK = false
    export const events = []
    export let serverUsage = { calls: 7, limit: 7, resets_at: Date.now() / 1000 + 86400 }
    export const unlimited = () => { serverUsage = { ...serverUsage, limit: null } }
    export const validUsage = value => value && typeof value.calls === 'number'
    export const budgetExhausted = u => u.limit !== null && u.calls >= u.limit
    export const getChatUsage = async () => { events.push('usage'); return serverUsage }
    export const sendMessage = async () => {
      events.push('send')
      return { session_id: 's'.repeat(43), reply: 'Hello' }
    }
  `)
  const utilsUrl = asModule(`
    export const readStorage = (key, fallback) => {
      if (key === 'vsa.serverSession') return 's'.repeat(43)
      if (key === 'vsa.usage') return { calls: 7, limit: 7, resets_at: Date.now() / 1000 + 86400 }
      return fallback
    }
    export const writeStorage = () => {}
    export const titleFrom = text => text
    let id = 0
    export const uid = () => String(++id)
  `)
  const source = compile('../src/hooks/useChat.ts')
    .replaceAll("'react'", JSON.stringify(hooksUrl))
    .replaceAll("'../api/client'", JSON.stringify(clientUrl))
    .replaceAll("'../api/types'", JSON.stringify(types))
    .replaceAll("'../lib/utils'", JSON.stringify(utilsUrl))
  const { useChat } = await import(asModule(source))
  const { render } = await import(hooksUrl)
  const client = await import(clientUrl)
  await render(useChat).send('Still prod')
  assert.deepEqual(client.events, ['usage'])
  client.events.length = 0
  client.unlimited()
  await render(useChat).send('Now dev')
  assert.deepEqual(client.events.slice(0, 2), ['usage', 'send'])
  assert.equal(render(useChat).usage.limit, null)
  assert.equal(render(useChat).active.messages.at(-1).content, 'Hello')
})

test('header displays unlimited calls and preserves the production quota display', async () => {
  const icons = asModule('export const Menu = () => null; export const Monitor = Menu, Moon = Menu, RefreshCw = Menu, RotateCcw = Menu, StickyNote = Menu, Sun = Menu')
  const source = compile('../src/components/ChatHeader.tsx')
    .replaceAll('"react/jsx-runtime"', JSON.stringify(import.meta.resolve('react/jsx-runtime')))
    .replaceAll("'lucide-react'", JSON.stringify(icons))
    .replaceAll("'../api/client'", JSON.stringify(asModule('export const USE_MOCK = false')))
    .replaceAll("'../lib/utils'", JSON.stringify(asModule('export const cn = (...v) => v.filter(Boolean).join(" ")')))
  const { ChatHeader } = await import(asModule(source))
  const props = { conversation: null, health: 'online', theme: 'light', calls: 9, pending: false }
  assert.match(renderToStaticMarkup(createElement(ChatHeader, { ...props, callLimit: null })), /Unlimited calls/)
  assert.match(renderToStaticMarkup(createElement(ChatHeader, { ...props, callLimit: 7 })), /9\/7 calls used/)
})
