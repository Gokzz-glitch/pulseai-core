// Start Vite preview on loopback and set NODE_PATH to the Playwright installation.
const { chromium } = require('playwright')
const assert = require('node:assert/strict')

async function run() {
  const browser = await chromium.launch({ executablePath: process.env.PW_CHROMIUM_PATH })
  try {
    for (const width of [360, 1366]) {
      const page = await browser.newPage({ viewport: { width, height: 800 } })
      const errors = []
      page.on('pageerror', e => errors.push(e.message))
      let mode = 'ready'
      let requests = 0
      await page.route('**/api/**', async route => {
        requests++
        const path = new URL(route.request().url()).pathname
        if (mode === 'offline') return route.fulfill({ status: 503 })
        const shared = { stream_revision: 5, usb_revision: 2, leads_off: mode === 'detached' }
        if (path === '/api/health') return route.fulfill({ json: { ...shared, active_source: 'REPLAY', status: 'ok' } })
        assert.equal(path, '/api/ecg')
        if (mode === 'slow') await new Promise(resolve => setTimeout(resolve, 800))
        return route.fulfill({ json: { ...shared, stream_revision: mode === 'mismatch' ? 6 : 5,
          data: mode === 'empty' ? [] : mode === 'invalid' ? [1, null] : [-160, 5, 202],
          diagnostic: { conclusion: 'Synthetic test result' } } })
      })
      await page.goto('http://127.0.0.1:4173/')
      assert.equal(requests, 0)
      await page.getByRole('button', { name: 'Open research viewer' }).click()
      const result = page.getByText('Synthetic test result', { exact: true })
      await result.waitFor({ timeout: 6000 })
      assert.equal(await page.locator('canvas').count(), 1)
      await page.getByText('REPLAY', { exact: true }).waitFor()
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth))
      for (const [key, message] of [['detached','Check electrode contact'], ['mismatch','Source changing'],
        ['empty','Waiting for valid samples'], ['invalid','Waiting for valid samples'], ['offline','Connection unavailable']]) {
        mode = key
        await page.getByText(message, { exact: true }).waitFor({ timeout: 6000 })
        assert.equal(await page.locator('canvas').count(), 0)
        assert.equal(await result.count(), 0)
        assert.equal(await page.getByText('Normal Sinus Rhythm').count(), 0)
        mode = 'ready'
        await result.waitFor({ timeout: 6000 })
      }
      mode = 'slow'
      await page.waitForRequest('**/api/ecg')
      await page.getByRole('button', { name: 'Stop and clear' }).click()
      await page.waitForTimeout(1800)
      assert.equal(await result.count(), 0)
      assert.equal(await page.locator('canvas').count(), 0)
      assert.deepEqual(errors, [])
      console.log('Viewer safety passed at width', width)
      await page.close()
    }
  } finally { await browser.close() }
}
run().catch(error => { console.error(error); process.exitCode = 1 })
