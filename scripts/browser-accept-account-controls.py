#!/usr/bin/env python3
"""Exercise compact account controls with a disposable authenticated session."""
from browser_acceptance.runtime import Keys, arguments, scratch, serve, synthetic_app
from browser_navigation import navigate_to, refresh_page
import json
from urllib.parse import urlsplit
from case_intelligence.identity import LocalAccountSettings, SESSION_COOKIE
from case_intelligence.local_accounts import LocalAccountRepository
from case_intelligence.managed_storage import StoragePolicy

def main():
    args = arguments()
    report = {'passed': False, 'synthetic_only': True, 'checks': [],
        'provenance': 'Temporary local account and browser profile; loopback only; no installed runtime.'}
    with scratch() as root:
        accounts = LocalAccountRepository(root / 'accounts/accounts.json')
        accounts.initialize('synthetic.reviewer', 'Synthetic Reviewer',
            'synthetic-account-password', actor='synthetic-operator')
        app = synthetic_app(root / 'runtime', auth_mode='local', secure_cookie=True,
                  local_settings=LocalAccountSettings(accounts.path), storage_policy=StoragePolicy(reserve_bytes=0),
                  isolated=True)
        with serve(app, args) as host, host.record(report):
            base = host.base
            driver = host.browser(size=None, timeout=15)
            wait, find = driver.wait, driver.css
            js = driver.execute_script
            driver.viewport(320, 568)
            driver.go('/auth/login?next=/matters/new')
            find('[name=username]').send_keys('synthetic.reviewer')
            find('[name=password]').send_keys('synthetic-account-password')
            login = find('.local-login-form button')
            js('arguments[0].scrollIntoView({block:"center",behavior:"instant"})', login)
            login.click()
            wait.until(lambda _: urlsplit(driver.current_url).path == '/matters/new')
            wait.until(lambda _: find('#matter-name').is_displayed())
            session = driver.get_cookie(SESSION_COOKIE)
            assert session and session['secure'] and session['httpOnly'], 'Authenticated session must be Secure and HttpOnly'
            report['checks'].append('Local login creates a Secure HttpOnly session at 320px')
            find('#matter-name').send_keys('Synthetic account-controls matter with a long name')
            find('#matter-descriptor').send_keys('Synthetic browser acceptance')
            find('#matter-name').submit()
            wait.until(lambda _: '/matters/m-' in driver.current_url)
            prefix = '/'.join(driver.current_url[len(base):].split('/')[:3])
            protected = base + prefix + '/notebook'
            navigate_to(driver, protected, diagnostics=args.output)
            wait.until(lambda _: js('return document.documentElement.scrollWidth <= innerWidth'))
            report['checks'].append('Authenticated long-name header fits 320px without horizontal overflow')
            from browser_appearance import select_appearance
            select_appearance(driver, wait, 'light', 'cyan')
            select_appearance(driver, wait, 'dark', 'amber')
            refresh_page(driver, wait)
            wait.until(lambda _: js('return document.documentElement.dataset.theme') == 'dark'
                       and js('return document.documentElement.dataset.accent') == 'amber')
            report['checks'].append('Compact account appearance controls persist Dark and Amber across reload')
            find('.account-menu > summary').send_keys(Keys.ENTER)
            signout = find('.logout-form button')
            signout.send_keys(Keys.NULL)
            js('arguments[0].scrollIntoView({block:"nearest",behavior:"instant"})', signout)
            bounds = js('return arguments[0].getBoundingClientRect().toJSON()', signout)
            assert 0 <= bounds['left'] < bounds['right'] <= 320
            assert 0 <= bounds['top'] < bounds['bottom'] <= 568
            assert signout.text == 'Sign out'
            report['checks'].append('Sign out remains reachable inside the short mobile account panel')
            signout.send_keys(Keys.ENTER)
            wait.until(lambda _: '/auth/login' in driver.current_url)
            assert driver.get_cookie(SESSION_COOKIE) is None
            report['checks'].append('Keyboard sign-out clears the authenticated browser session')
            navigate_to(driver, protected, diagnostics=args.output)
            wait.until(lambda _: '/auth/login' in driver.current_url)
            # A replayed pre-logout token must also fail, proving server revocation.
            driver.add_cookie({'name': SESSION_COOKIE, 'value': session['value'],
                'path': '/', 'secure': True, 'httpOnly': True})
            navigate_to(driver, protected, diagnostics=args.output)
            wait.until(lambda _: '/auth/login' in driver.current_url)
            report['checks'].append('Protected matter rejects both signed-out access and the revoked session')
            report['passed'] = True
    print(json.dumps(report, indent=2))

if __name__ == '__main__':
    main()
