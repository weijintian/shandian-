"""Check the real visible-page classifier on static offline HTML fragments.

Run with `python tests/browser_status_dom.py` after installing Playwright Chromium.
No navigation to a platform, external resources, or user browser profile.
"""

from html import escape
from pathlib import Path
import sys

from playwright.sync_api import sync_playwright

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from backend.browser_status import state_payload, visible_page_state


def embedded(markup, attrs=""):
    return f'<iframe {attrs} srcdoc="{escape(markup,quote=True)}"></iframe>'


def main():
    menu = '<header><button>退出登录</button></header>'
    login = '<button>登录</button>'
    notice = '<h2>身份验证</h2>'
    nested = embedded('<p>扫码登录</p>'+embedded(notice))
    cases = [
        ('<nav>推荐 朋友 我的 关注 消息 私信</nav>', "unknown"),
        ('<button>登录</button>', "login"),
        ('<span>请使用抖音扫码登录</span>', "login"),
        ('<span>登录后查看更多评论</span>', "login"),
        ('<span hidden>登录</span><button>立即登录</button>', "login"),
        ('<div class="comment">退出登录</div>', "unknown"),
        ('<div data-e2e="comment-item"><button>退出登录</button></div>', "unknown"),
        ('<span>网络连接失败</span>', "network_error"),
        (menu+'<button aria-label="向右滑动完成验证"></button>', "verification"),
        (menu, "logged_in"),
        ('<button><span>编辑资料</span></button>', "logged_in"),
        ('<nav><div>切换账号</div></nav>', "logged_in"),
        ('<header style="display:none">退出登录</header>', "unknown"),
        ('<header style="opacity:0"><button>退出登录</button></header>', "unknown"),
        ('<div style="position:absolute;top:2000px">'+menu+'</div>', "unknown"),
        (menu+'<div>请先登录</div>', "login"),
        (menu+'<div>安全验证</div>', "verification"),
        ('<div>切换账号</div><div>退出登录</div>', "unknown"),
        ('<div role="menu"><div>切换账号</div><div>退出登录</div></div>', "logged_in"),
        ('<button aria-label="退出登录"></button>', "logged_in"),
        ('<button aria-label="编辑个人信息"><i></i><i></i><i></i></button>', "logged_in"),
        ('<a href="/profile">编辑个人信息</a>', "logged_in"),
        ('<div role="menuitem" aria-label="切换账号">更多</div>', "logged_in"),
        ('<div aria-label="退出登录">编辑个人信息</div>', "unknown"),
        ('<button aria-label="个人头像">我的</button><nav>私信 消息</nav>', "unknown"),
        ('<button hidden aria-label="退出登录"></button>', "unknown"),
        ('<div class="comment"><button aria-label="退出登录">个人头像</button></div>', "unknown"),
        ('<button aria-label="退出登录"></button>'+login, "login"),
        (menu+'<button aria-label="登录"></button>', "login"),
        (menu+'<button aria-label="身份验证"></button>', "verification"),
        (menu+embedded("", "hidden")*22, "logged_in"),
        (menu+embedded("", "hidden")*22+embedded(notice), "verification"),
        (embedded('<button aria-label="编辑个人信息"></button>'), "unknown"),
        (menu+'<iframe srcdoc="<h1>安全验证</h1>"></iframe>', "verification"),
        (menu+'<iframe srcdoc="<span>请先登录</span>"></iframe>', "login"),
        (menu+'<iframe hidden srcdoc="<h1>安全验证</h1>"></iframe>', "logged_in"),
        (menu+'<iframe srcdoc="<div hidden>安全验证</div>"></iframe>', "logged_in"),
        ('<iframe srcdoc="<button>退出登录</button>"></iframe>', "unknown"),
        ('<title>抖音安全验证</title><button>立即登录</button>', "verification"),
        ('<nav>消息</nav><p>登录后查看评论</p><p>请完成下列验证</p>', "verification"),
        ('<h2>身份验证</h2><button>登录</button>', "verification"),
        ('<title>验证码中间页</title>'+menu,"verification"),
        ('<title>身份验证 - 抖音</title><button>验证码登录</button>', "verification"),
        ('<button>验证码登录</button><button>接收短信验证码</button>', "verification"),
        ('<span>扫码登录</span><button>发送短信验证</button>', "verification"),
        ('<button>验证码登录</button><button>获取验证码</button>', "login"),
        ('<button>短信验证码登录</button><button>发送短信验证码</button>', "login"),
        ('<button>登录</button><section hidden><h2>身份验证</h2></section>', "login"),
        ('<div><div class="comment">身份验证</div></div>', "unknown"),
        ('<div><span data-e2e="comment-item">接收短信验证码</span></div>', "unknown"),
        (menu+'<article><p>发送短信验证</p></article>', "logged_in"),
        ('<button>登录</button><iframe srcdoc="<h3>身份验证</h3>"></iframe>', "verification"),
        (menu+'<iframe srcdoc="<button>接收短信验证码</button>"></iframe>', "verification"),
        ('<iframe srcdoc="<p>扫码登录</p><button>发送短信验证</button>"></iframe>', "verification"),
        ('<iframe srcdoc="<button>验证码登录</button><button>发送短信验证码</button>"></iframe>', "login"),
        (menu+'<iframe srcdoc="<div><p class=comment>身份验证</p></div>"></iframe>', "logged_in"),
        ('<button>登录</button><iframe hidden srcdoc="<h1>身份验证</h1>"></iframe>', "login"),
        (login+nested, "verification"),
        (menu+embedded(nested), "verification"),
        (login+embedded(embedded('<h4>身份验证</h4>')), "verification"),
        (login+embedded(embedded('<div role="heading">身份验证<i></i><i></i><button>关闭</button></div>')), "verification"),
        (login+embedded(embedded('<button>接收短信验证码</button>')), "verification"),
        (login+embedded(embedded('<button>发送短信验证</button>')), "verification"),
        (login+embedded(embedded('<span>验证码登录</span>')), "login"),
        (login+embedded(embedded('<span class="comment">身份验证</span>')), "login"),
        (login+embedded(embedded(notice, "hidden")), "login"),
        (login+embedded(nested, 'style="display:none"'), "login"),
        (login+embedded(nested, 'style="position:absolute;top:4000px"'), "login"),
        (login+embedded(embedded(notice), 'aria-hidden="true"'), "login"),
        (login+embedded(embedded(menu)), "login"),
        (embedded(embedded(menu)), "unknown"),
        (menu+embedded(embedded(embedded(embedded(embedded(notice))))), "unknown"),
        (menu+embedded("",'style="width:15px;height:15px"')*17, "unknown"),
        (login+'<section class="comment">'+embedded(nested)+'</section>', "login"),
        (login+embedded(embedded(notice, "hidden")+embedded(notice)), "verification"),
    ]
    shapes = '<div>点击两个形状相同的物体</div>'
    poor = '<span>检测到您的网络环境较差，请更换网络或者稍后再试[5110]</span>'
    split = '<div><span>点击两个</span><span>形状相同</span><span>的物体</span></div>'
    cases.extend([
        (shapes, "verification"),
        (split, "verification"),
        (menu+embedded(split), "verification"),
        (menu+embedded(split.replace('<span>形状', '<span style="opacity:0">形状')), "logged_in"),
        ('<div>点击两个形状相同的物体<br>检测到您的网络环境较差，请更换网络或者稍后再试[5110]</div>', "verification"),
        (login+poor+shapes, "verification"),
        (menu+shapes+poor, "verification"),
        (menu+poor, "network_error"),
        (menu+embedded(poor), "network_error"),
        (menu+embedded(poor)+embedded(shapes), "verification"),
        (menu+poor+embedded(embedded(shapes)), "verification"),
        (menu+embedded(poor+shapes), "verification"),
        (menu+embedded(shapes, "hidden"), "logged_in"),
        (menu+embedded(poor, "hidden"), "logged_in"),
        (menu+'<section class="comment">'+shapes+poor+'</section>', "logged_in"),
        (menu+embedded('<article>'+poor+shapes+'</article>'), "logged_in"),
        (menu+'<div aria-hidden="true">'+poor+shapes+'</div>', "logged_in"),
        (menu+'<div><span style="opacity:0">点击两个形状相同的物体</span></div>', "logged_in"),
        (menu+embedded('<div><span style="opacity:0">点击两个形状相同的物体</span></div>'), "logged_in"),
        (menu+'<div>点击两个<span>形状相同</span>的物体</div>', "verification"),
        (menu+'<div>检测到您的网络环境较差，请更换网络或者稍后再试<span>[5110]</span></div>', "network_error"),
        (menu+'<div>这是点击两个形状相同的物体的例子</div>', "logged_in"),
        (menu+'<div>5110</div>', "logged_in"),
    ])
    save = '<div><span>保存登录信息</span><i></i></div>'
    history = '<div>观看历史</div>'
    later = '<span>稍后再看</span>'
    profile = save+history+later
    self_cases = [
        (profile, "logged_in"),
        (save+'<div>批量管理</div><div>我的预约</div>', "logged_in"),
        (save+'<span>🔒观看历史 12</span><span>稍后再看（9）🔒</span>', "logged_in"),
        (save+'<div>观看历史<i></i><span>12</span></div><div>我的预约<i></i><i></i><i></i></div>', "logged_in"),
        ('<input type="checkbox" aria-label="保存登录信息"><button role="tab" aria-label="观看历史"></button>'+later, "logged_in"),
        (history+later+'<span>我的预约</span>', "unknown"),
        (save+history+history, "unknown"),
        (save+history+'<span>观看历史（32）</span>', "unknown"),
        (save+history+'<div>点击这里稍后再看</div>', "unknown"),
        (save+history+'<span>我的</span>', "unknown"),
        ('<article>'+profile+'</article>', "unknown"),
        ('<div class="comment">'+save+'</div>'+history+later, "unknown"),
        (save+history+'<div data-e2e="comment-item">'+later+'</div>', "unknown"),
        (save+history+'<div data-e2e="video-desc">'+later+'</div>', "unknown"),
        (save+history+'<p>'+later+'</p>', "unknown"),
        ('<p>保存登录信息</p><p>观看历史</p><p>稍后再看</p>', "unknown"),
        (save+history+'<div contenteditable="true">'+later+'</div>', "unknown"),
        ('<section hidden>'+save+'</section>'+history+later, "unknown"),
        ('<div><span aria-hidden="true">保存登录信息</span></div>'+history+later, "unknown"),
        (save+history+'<div><span style="opacity:0">稍后再看</span></div>', "unknown"),
        (save+history+'<div><span style="position:absolute;top:4000px">稍后再看</span></div>', "unknown"),
        (save+history+embedded(later), "unknown"),
        (embedded(profile), "unknown"),
        (profile+login, "login"),
        (profile+notice, "verification"),
        (profile+poor, "network_error"),
        (profile+embedded(login), "login"),
        (profile+embedded(poor), "network_error"),
        (profile+embedded(shapes+poor), "verification"),
    ]
    wrong_paths = [
        "https://www.douyin.com/user/other?from_tab=self",
        "https://www.douyin.com/user/self-other",
        "https://www.douyin.com/user/self/other",
        "https://www.douyin.com/search/test#/user/self",
        "https://cdn.douyin.com/user/self",
        "https://www.douyin.com.invalid/user/self",
        "http://www.douyin.com/user/self",
    ]
    payload = state_payload("verification")
    assert not payload["ready"] and "本人" in payload["hint"] and "抖音官方页面" in payload["hint"]
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            page = browser.new_page(offline=True)
            page.route("**/*", lambda route:route.abort())
            for i,(markup,expected) in enumerate(cases):
                page.set_content(markup)
                actual = visible_page_state(page)
                assert actual == expected, f"case {i}: expected {expected}, got {actual}"
            # Resolve all synthetic origins in memory, including redirects or
            # subresources. The browser context remains offline throughout.
            page.route("**/*", lambda route:route.fulfill(content_type="text/html", body="<body></body>"))
            page.goto("https://www.douyin.com/search/ktv")
            nav='<nav><a href="/user/self">我的</a><button>朋友<span>10</span></button></nav>'
            badges='<nav><a href="/user/self">我的</a><a href="/friend">朋友 22</a><a href="/follow">关注 99+</a></nav>'
            for html,expected in [(badges,"logged_in"),(badges+notice,"verification"),(badges+login,"login"),("<article>"+badges+"</article>","unknown"),(nav,"logged_in"),(nav+login,"login"),(nav+notice,"verification"),
                                  (nav.replace("10",""),"unknown"),("<article>"+nav+"</article>","unknown")]:
                page.set_content(html)
                assert visible_page_state(page)==expected,html
            page.goto("https://www.douyin.com/user/self?from_tab=preview")
            for i,(markup,expected) in enumerate(self_cases):
                page.set_content(markup)
                actual = visible_page_state(page)
                assert actual == expected, f"self case {i}: expected {expected}, got {actual}"
            # Measure layout queries instead of timing so this also holds on
            # slower CI workers. Irrelevant list items should incur none.
            page.set_content(profile+'<div><span>普通内容</span></div>'*1500)
            page.evaluate("""() => {
                window.boxes = 0;
                const getBox = Element.prototype.getBoundingClientRect;
                Element.prototype.getBoundingClientRect = function() {
                    window.boxes++;
                    return getBox.call(this);
                };
            }""")
            assert visible_page_state(page) == "logged_in"
            assert 3 <= page.evaluate("window.boxes") < 10
            for url in wrong_paths:
                page.goto(url)
                page.set_content(profile)
                assert visible_page_state(page) == "unknown", url
        finally:
            browser.close()
    print(f"PASS {len(cases)+len(self_cases)+len(wrong_paths)+1} offline browser state checks")


if __name__ == "__main__":
    main()
