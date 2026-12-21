"""Render pilot views through the real base/CSS with disposable test commerce data."""
import os
from pathlib import Path
from types import SimpleNamespace
import unittest
from urllib.parse import urlparse

from flask import template_rendered
from jinja2 import Environment, FileSystemLoader
from playwright.sync_api import expect, sync_playwright
import verify_marketplace_pilot_views as fixtures

ROOT = Path(__file__).resolve().parents[1]
PEACH = 'rgb(252, 181, 163)'


def pages():
    fixture = fixtures.PilotTests('runTest')
    fixture.setUp()
    cases = []
    env = Environment(loader=FileSystemLoader(ROOT / 'templates'), autoescape=True)
    env.globals.update(
        url_for=lambda endpoint, **kw: '/static/' + kw['filename'] if endpoint == 'static' else '/' + endpoint,
        community_token=lambda: 'fixture', can_access_manage=lambda: True,
        get_flashed_messages=lambda **kw: [], media_preferences=dict, atmosphere_preferences=dict,
    )
    def render(name, template, context):
        context = dict(context, request=SimpleNamespace(path='/marketplace/pilot/', endpoint='marketplace_pilot.order', form={}),
                       session=dict(user_id=1, user_email='fixture@example.invalid', user_handle='@fixture'),
                       age_policy_age=30, search_scope_labels={})
        cases.append((name, env.get_template(template).render(**context)))
    def capture(name, action):
        captured = []
        def save(sender, template, context, **extra):
            captured.append((template.name, dict(context)))
        with template_rendered.connected_to(save, fixture.app):
            response = action()
        if response.status_code not in (200, 400, 503):
            raise AssertionError((name, response.status_code))
        template, context = captured[-1]
        render(name, template, context)
    try:
        capture('catalog', lambda: fixture.client.get('/marketplace/pilot/'))
        fixture.start()
        capture('error', lambda: fixture.post('/orders/' + fixture.order + '/rates'))
        fixture.quote()
        capture('quote', lambda: fixture.client.get('/marketplace/pilot/orders/' + fixture.order))
        fixture.http.timeout = True
        quote_id = fixture.query('SELECT id FROM marketplace_checkout_quotes')[0][0]
        capture('payment-timeout', lambda: fixture.post('/orders/' + fixture.order + '/pay', dict(quote_id=quote_id, accept_total='yes')))
        capture('retry-payment', lambda: fixture.client.get('/marketplace/pilot/orders/' + fixture.order))
        # A fresh disposable fixture is used for the settled-order flow.
        fixture.tearDown(); fixture.setUp(); fixture.paid(); fixture.login(1)
        path = '/orders/' + fixture.order
        capture('seller-queue', lambda: fixture.client.get('/marketplace/pilot/seller/orders'))
        capture('seller-order', lambda: fixture.client.get('/marketplace/pilot' + path))
        capture('destination', lambda: fixture.post(path + '/destination'))
        fixture.post(path + '/ship', dict(request_key='style-ship', carrier='USPS', tracking='9400000000000000000000'))
        fixture.http.timeout = True
        capture('refund-timeout', lambda: fixture.post(path + '/refund', dict(request_key='style-refund', item_cents='1000', shipping_cents='525', tax_cents='90')))
        capture('retry-refund', lambda: fixture.client.get('/marketplace/pilot' + path))
        refund_id = fixture.query('SELECT id FROM marketplace_test_refund_requests')[0][0]
        fixture.post(path + '/refunds/' + refund_id + '/retry')
        capture('seller-refunded', lambda: fixture.client.get('/marketplace/pilot' + path))
        fixture.login(2)
        capture('buyer-refunded', lambda: fixture.client.get('/marketplace/pilot' + path))
        render('empty-queue', 'marketplace_pilot.html', dict(view='queue', items=[], seller=False))
        render('shipping-error', 'marketplace_pilot.html', dict(view='error', shipping_settings_only=True, error='Fixture shipping validation error'))
        render('shipping-shops', 'marketplace_seller_shipping.html', dict(view='shops', shops=[]))
        render('shipping-settings', 'marketplace_seller_shipping.html', dict(view='settings', shop_id='fixture', request_key='fixture', origin=None,
            data=dict(connection=dict(connected=True, revision=0), presets=[], weights=[dict(title='Fixture item',variant_key='default',sku='fixture',revision=0,weight_mg=10000)])))
        return cases
    finally:
        fixture.tearDown()


class MarketplaceStyles(unittest.TestCase):
    def test_real_base_views(self):
        cases = pages()
        with sync_playwright() as driver:
            browser = driver.chromium.launch(executable_path=os.getenv('CHROME_BIN'))
            for width in (1280, 390):
                page = browser.new_page(viewport=dict(width=width, height=844))
                for name, html in cases:
                    with self.subTest(width=width, view=name):
                        def serve(route):
                            url = urlparse(route.request.url)
                            if url.hostname == 'fixture.invalid' and url.path == '/marketplace/pilot/':
                                return route.fulfill(content_type='text/html', body=html)
                            if url.hostname == 'fixture.invalid' and url.path.startswith('/static/') and url.path.endswith('.css'):
                                return route.fulfill(content_type='text/css', path=ROOT / url.path.lstrip('/'))
                            route.abort()
                        page.route('**/*', serve)
                        page.goto('https://fixture.invalid/marketplace/pilot/')
                        panel = page.locator('main.pilot-shell, main.ship-shell')
                        self.assertTrue(page.evaluate('document.documentElement.scrollWidth <= innerWidth'))
                        for detail in panel.locator('details').all():
                            if not detail.get_attribute('open') == '':
                                detail.locator('summary').click()
                        for control in panel.locator('button, input:not([type=hidden]):not([type=checkbox]), select, nav a, summary').all():
                            if not control.is_visible():
                                continue
                            self.assertGreaterEqual(control.bounding_box()['height'], 44)
                            if control.evaluate('e => e.tagName') == 'BUTTON':
                                page.mouse.move(0, 0)
                                expect(control).to_have_css('background-color', 'rgb(51, 51, 51)')
                                expect(control).to_have_css('color', PEACH)
                                control.hover()
                                expect(control).to_have_css('background-color', PEACH)
                                expect(control).to_have_css('color', 'rgb(28, 28, 28)')
                            control.focus(); page.keyboard.press('Shift+Tab'); page.keyboard.press('Tab')
                            self.assertTrue(control.evaluate("e => e === document.activeElement && e.matches(':focus-visible')"))
                            expect(control).to_have_css('outline-color', 'rgb(252, 211, 77)')
                            expect(control).to_have_css('outline-width', '3px')
                        if name == 'buyer-refunded':
                            expect(panel).to_contain_text('test refunded')
                            self.assertEqual(panel.get_by_role('button', name='Submit test refund').count(), 0)
                        page.emulate_media(forced_colors='active')
                        for control in panel.get_by_role('button').all():
                            expect(control).to_have_css('forced-color-adjust', 'auto')
                        page.emulate_media(forced_colors='none')
                        page.unroute('**/*', serve)
                page.close()
            browser.close()
