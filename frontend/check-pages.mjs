// Opens every page of a running dashboard in Safari's engine, at phone and desktop
// size. Fails when a tab or header button is covered or cut off, when a page is
// wider than the screen, or when a page throws an error, also after "Check now".
import { webkit } from 'playwright'

const base = process.env.DASHBOARD ?? 'http://127.0.0.1:8000'
const pages = ['/', '/trips', '/charging', '/stats', '/stats/monthly', '/settings']
const sizes = [[320, 568], [390, 844], [844, 390], [1280, 800]]
const problems = []

function look() {
  const found = []
  const controls = [...document.querySelectorAll('.tabs a, .topbar button')]
  if (controls.length < 8) found.push(`only ${controls.length} tabs and header buttons`)
  for (const el of controls) {
    const name = el.textContent.trim() || el.title || el.getAttribute('aria-label')
    for (const part of [el, ...el.querySelectorAll('svg')]) {
      const r = part.getBoundingClientRect()
      if (part !== el && !r.width) continue // tablets show the names alone
      if (r.top < 0 || r.left < 0 || r.bottom > innerHeight || r.right > innerWidth) found.push(`"${name}" is cut off`)
      const hit = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2)
      if (!hit || !el.contains(hit)) found.push(`"${name}" is covered`)
    }
  }
  const tabs = document.querySelector('.tabs').getBoundingClientRect()
  if (innerWidth <= 640 && Math.round(tabs.bottom) !== innerHeight) found.push('the tabs are not at the bottom')
  const extra = document.documentElement.scrollWidth - innerWidth
  if (extra > 0) {
    const out = [...document.querySelectorAll('main *')].filter((e) => e.getBoundingClientRect().right > innerWidth && !e.closest('.scroll *, svg'))
    found.push(`${extra} px too wide${out.length ? `, at "${out.at(-1).textContent.slice(0, 40)}"` : ''}`)
  }
  return [...new Set(found)]
}

for (let i = 0; ; i++) {
  if (await fetch(`${base}/api/session`).then((r) => r.ok, () => false)) break
  if (i === 90) throw new Error(`No dashboard at ${base}`)
  await new Promise((done) => setTimeout(done, 1000))
}

const browser = await webkit.launch()
for (const [width, height] of sizes) {
  const page = await browser.newPage({ viewport: { width, height } })
  let path
  const report = (text) => problems.push(`${width}x${height} ${path}: ${text}`)
  page.on('pageerror', (e) => report(e.message))
  for (path of pages) {
    await page.goto(base + path)
    await page.waitForSelector('main :is(h1, h2)')
    await page.waitForTimeout(400)
    for (const y of [0, 300]) {
      await page.evaluate((top) => scrollTo(0, top), y)
      await page.waitForTimeout(100)
      for (const text of await page.evaluate(look)) report(`${text} (scrolled ${y})`)
    }
    if (path === '/') {
      const button = page.getByRole('button', { name: 'Check now' })
      await button.click()
      await page.waitForTimeout(1500)
      if (!(await button.isVisible())) report('gone after "Check now"')
    }
  }
  await page.close()
}
await browser.close()

console.log(problems.length ? problems.join('\n') : `All ${pages.length} pages fit at ${sizes.length} sizes.`)
process.exit(problems.length ? 1 : 0)
