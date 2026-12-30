// Локальные файлы пульта. Отдельный профиль, без входа, портов и открытия внешних ссылок.
const assert = require("node:assert/strict")
const fs = require("node:fs")
const path = require("node:path")
const { pathToFileURL } = require("node:url")
const { chromium } = require("playwright-core")

async function verify() {
  const root = path.resolve("var/demo/proofs")
  const previews = fs.readdirSync(root, { recursive: true })
    .filter(name => path.basename(name) === "preview.html")
  assert.equal(new Set(previews.map(name => name.split(path.sep)[0])).size, 3, "Подготовьте превью трёх примеров")
  const browser = await chromium.launch({ channel: process.env.BROWSER_CHANNEL || "msedge", headless: true })
  let checked = 0
  try {
    for (const width of [320, 390, 820, 1440]) {
      const page = await browser.newPage({ viewport: { width, height: 900 }, locale: "ru-RU", offline: true })
      const errors = []
      page.on("pageerror", e => errors.push(e.message))
      page.on("console", msg => { if (msg.type() === "error") errors.push(msg.text()) })
      page.on("request", req => { if (!req.url().startsWith("file:")) errors.push("external") })
      for (const file of previews) {
        const html = path.join(root, file)
        const manifest = JSON.parse(fs.readFileSync(path.join(path.dirname(html), "blocks.json"), "utf8"))
        await page.goto(pathToFileURL(html).href)
        const result = await page.evaluate(async () => {
          await Promise.all([...document.images].map(img => img.decode()))
          return {
            overflow: document.documentElement.scrollWidth > window.innerWidth,
            images: [...document.images].map(img => img.getAttribute("src")),
            titles: [...document.querySelectorAll("h1")].map(el => el.textContent),
            paragraphs: [...document.querySelectorAll("article > p:not(:has(a))")].map(el => el.textContent),
            quotes: [...document.querySelectorAll("blockquote")].map(el => el.firstChild.textContent.trimEnd()),
            descriptions: [...document.images].map(img => img.alt),
            headings: [...document.querySelectorAll("h2")].map(el => el.textContent),
            list: [...document.querySelectorAll("li")].map(el => el.textContent),
            links: [...document.links].map(el => el.getAttribute("href"))
          }
        })
        const texts = kind => manifest.blocks.filter(b => b.kind === kind).map(b => b.text)
        assert(!result.overflow)
        assert.deepEqual(result.images, ["cover.webp", "detail.webp"])
        assert.deepEqual(result.titles, [manifest.title])
        assert.deepEqual(result.headings, texts("heading"))
        assert.deepEqual(result.paragraphs, [manifest.description, ...texts("paragraph")])
        assert.deepEqual(result.quotes, texts("quote"))
        assert.deepEqual(result.descriptions, manifest.images.map(img => img.alt))
        assert.deepEqual(result.list, texts("list_item"))
        assert.deepEqual(result.links, manifest.blocks.filter(b => b.url).map(b => b.url))
        checked++
      }
      assert.deepEqual(errors, [])
      await page.close()
    }
    console.log("Chromium", browser.version(), "offline previews", checked)
  } finally {
    await browser.close()
  }
}

verify().catch(e => { console.error(e); process.exitCode = 1 })
