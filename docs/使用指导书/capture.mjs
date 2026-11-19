// Real UI capture against an installed workbench; no API responses are replaced.
import { mkdir, writeFile } from 'node:fs/promises';
import { dirname, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

const args = Object.fromEntries(process.argv.slice(2).map((s) => {
  const [key, ...rest] = s.replace(/^--/, '').split('=');
  return [key, rest.join('=') || true];
}));
const here = dirname(fileURLToPath(import.meta.url));
const project = resolve(String(args.project));
const output = resolve(String(args.output || resolve(here, 'img')));
const base = String(args.url || 'http://127.0.0.1:8775');
if (!['127.0.0.1', 'localhost'].includes(new URL(base).hostname)) throw new Error('Use a loopback workbench');
const moduleName = process.env.MARS_PLAYWRIGHT_MODULE;
const { chromium } = await import(moduleName ? pathToFileURL(moduleName).href : 'playwright-core');
await mkdir(output, { recursive: true });
const browser = await chromium.launch({ executablePath: String(args.chromium || process.env.MARS_CHROMIUM), headless: true });
const context = await browser.newContext({ viewport: { width: 1440, height: 1080 }, deviceScaleFactor: 1, locale: 'zh-CN' });
await context.route('**/*', (route) => {
  const url = new URL(route.request().url());
  if (url.pathname === '/api/filesystem' && !url.searchParams.get('path')) {
    url.searchParams.set('path', resolve(project, 'data'));
    return route.continue({ url: url.href });
  }
  return ['127.0.0.1', 'localhost'].includes(url.hostname) || ['data:', 'blob:'].includes(url.protocol) ? route.continue() : route.abort();
});
const page = await context.newPage();
const errors = [];
page.on('pageerror', (error) => errors.push(error.message));
const shots = [];
async function shot(name) {
  await page.evaluate(() => document.fonts.ready);
  await page.waitForTimeout(300);
  await page.screenshot({ path: resolve(output, name + '.png'), animations: 'disabled' });
  shots.push(name);
}
async function go(hash) {
  await page.goto(base + '/#/' + hash);
  await page.locator('h1').first().waitFor();
}
async function request(path, method = 'GET', body, projectId) {
  const response = await fetch(base + path, { method, headers: { 'Content-Type': 'application/json', ...(projectId ? { 'X-Mars-Project': projectId } : {}) }, body: body ? JSON.stringify(body) : undefined });
  if (!response.ok) throw new Error(`${path}: ${response.status} ${await response.text()}`);
  return response.json();
}
try {
  await go('models');
  await page.getByRole('button', { name: '测试全部连接', exact: true }).click();
  await page.getByText('已连通', { exact: false }).first().waitFor({ timeout: 30000 });
  await shot('01-models');
  await go('projects/new');
  await page.getByLabel('项目名称', { exact: true }).fill('示例：一维拟合');
  await page.getByLabel('保存位置', { exact: false }).fill(resolve(project, '../wizard-project'));
  await page.getByLabel('项目目标', { exact: true }).fill('在特征个数不超过 4 的前提下降低验证误差');
  await shot('02-wizard-folder');
  await page.getByRole('button', { name: '下一步', exact: true }).click();
  await shot('03-wizard-models');
  await page.getByRole('button', { name: '下一步', exact: true }).click();
  await page.getByLabel('引用代码仓', { exact: true }).check();
  await page.getByLabel('研究代码仓（只读引用）', { exact: true }).fill(resolve(project, 'source'));
  await page.getByLabel('编码 Agent 可以修改的文件', { exact: true }).fill('model.py');
  await shot('04-wizard-code');
  await page.getByRole('button', { name: '下一步', exact: true }).click();
  await shot('05-wizard-execution');
  await page.getByRole('button', { name: '下一步', exact: true }).click();
  // The folder picker starts in the known example folder, never the user's home.
  await page.getByRole('button', { name: '选择多个文件', exact: true }).click();
  await page.getByLabel('文件夹路径', { exact: true }).fill(resolve(project, 'data'));
  await page.getByRole('button', { name: '打开', exact: true }).click();
  await page.getByRole('button', { name: /clean\.csv/ }).click();
  await page.getByRole('button', { name: /noisy\.csv/ }).click();
  await page.getByRole('dialog').getByRole('button', { name: '选择', exact: true }).click();
  await shot('06-wizard-data');
  await page.getByRole('button', { name: '去预检', exact: true }).click();
  await shot('07-wizard-preflight');
  await page.getByRole('button', { name: '运行预检', exact: true }).click();
  await page.getByText('研究代码固定版本', { exact: true }).waitFor();
  await shot('08-preflight-result');

  const opened = await request('/api/projects/open', 'POST', { path: project });
  await page.evaluate((id) => localStorage.setItem('mars.project', JSON.stringify(id)), opened.id);
  await go('research/new');
  await page.getByText('基线评测', { exact: true }).first().waitFor();
  await shot('09-readiness');
  await page.getByLabel('研究目标', { exact: true }).fill('在特征个数不超过 4 的前提下降低验证误差，比较两种特征方案');
  await page.getByRole('button', { name: '生成约定草稿', exact: true }).click();
  await page.getByText('研究约定草稿', { exact: true }).waitFor({ timeout: 30000 });
  await page.getByLabel('运行 id', { exact: true }).fill(String(args.run || 'guide-study'));
  await page.getByText('研究约定草稿', { exact: true }).scrollIntoViewIfNeeded();
  await shot('10-contract');
  const runs = await request('/api/runs', 'GET', undefined, opened.id);
  if (args.start && !runs.some((row) => row.id === (args.run || 'guide-study'))) {
    await page.getByRole('button', { name: '确认开始', exact: true }).click();
    await page.waitForURL(/#\/runs\//, { timeout: 30000 });
  } else {
    await go('runs/' + String(args.run || 'guide-study'));
  }
  await shot('11-research-running');
  await go('experiments');
  await page.getByText('val_mse', { exact: false }).first().waitFor();
  await shot('12-experiments');
  await go('figures');
  await shot('13-figures-reports');
  await writeFile(resolve(output, '../capture-result.json'), JSON.stringify({ viewport: { width: 1440, height: 1080 }, screenshots: shots, pageErrors: errors }, null, 2));
  if (errors.length) throw new Error(errors.join('\n'));
  console.log(JSON.stringify({ screenshots: shots.length, pageErrors: errors.length }));
} finally {
  await browser.close();
}
