import { readFile } from 'node:fs/promises';
import { dirname, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
const moduleName = process.env.MARS_PLAYWRIGHT_MODULE;
const { chromium } = await import(moduleName ? pathToFileURL(moduleName).href : 'playwright-core');
const browser = await chromium.launch({ executablePath: process.env.MARS_CHROMIUM, headless: true });
try {
  const page = await browser.newPage();
  await page.setContent(await readFile(resolve(here, '../使用指导书.html'), 'utf8'), { waitUntil: 'load' });
  await page.evaluate(() => document.fonts.ready);
  await page.pdf({ path: resolve(here, '../使用指导书.pdf'), format: 'A4', printBackground: true, margin: { top: '16mm', bottom: '16mm', left: '16mm', right: '16mm' }, displayHeaderFooter: true, headerTemplate: '<span></span>', footerTemplate: '<span style="font-size:9px;width:100%;text-align:center"><span class="pageNumber"></span></span>' });
  console.log('Printed user guide');
} finally {
  await browser.close();
}
