"""可选浏览器回归。在模块仓库根目录运行 python -m ai_llm.tests.check_operations_ui msedge。

需安装 Playwright。省略 msedge 时使用 Playwright 的 Chromium，不访问外部服务。
"""
from __future__ import annotations

import asyncio
import sys
import tempfile
from pathlib import Path

from ai_llm.app.service import AIService
from aiohttp import web
from aiohttp.test_utils import TestServer
from playwright.async_api import async_playwright, expect

ASSETS = Path(__file__).resolve().parents[1] / 'web'
BASE = '/api/ext/ai-service'


async def check(browser, page_id, selector, button):
    """旧 GET 晚于刷新返回。第一次 PUT 未返回期间继续编辑，再保存修改。"""
    reading, resume_get, writing, resume_put = (asyncio.Event() for _ in range(4))
    submitted = []

    async def config(request):
        if request.method == 'GET':
            data = service.config(public=True, section='operations')
            if not reading.is_set():
                reading.set()
                await resume_get.wait()
        else:
            data = await service.save(await request.json(), section='operations', panel=True)
            submitted.append(data)
            if not writing.is_set():
                writing.set()
                await resume_put.wait()
        return web.json_response({'success': True, 'data': data})

    async def panel(request):
        return web.FileResponse(ASSETS / 'panel.html')

    async def usage(request):
        return web.json_response({'success': True, 'data': {'items': []}})

    def values(name):
        return {'native': {'embeddings': {'model': name}}, 'budgets': [{'plugin': name, 'daily_tokens': 200}]}

    app = web.Application()
    app.router.add_get('/', panel)
    app.router.add_static(BASE + '/assets/', ASSETS)
    app.router.add_route('*', BASE + '/config', config)
    app.router.add_get(BASE + '/usage', usage)
    async with TestServer(app, host='127.0.0.1') as server:
        with tempfile.TemporaryDirectory() as directory:
            service = AIService(values('initial'), lambda _: None, directory)
            page = await browser.new_page(service_workers='block')
            page.set_default_timeout(5000)
            origin = str(server.make_url('/'))

            async def loopback(route):
                if route.request.url.startswith(origin):
                    await route.continue_()
                else:
                    await route.abort()

            await page.route('**/*', loopback)
            errors = []
            page.on('pageerror', lambda e: errors.append(str(e)))
            try:
                await page.goto(origin + '#' + page_id)
                await asyncio.wait_for(reading.wait(), 5)
                await service.save(values('fresh'))
                await page.click('#reload')
                await page.wait_for_selector(f'#page-{page_id}:not([inert])')
                field = page.locator(selector)
                await expect(field).to_have_value('fresh')
                await field.fill('draft')
                async with page.expect_request_finished(lambda r: '/config?' in r.url):
                    resume_get.set()
                await page.wait_for_load_state('networkidle')
                await expect(field).to_have_value('draft')
                await page.click(button)
                await asyncio.wait_for(writing.wait(), 5)
                await field.fill('newer')
                resume_put.set()
                await expect(page.locator(button)).to_be_enabled()
                await expect(field).to_have_value('newer')
                await page.click(button)
                await expect(page.locator(button)).to_be_enabled()
                saved = [item['native']['embeddings']['model'] if page_id == 'native'
                         else item['budgets'][0]['plugin'] for item in submitted]
                assert saved == ['draft', 'newer'], saved
                assert not errors, errors
                print(f'{page_id} passed')
            finally:
                resume_get.set()
                resume_put.set()
                await page.close()
                await service.close()


async def main():
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(channel=sys.argv[1] if len(sys.argv) > 1 else None)
        try:
            await check(browser, 'native', '[data-native=embeddings] [data-op=model]', '#save-native')
            await check(browser, 'usage', '#budget-list [data-op=plugin]', '#budget-save')
        finally:
            await browser.close()


if __name__ == '__main__':
    asyncio.run(main())
